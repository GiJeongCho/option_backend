"""S1-v0.2 main specification adapter: recompute the supplied main specification from raw minutes.

The independent halfcut_main_spec_backtest primitives calculate signals/fills;
no prior halfcut/S8/S10 profit or lot file is an input. Excluded dates are kept
in a separate ledger with blank PnL, never as zero-return computed dates.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import json
import math
import platform
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import halfcut_main_spec_backtest as engine
from count_opportunities import PROFILE_PATH, derive_expiry_groups
from inventory import option_file_index

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE / "output"
SPEC = ROOT / "backend/docs/S11_main_원본명세_v1.0.txt"
VARIANTS = (2, 3, 4, 5, 6)
SIGNAL_FIELDS = ["signal_code", "signal_call_put", "signal_p0", "signal_minute", "signal_close",
                 "own_p0", "own_p0_minute", "decision_close", "pair_rule", "pair_series", "pair_product_kind",
                 "ma120_cross_minute", "ma120_cross_close", "ma120_cross_value", "order_ready_minute",
                 "ma120_gap_anchor", "ma120_cross_ma5", "ma120_cross_type", "ma120_prior_date",
                 "ma120_cross_prev_close", "ma120_cross_prev_value", "ma120_prior_code", "signal_prior_code"]
SOURCE_METADATA = {}
TRACE_FIELDS = ["mode", "target_multiple", "activation_minute", "p0_field", "source_buy_file", "source_buy_row",
                "source_sell_file", "source_sell_row", "order_sequence", "budget_before", "budget_after",
                "quantity_by_budget", "quantity_by_volume", "target_price"]
TRADE_FIELDS = ["strategy", "date", "campaign", "minute", "code", "call_put", "side", "reason", "stage",
                "quantity", "price", "principal", "fee", "cash_flow", "bar_volume", *SIGNAL_FIELDS,
                "execution_id", "entry_minute", "entry_price", "entry_cash_cost", "stop_policy", "stop_price", *TRACE_FIELDS]
DAILY_FIELDS = ["strategy", "date", "start_cash", "end_cash", "pnl", "trade_day", "signal_found", "entry_filled",
                "code", "call_put", "initial_positions", "campaign_count", "entry_quantity", "buy_principal",
                "gross_sales", "fees", "expired_quantity", "status"]


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_csv(path, rows, fields):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def plan_day(day, prior):
    """Keep missing-candidate-prior exclusion ahead of any order or PnL."""
    bars, side = day["bars"], day["side"]
    if day["conflict"]:
        return "conflicting_duplicate", [], []
    p0s = {code: found for code, b in bars.items() if (found := engine.p0_of(b))}
    halves = {code: engine.half_minute(bars[code], p0[0]) for code, p0 in p0s.items()}
    plans, trace = [], []
    for code, (p0c, p0_min, field) in sorted(p0s.items()):
        opposite = [other for other in p0s if side[other] != side[code]]
        opp = min(opposite, key=lambda other: (abs(p0s[other][0] - p0c), p0s[other][0], other)) if opposite else None
        snapshot = {"code": code, "p0": p0c, "p0_minute": p0_min, "p0_field": field,
                    "own_half": halves[code], "opposite": opp, "signal": halves.get(opp)}
        trace.append(snapshot)
        signal, own = halves.get(opp), halves[code]
        if opp is None or signal is None or not 911 <= signal < 1100 or signal not in bars[code]:
            snapshot["status"] = "no_eligible_actual_signal"
            continue
        if own is not None and own <= signal:
            snapshot["status"] = "own_half_first_or_same"
            continue
        p = {"code": code, "opp": opp, "p0": p0c, "p0_minute": p0_min, "p0_field": field,
             "opp_p0": p0s[opp][0], "signal": signal, "own_half": own, "decision_close": bars[code][signal]["cc"]}
        p.update(entry_type="below_p0" if p["decision_close"] < p0c else "ma120",
                 activation=signal if p["decision_close"] < p0c else None)
        plans.append(p)
        snapshot.update(entry_type=p["entry_type"], status="candidate")
    if any(day["invalid"].get(p["code"]) for p in plans):
        return "invalid_candidate_ohlc", [], trace
    ma_plans = [p for p in plans if p["entry_type"] == "ma120"]
    previous = prior["bars"] if prior else {}
    if any(not previous.get(p["code"]) for p in ma_plans):
        return "missing_prior_for_ma", [], trace
    for p in ma_plans:
        cross = engine.ma120_cross(bars[p["code"]], previous[p["code"]], p["signal"])
        if cross:
            p["activation"], p["cross_close"], p["cross_ma"] = cross
            # Preserve the exact rolling engine's previous comparison operands.
            _, pc = engine._reindexed(previous[p["code"]])
            cm, cc = engine._reindexed(bars[p["code"]])
            ratio = bars[p["code"]][min(bars[p["code"]])]["o"] / pc[-1]
            values = engine.pd.Series([value * ratio for value in pc] + cc, dtype="float64")
            rolling = values.rolling(120).mean()
            i = len(pc) + cm.index(p["activation"])
            p["cross_prev_close"], p["cross_prev_ma"] = float(values.iloc[i - 1]), float(rolling.iloc[i - 1])
    by_code = {p["code"]: p for p in plans}
    for snapshot in trace:
        if snapshot["code"] in by_code:
            p = by_code[snapshot["code"]]
            snapshot.update({key: p.get(key) for key in ("entry_type", "activation", "cross_close", "cross_ma", "cross_prev_close", "cross_prev_ma")})
    return "ok", [p for p in plans if p["activation"] is not None], trace


def load_group(path, kind, series):
    if path not in SOURCE_METADATA:
        dates, count, codes = set(), 0, {}
        with path.open(encoding="cp949", newline="") as stream:
            for row in csv.DictReader(stream):
                count += 1
                dates.add(row["거래일자"])
                codes.setdefault(row["종목코드"].removeprefix("KR4"), row["종목코드"])
        SOURCE_METADATA[path] = {"path": str(path.relative_to(ROOT)), "bytes": path.stat().st_size, "sha256": sha(path),
                                 "row_count": count, "min_trade_date": min(dates), "max_trade_date": max(dates),
                                 "encoding": "cp949", "original_codes": codes}
    day = engine.load_group(path, kind, series)
    day["original_codes"] = SOURCE_METADATA[path]["original_codes"]
    # NaN/Inf must not survive an OHLC validity check.
    for code, bars in day["bars"].items():
        for minute, bar in list(bars.items()):
            if not all(math.isfinite(bar[field]) for field in ("o", "h", "l", "c")):
                day["invalid"][code].add(minute)
                del bars[minute]
    day["bars"] = {code: bars for code, bars in day["bars"].items() if bars}
    return day


def raw_manifest(paths):
    result = []
    for index, path in enumerate(sorted(paths), 1):
        result.append({key: value for key, value in SOURCE_METADATA[path].items() if key != "original_codes"})
        if index % 100 == 0:
            print(f"Main manifest {index}/{len(paths)}", flush=True)
    return result


def run():
    files = option_file_index()
    dates = sorted(files)
    groups = [g for g in derive_expiry_groups(json.loads(PROFILE_PATH.read_text(encoding="utf-8")))
              if g["expiry_date"] in files and g["expiry_date"] <= engine.END_DATE]
    daily = {m: [] for m in VARIANTS}
    tapes = {m: [] for m in VARIANTS}
    ledgers = {m: [] for m in VARIANTS}
    excluded, candidates, used_files = [], [], set()
    for ordinal, group in enumerate(groups, 1):
        date, kind, series = group["expiry_date"], group["product_kind"], group["series"]
        index = dates.index(date)
        prior_date = dates[index - 1] if index else None
        used_files.add(files[date])
        day = load_group(files[date], kind, series)
        prior = None
        if prior_date:
            used_files.add(files[prior_date])
            prior = load_group(files[prior_date], kind, series)
        status, plans, trace = plan_day(day, prior)
        candidates.append({**group, "prior_date": prior_date, "status": status, "candidates": trace})
        if status != "ok":
            excluded.append({**group, "prior_date": prior_date, "status": status, "pnl": "", "source_file": str(files[date].relative_to(ROOT))})
            continue
        lots = engine.buy_lots(day, plans)
        source = str(files[date].relative_to(ROOT))
        for m in VARIANTS:
            version = f"S1-v0.{m}"
            row = {"strategy": version, "date": date, "pnl": 0, "trade_day": bool(lots), "signal_found": bool(plans),
                   "entry_filled": bool(lots), "code": "", "call_put": "", "initial_positions": len(lots), "campaign_count": len(lots),
                   "entry_quantity": 0, "buy_principal": 0, "gross_sales": 0, "fees": 0, "expired_quantity": 0,
                   "status": "filled" if lots else "no_trade"}
            for lot in lots:
                sell_min, sell, why, sell_row = engine.exit_lot(day["bars"][lot["code"]], lot, m)
                qty, buy_fee = lot["qty"], lot["qty"] * engine.FEE
                sales = sell * qty * engine.WON_PER_CENT
                pnl = sales - lot["principal"] - 2 * buy_fee
                target = lot["buy"] * m
                target = -(-target // 5) * 5 if target >= 1000 else target
                context = {"strategy": version, "date": date, "campaign": 1, "code": day["original_codes"][lot["code"]], "call_put": day["side"][lot["code"]],
                    "signal_code": day["original_codes"][lot["opp"]], "signal_call_put": day["side"][lot["opp"]], "signal_p0": lot["opp_p0"] / 100,
                    "signal_minute": lot["signal"], "signal_close": day["bars"][lot["opp"]][lot["signal"]]["c"],
                    "own_p0": lot["p0"] / 100, "own_p0_minute": lot["p0_minute"], "decision_close": lot["decision_close"] / 100,
                    "pair_rule": "exact_p0" if lot["p0"] == lot["opp_p0"] else "nearest_p0", "pair_series": series, "pair_product_kind": kind,
                    "ma120_cross_minute": lot["activation"] if lot["entry_type"] == "ma120" else "",
                    "ma120_cross_close": lot.get("cross_close", ""), "ma120_cross_value": lot.get("cross_ma", ""),
                    "ma120_cross_prev_close": lot.get("cross_prev_close", ""), "ma120_cross_prev_value": lot.get("cross_prev_ma", ""),
                    "order_ready_minute": engine.SESSION[engine.POS[lot["activation"]] + 1], "ma120_gap_anchor": "first_day_open",
                    "ma120_cross_ma5": "", "ma120_cross_type": "price_ma120", "ma120_prior_date": prior_date,
                    "ma120_prior_code": prior["original_codes"].get(lot["code"], "") if prior and lot["code"] in prior["bars"] else "",
                    "signal_prior_code": prior["original_codes"].get(lot["opp"], "") if prior and lot["opp"] in prior["bars"] else "",
                    "execution_id": f"{version}:{date}:{lot['code']}:{lot['order_seq']}", "entry_minute": lot["buy_minute"],
                    "entry_price": lot["buy"] / 100, "entry_cash_cost": lot["principal"] + buy_fee,
                    "stop_policy": "NO_PRICE_STOP" if lot["stop"] is None else "P0_0991_FLOOR",
                    "stop_price": "" if lot["stop"] is None else lot["stop"] / 100,
                    "mode": "range_adjusted", "target_multiple": m, "activation_minute": lot["activation"], "p0_field": lot["p0_field"],
                    "source_buy_file": source, "source_buy_row": lot["buy_row"], "source_sell_file": source, "source_sell_row": sell_row,
                    "order_sequence": lot["order_seq"], "budget_before": lot["budget_before"], "budget_after": lot["budget_after"],
                    "quantity_by_budget": lot["qty_budget"], "quantity_by_volume": lot["qty_volume"], "target_price": target / 100}
                entry_reason = "PAIR_ENTRY_BELOW_P0" if lot["entry_type"] == "below_p0" else "PAIR_ENTRY_MA120_CROSS"
                tapes[m].extend([
                    {**context, "minute": lot["buy_minute"], "side": "BUY", "stage": 1, "reason": entry_reason,
                     "quantity": qty, "price": lot["buy"] / 100, "principal": lot["principal"], "fee": buy_fee,
                     "cash_flow": -lot["principal"] - buy_fee, "bar_volume": day["bars"][lot["code"]][lot["buy_minute"]]["v"]},
                    {**context, "minute": sell_min, "side": "SELL", "stage": 2,
                     "reason": f"TARGET_{m}X_ALL" if why == "target" else "STOP_P0_0991" if why == "stop" else "LAST_TRADE_CLOSE",
                     "quantity": qty, "price": sell / 100, "principal": sales, "fee": buy_fee,
                     "cash_flow": sales - buy_fee, "bar_volume": day["bars"][lot["code"]][sell_min]["v"]},
                ])
                ledgers[m].append({**lot, "date": date, "mode": "range_adjusted", "multiple": m,
                                    "sell_minute": sell_min, "sell": sell, "sell_row": sell_row, "reason": why, "pnl": pnl, "file": source})
                row["pnl"] += pnl
                row["entry_quantity"] += qty
                row["buy_principal"] += lot["principal"]
                row["gross_sales"] += sales
                row["fees"] += 2 * buy_fee
                if why == "last_close": row["expired_quantity"] += qty
            daily[m].append(row)
        if ordinal % 25 == 0 or ordinal == len(groups):
            print(f"Main raw replay {ordinal}/{len(groups)}", flush=True)
    report = {"spec": "S1-v0.2 main v1.0 2026-11-23", "seed": engine.SEED, "daily_budget": engine.BUDGET,
              "expiry_mapping": "existing derived mapping; user authorized fallback", "official_mapping_verified": False,
              "candidate_expiry_days": len(groups), "computed_days": len(daily[2]), "excluded_days": excluded, "variants": {}}
    for m in VARIANTS:
        cash = engine.SEED
        for row in daily[m]:
            row["start_cash"] = cash
            cash += row["pnl"]
            row["end_cash"] = cash
        prefix = f"strategy1_main_v0{m}_x{m}"
        write_csv(OUT / f"{prefix}_daily.csv", daily[m], DAILY_FIELDS)
        write_csv(OUT / f"{prefix}_trades.csv", tapes[m], TRADE_FIELDS)
        write_csv(OUT / f"{prefix}_lots.csv", ledgers[m], engine.LOT_FIELDS)
        dates_used = [row["date"] for row in daily[m]]
        profits = {row["date"]: row["pnl"] for row in daily[m]}
        traded = {row["date"] for row in daily[m] if row["trade_day"]}
        years = {year: engine.stats([date for date in dates_used if date.startswith(year)], profits, traded)
                 for year in sorted({date[:4] for date in dates_used})}
        report["variants"][f"S1-v0.{m}"] = {"all": engine.stats(dates_used, profits, traded), "years": years,
                    "buy_fills": len(ledgers[m]), "fills_2026": sum(lot["date"].startswith("2026") for lot in ledgers[m]),
                    "exit_reasons": dict(Counter(lot["reason"] for lot in ledgers[m]))}
    write_csv(OUT / "strategy1_main_excluded_days.csv", excluded, ["expiry_date", "product_kind", "series", "prior_date", "status", "pnl", "source_file"])
    with (OUT / "strategy1_main_candidate_trace.jsonl").open("w", encoding="utf-8") as stream:
        for item in candidates:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    print("Main raw replay finished; recording source fingerprints", flush=True)
    sources = raw_manifest(used_files)
    october = ROOT / "backend/rowdata/코스피200_위클리옵션_2026년10월_1분.xlsx"
    manifest = {"generated_at": datetime.now(timezone.utc).isoformat(), "spec_sha256": sha(SPEC),
                "code_sha256": sha(Path(__file__)), "engine_code_sha256": sha(Path(engine.__file__)),
                "python_version": platform.python_version(), "packages": {name: importlib.metadata.version(name) for name in ("pandas", "numpy", "openpyxl")},
                "expiry_mapping": {"path": str(PROFILE_PATH.relative_to(ROOT)), "sha256": sha(PROFILE_PATH), "official_verified": False,
                                   "fallback_authorized_by_user": True, "groups": groups},
                "original_zip_files_present": [str(path.relative_to(ROOT)) for path in (ROOT / "backend/rowdata").rglob("*.zip")],
                "october_xlsx_sha256": sha(october), "october_matches_spec": sha(october) == "43e617cd2c6afef6de5e135410adc6853a295af430b348308f56cdb4ad1d6159",
                "raw_csv_files": sources}
    (OUT / "strategy1_main_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "strategy1_main_summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["variants"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    run()
