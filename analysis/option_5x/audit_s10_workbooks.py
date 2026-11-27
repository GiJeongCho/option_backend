"""Read-only reconciliation of the four supplied 2026 workbooks against S10.

Checks source/cached formula values independently and matches actual per-fill
BUY/SELL pairs. Does not modify workbooks or change the strategy.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import openpyxl

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "output"
SEED = 20_000_000
MULTIPLIER = 250_000
COMMISSION = 500


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def number(value):
    return Decimal(str(value))


def money(value):
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def date_key(value):
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    return str(value)[:10].replace("-", "")


def minute(value):
    if isinstance(value, (time, datetime)):
        if value.second or value.microsecond:
            raise ValueError(f"Not a minute timestamp: {value}")
        return value.hour * 100 + value.minute
    return int(str(value).replace(":", "")[:4])


def code_key(value):
    # Workbook codes omit only the KR4 prefix, not the contract's final digit.
    value = str(value).strip()
    return value if value.startswith("KR4") else "KR4" + value


def reason_key(value, multiple):
    text = str(value).replace(" ", "")
    return {f"{multiple}배익절": f"TARGET_{multiple}X_ALL", "손절": "STOP_P0_0991",
            "마지막종가": "LAST_TRADE_CLOSE"}.get(text, str(value))


def equal(a, b):
    if isinstance(a, (int, float, Decimal)) and isinstance(b, (int, float, Decimal)):
        return abs(number(a) - number(b)) <= Decimal("0.000000001")
    return a == b


def workbook_rows(path, multiple):
    formulas = openpyxl.load_workbook(path, read_only=True, data_only=False)
    cached = openpyxl.load_workbook(path, read_only=True, data_only=True)
    frows = [list(sheet.iter_rows(values_only=True)) for sheet in formulas]
    vrows = [list(sheet.iter_rows(values_only=True)) for sheet in cached]
    issues = []

    def check(sheet, row, col, expected_formula, expected_value):
        actual_formula = frows[sheet][row - 1][col - 1]
        actual_value = vrows[sheet][row - 1][col - 1]
        address = f"{openpyxl.utils.get_column_letter(col)}{row}"
        if actual_formula != expected_formula:
            issues.append({"sheet": formulas.worksheets[sheet].title, "cell": address,
                           "kind": "formula", "expected": expected_formula, "actual": actual_formula})
        if actual_value is None or not equal(actual_value, expected_value):
            issues.append({"sheet": formulas.worksheets[sheet].title, "cell": address,
                           "kind": "cached_value", "expected": expected_value, "actual": actual_value})

    lots, by_date = [], defaultdict(list)
    for rownum, row in enumerate(vrows[1][4:], 5):
        if row[0] is None:
            continue
        date, code = date_key(row[0]), code_key(row[1])
        buy, buy_qty, sell, sell_qty = number(row[3]), int(row[4]), number(row[6]), int(row[7])
        principal = money(buy * buy_qty * MULTIPLIER)
        sales = money(sell * sell_qty * MULTIPLIER)
        fee = (buy_qty + sell_qty) * COMMISSION
        pnl = sales - principal - fee
        for col, formula, expected in (
            (9, f"=ROUND(D{rownum}*E{rownum}*250000,0)", principal),
            (10, f"=ROUND(G{rownum}*H{rownum}*250000,0)", sales),
            (11, f"=(E{rownum}+H{rownum})*500", fee),
            (12, f"=J{rownum}-I{rownum}-K{rownum}", pnl),
            (13, f"=L{rownum}/I{rownum}", pnl / principal),
        ):
            check(1, rownum, col, formula, expected)
        lot = {"date": date, "code": code, "entry_minute": minute(row[2]), "entry_price": float(buy),
               "quantity": buy_qty, "exit_minute": minute(row[5]), "exit_price": float(sell),
               "exit_quantity": sell_qty, "buy_principal": principal, "gross_sales": sales,
               "fees": fee, "pnl": pnl, "reason": reason_key(row[13], multiple), "excel_row": rownum}
        lots.append(lot)
        by_date[date].append(lot)
    cumulative = 0
    daily_dates = []
    for rownum, row in enumerate(vrows[0][8:], 9):
        if row[0] is None:
            continue
        date = date_key(row[0])
        daily_dates.append(date)
        values = by_date[date]
        if not values:
            issues.append({"sheet": formulas.worksheets[0].title, "cell": f"A{rownum}", "kind": "no_detail"})
            continue
        start, end = min(lot["excel_row"] for lot in values), max(lot["excel_row"] for lot in values)
        if end - start + 1 != len(values):
            issues.append({"sheet": formulas.worksheets[0].title, "cell": f"A{rownum}", "kind": "noncontiguous_detail"})
        principal = sum(lot["buy_principal"] for lot in values)
        fee = sum(lot["fees"] for lot in values)
        pnl = sum(lot["pnl"] for lot in values)
        cumulative += pnl
        detail = "'거래내역'!"
        for col, formula, expected in (
            (2, f"=COUNT({detail}A{start}:A{end})", len(values)),
            (3, f"=SUM({detail}I{start}:I{end})", principal),
            (4, f"=SUM({detail}K{start}:K{end})", fee),
            (5, f"=SUM({detail}L{start}:L{end})", pnl),
            (6, f"=SUM(E$9:E{rownum})", cumulative),
            (7, f"=E{rownum}/C{rownum}", pnl / principal),
            (19, f"=F{rownum}", cumulative),
        ):
            check(0, rownum, col, formula, expected)
    endrow = 8 + len(daily_dates)
    pnl = sum(lot["pnl"] for lot in lots)
    principal = sum(lot["buy_principal"] for lot in lots)
    fee = sum(lot["fees"] for lot in lots)
    for col, formula, expected in (
        (1, f"=SUM(E9:E{endrow})", pnl), (2, f"=SUM(B9:B{endrow})", len(lots)),
        (3, f"=SUM(C9:C{endrow})", principal), (4, f"=SUM(D9:D{endrow})", fee),
        (6, "=A5/E5", pnl / SEED), (7, "=A5/C5", pnl / principal),
    ):
        check(0, 5, col, formula, expected)
    if vrows[0][4][4] != SEED or set(daily_dates) != set(by_date):
        issues.append({"kind": "summary_coverage_or_seed"})
    formula_cells = missing_cache = 0
    errors = []
    for si, sheet in enumerate(formulas):
        for ri, row in enumerate(frows[si]):
            for ci, value in enumerate(row):
                if isinstance(value, str) and value.startswith("="):
                    formula_cells += 1
                    missing_cache += vrows[si][ri][ci] is None
                if isinstance(vrows[si][ri][ci], str) and vrows[si][ri][ci].startswith(("#REF!", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "#N/A")):
                    errors.append(f"{sheet.title}!{openpyxl.utils.get_column_letter(ci+1)}{ri+1}")
    info = {"trade_sheet": formulas.worksheets[1].title, "daily_sheet": formulas.worksheets[0].title,
            "trade_range": f"A5:N{4+len(lots)}", "summary_range": "A5:G5", "formula_cells": formula_cells,
            "formula_cache_missing": missing_cache, "formula_errors": errors, "independent_formula_issues": issues,
            "pnl": pnl, "return_pct": float(number(pnl) / SEED * 100), "buy_principal": principal, "fees": fee,
            "trade_days": len(by_date), "fills": len(lots), "period_start": min(by_date), "period_end": max(by_date)}
    formulas.close()
    cached.close()
    return lots, info


def source_rows(multiple):
    trade_path = OUT / f"strategy10_v0{multiple}_x{multiple}_trades.csv"
    daily_path = OUT / f"strategy10_v0{multiple}_x{multiple}_daily.csv"
    with trade_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    lots = []
    for buy, sell in zip(rows[::2], rows[1::2]):
        assert buy["side"] == "BUY" and sell["side"] == "SELL"
        assert buy["execution_id"] == sell["execution_id"]
        if not buy["date"].startswith("2026"):
            continue
        lots.append({"date": buy["date"], "code": buy["code"], "entry_minute": int(buy["minute"]),
                     "entry_price": float(buy["price"]), "quantity": int(buy["quantity"]),
                     "exit_minute": int(sell["minute"]), "exit_price": float(sell["price"]),
                     "exit_quantity": int(sell["quantity"]), "buy_principal": int(buy["principal"]),
                     "gross_sales": int(sell["principal"]), "fees": int(buy["fee"]) + int(sell["fee"]),
                     "pnl": int(buy["cash_flow"]) + int(sell["cash_flow"]), "reason": sell["reason"],
                     "own_p0": float(buy["own_p0"]), "stop_policy": buy["stop_policy"],
                     "stop_price": buy["stop_price"], "bar_volume": int(buy["bar_volume"])})
    daily = defaultdict(int)
    for lot in lots:
        daily[lot["date"]] += lot["pnl"]
    with daily_path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["date"].startswith("2026"):
                assert daily[row["date"]] == int(row["pnl"])
    return lots, {"trades": str(trade_path.relative_to(ROOT)), "trades_sha256": digest(trade_path),
                  "daily": str(daily_path.relative_to(ROOT)), "daily_sha256": digest(daily_path)}


def key(lot):
    return lot["date"], lot["code"], lot["entry_minute"]


def raw_exit_checks(excel, source, multiple, market, cache):
    """Observe actual minute bars without assuming the external generator's code."""
    smap = {key(lot): lot for lot in source}
    findings = []
    for x in excel:
        s = smap.get(key(x))
        if s is None or (x["exit_minute"] == s["exit_minute"] and equal(x["exit_price"], s["exit_price"])):
            continue
        cache_key = x["date"], x["code"]
        if cache_key not in cache:
            cache[cache_key] = {bar["sortKey"]: bar for bar in market.option_bar_grid(*cache_key) if not bar["synthetic"]}
        bars = cache[cache_key]
        xb, sb = bars[x["exit_minute"]], bars[s["exit_minute"]]
        target = number(x["entry_price"]) * multiple
        findings.append({"excel_row": x["excel_row"], "date": x["date"], "code": x["code"],
                         "target": float(target), "excel_exit": {"minute": x["exit_minute"], "price": x["exit_price"], "reason": x["reason"]},
                         "s10_exit": {"minute": s["exit_minute"], "price": s["exit_price"], "reason": s["reason"]},
                         "excel_exit_bar": {field: xb[field] for field in ("open", "high", "low", "close")},
                         "s10_exit_bar": {field: sb[field] for field in ("open", "high", "low", "close")},
                         "s10_target_exact_high_touch": s["reason"].startswith("TARGET_") and equal(sb["high"], target),
                         "excel_target_better_fill_equals_open": x["reason"].startswith("TARGET_") and number(x["exit_price"]) > target and equal(x["exit_price"], xb["open"])})
    return {"findings": findings,
            "s10_exact_target_touch_but_excel_later": sum(item["s10_target_exact_high_touch"] and item["excel_exit"]["minute"] > item["s10_exit"]["minute"] for item in findings),
            "excel_target_above_goal_at_bar_open": sum(item["excel_target_better_fill_equals_open"] for item in findings)}


def run():
    sys.path.insert(0, str(ROOT))
    from backend.app.data_service import MarketDataService
    market, raw_cache = MarketDataService(), {}
    report = {"generated_at": datetime.now(timezone(timedelta(hours=9))).isoformat(),
              "comparison": "saved current S10 2026 per-fill results; workbook original unchanged",
              "source_code_sha256": digest(HERE / "strategy10_entry_stop_backtest.py"), "variants": {}}
    details = []
    fields = ("entry_price", "quantity", "exit_minute", "exit_price", "exit_quantity", "buy_principal", "gross_sales", "fees", "pnl", "reason")
    for multiple in (2, 3, 4, 5):
        version = f"S10-v0.{multiple}"
        path = ROOT / "backend/test" / f"하프컷리버스_{multiple}배청산_2026_일별거래내역.xlsx"
        before = digest(path)
        excel, info = workbook_rows(path, multiple)
        source, provenance = source_rows(multiple)
        duplicate_excel = [list(k) for k, count in Counter(map(key, excel)).items() if count > 1]
        duplicate_source = [list(k) for k, count in Counter(map(key, source)).items() if count > 1]
        assert not duplicate_excel and not duplicate_source, "Ambiguous entry-slot matching"
        xmap, smap = {key(lot): lot for lot in excel}, {key(lot): lot for lot in source}
        shared = sorted(xmap.keys() & smap.keys())
        excel_only = sorted(xmap.keys() - smap.keys())
        source_only = sorted(smap.keys() - xmap.keys())
        matches, counts, examples = 0, Counter(), []
        for slot in shared:
            x, s = xmap[slot], smap[slot]
            different = [field for field in fields if not equal(x[field], s[field])]
            if not different:
                matches += 1
            else:
                for field in different:
                    counts[field] += 1
                    details.append({"version": version, "kind": "field_difference", "date": slot[0], "code": slot[1],
                                    "entry_minute": slot[2], "excel_row": x["excel_row"], "field": field,
                                    "excel_value": x[field], "s10_value": s[field]})
                examples.append({"fields": different, "excel": x, "s10": s})
        for kind, slots, values in (("excel_only_entry", excel_only, xmap), ("s10_only_entry", source_only, smap)):
            for slot in slots:
                lot = values[slot]
                details.append({"version": version, "kind": kind, "date": slot[0], "code": slot[1], "entry_minute": slot[2],
                                "excel_row": lot.get("excel_row", ""), "field": "lot", "excel_value": json.dumps(lot, ensure_ascii=False) if kind.startswith("excel") else "",
                                "s10_value": json.dumps(lot, ensure_ascii=False) if kind.startswith("s10") else ""})
        xdates, sdates = {lot["date"] for lot in excel}, {lot["date"] for lot in source}
        missing_days = [{"date": date, "s10_fills": sum(lot["date"] == date for lot in source),
                         "s10_pnl": sum(lot["pnl"] for lot in source if lot["date"] == date)} for date in sorted(sdates - xdates)]
        common_delta = sum(xmap[slot]["pnl"] - smap[slot]["pnl"] for slot in shared)
        excel_only_pnl = sum(xmap[slot]["pnl"] for slot in excel_only)
        source_only_pnl = sum(smap[slot]["pnl"] for slot in source_only)
        source_pnl = sum(lot["pnl"] for lot in source)
        assert info["pnl"] - source_pnl == common_delta + excel_only_pnl - source_only_pnl
        budget_by_date = defaultdict(int)
        for lot in excel:
            budget_by_date[lot["date"]] += lot["buy_principal"] + lot["quantity"] * COMMISSION
        over_budget = [{"date": date, "buy_cost_with_fee": cost, "excess": cost - 5_000_000}
                       for date, cost in sorted(budget_by_date.items()) if cost > 5_000_000]
        report["variants"][version] = {"workbook": str(path.relative_to(ROOT)), "workbook_sha256": before, "workbook_original_unchanged": before == digest(path),
            "workbook_summary": info, "s10_source": provenance,
            "s10_summary": {"pnl": source_pnl, "return_pct": float(number(source_pnl) / SEED * 100), "fills": len(source), "trade_days": len(sdates),
                            "period_start": min(sdates), "period_end": max(sdates)},
            "matched_entry_slots": len(shared), "fully_equal_lots": matches, "different_matched_lots": len(shared) - matches,
            "different_fields": dict(counts), "excel_only_entries": len(excel_only), "s10_only_entries": len(source_only),
            "s10_missing_days_in_workbook": missing_days, "excel_extra_trade_dates": sorted(xdates - sdates),
            "s10_pnl_on_workbook_trade_dates": sum(lot["pnl"] for lot in source if lot["date"] in xdates),
            "s10_pnl_in_workbook_calendar_period": sum(lot["pnl"] for lot in source if min(xdates) <= lot["date"] <= max(xdates)),
            "pnl_delta_excel_minus_s10": info["pnl"] - source_pnl,
            "pnl_decomposition": {"matched_entry_lots_delta": common_delta, "excel_only_lots_pnl": excel_only_pnl, "s10_only_lots_pnl": source_only_pnl},
            "over_budget_days": over_budget, "different_lot_examples": examples[:20],
            "excel_only_examples": [xmap[slot] for slot in excel_only[:12]], "s10_only_examples": [smap[slot] for slot in source_only[:12]]}
        report["variants"][version]["s10_missing_date_fill_count"] = sum(lot["date"] not in xdates for lot in source)
        report["variants"][version]["raw_exit_checks"] = raw_exit_checks(excel, source, multiple, market, raw_cache)
    target = OUT / "s10_workbook_audit.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    with (OUT / "s10_workbook_differences.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["version", "kind", "date", "code", "entry_minute", "excel_row", "field", "excel_value", "s10_value"])
        writer.writeheader()
        writer.writerows(details)
    for version, item in report["variants"].items():
        print(json.dumps({"version": version, "xlsx_pnl": item["workbook_summary"]["pnl"], "s10_pnl": item["s10_summary"]["pnl"],
                          "formula_issues": len(item["workbook_summary"]["independent_formula_issues"]), "fully_equal_lots": item["fully_equal_lots"],
                          "matched_entry_slots": item["matched_entry_slots"], "different_fields": item["different_fields"],
                          "excel_only": item["excel_only_entries"], "s10_only": item["s10_only_entries"],
                          "over_budget_days": len(item["over_budget_days"])}))


if __name__ == "__main__":
    run()
