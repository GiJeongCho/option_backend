"""Independent S8-v0.2/3/4 raw-minute execution audit (stdlib only).

Run: python -B backend/analysis/option_5x/audit_s8_independent_execution.py
Only this file and output/audit_s8_independent_execution*.json/csv are written.
No production strategy, price, pairing, indicator, entry or exit helper is imported.
Failures mean saved results disagree with the reconstructed implementation.
Model limitations describe implementation-consistent but unproven live execution.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
OUTPUT = HERE / "output"
PREFIX = "audit_s8_independent_execution"
MULTIPLIER, FEE, TICK, BUDGET, SEED = 250_000, 500, .01, 5_000_000, 20_000_000
MINUTES = tuple((m // 60) * 100 + m % 60 for m in range(525, 920))
INDEX = {minute: i for i, minute in enumerate(MINUTES)}
DAY_MINUTES = tuple(m for m in MINUTES if m >= 900)
SERIES = re.compile(r"\b(\d{4}W\d)\b")
FILE_DATE = re.compile(r"_(\d{8})\.csv$")
FIELDS = (
    "signal_code", "signal_call_put", "signal_p0", "signal_minute", "signal_close",
    "own_p0", "own_p0_minute", "decision_close", "pair_rule", "pair_series",
    "pair_product_kind", "ma120_cross_minute", "ma120_cross_close",
    "ma120_cross_value", "order_ready_minute", "ma120_gap_anchor",
    "ma120_cross_ma5", "ma120_cross_type",
)
VARIANTS = (("S8-v0.2", "strategy8_v02_x2", 2),
            ("S8-v0.3", "strategy8_v03_x3", 3),
            ("S8-v0.4", "strategy8_v04_x4", 4))
LIMITATION_TYPES = (
    "buy_open_plus_tick_above_high", "entry_candle_stop_touch_ignored",
    "same_candle_target_stop_target_first", "stored_stop_outside_exit_ohlc",
    "reconstructed_stop_outside_exit_ohlc", "cash_exhaustion_buy_even_sells_first",
    "daily_cost_with_fees_above_5000000", "exit_quantity_above_10pct_volume",
    "floating_budget_boundary_changes_fill",
)


@dataclass
class Bar:
    minute: int
    open: float
    high: float
    low: float
    close: float
    volume: int
    lines: list[int] = field(default_factory=list)
    records: list[dict] = field(default_factory=list)


@dataclass
class Contract:
    code: str
    name: str
    side: str
    strike: float | None
    raw: dict[int, Bar] = field(default_factory=dict)
    # The execution grid may carry pre-09:00 closes; the MA grid never does.
    closes: dict[int, float | None] = field(default_factory=dict)


def kind(name):
    return "MONDAY" if "위클리M" in name else "THURSDAY"


def numeric(value):
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def same(actual, expected):
    if actual in ("", None) or expected in ("", None):
        return actual in ("", None) and expected in ("", None)
    a, b = numeric(actual), numeric(expected)
    if a is not None and b is not None:
        return a == b
    return str(actual) == str(expected)


def view(contract, minute, path):
    if minute is None:
        return None
    bar = contract.raw.get(minute)
    if bar is None:
        return {"source": str(path), "code": contract.code, "minute": minute,
                "actual": False, "forward_close": contract.closes.get(minute)}
    return {"source": str(path), "code": contract.code, "minute": minute,
            "actual": True, "open": bar.open, "high": bar.high, "low": bar.low,
            "close": bar.close, "volume": bar.volume, "source_lines": bar.lines,
            "original_csv_rows": bar.records}


class Audit:
    def __init__(self):
        self.failures = []
        self.limitations = []
        self.checks = defaultdict(Counter)
        self.manifest = {}
        self.snapshots = {}
        self.raw_stats = Counter()
        self.examples = []
        self.coverage = []
        self.position_metrics = defaultdict(Counter)
        self.evidence = {}
        self.raw_bars = {}
        self.saved_row_locations = {}
        self.numerical_details = []
        self.ma_arithmetic_metrics = Counter()

    def row_reference(self, context, row_in_day):
        key = (context["strategy"], context["date"], row_in_day)
        return self.saved_row_locations.get(key, {"strategy": key[0], "date": key[1], "row_in_day": key[2]})

    def record_evidence(self, context, evidence):
        key = f"{context['strategy']}:{context['date']}:position{context['position']}"
        if key not in self.evidence:
            def deduplicate(value):
                if isinstance(value, dict):
                    if "actual" in value and "source" in value and "code" in value:
                        match = FILE_DATE.search(Path(value["source"]).name)
                        date = match[1] if match else value["source"]
                        ref = f"{date}:{value['code']}:{value['minute']}"
                        self.raw_bars.setdefault(ref, value)
                        return {"raw_bar_ref": ref}
                    return {k: deduplicate(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [deduplicate(v) for v in value]
                return value
            compact = {k: v for k, v in evidence.items() if k != "saved_rows"}
            compact["saved_row_refs"] = [self.row_reference(context, (context["position"] - 1) * 2 + i + 1)
                                          for i in range(len(evidence["saved_rows"]))]
            self.evidence[key] = deduplicate(compact)
        return key

    def issue(self, category, check, context, detail):
        row = {"category": category, "check": check, **context, "detail": detail}
        (self.failures if category == "failure" else self.limitations).append(row)

    def check(self, check, condition, context, **detail):
        self.checks[check]["checked"] += 1
        self.checks[check]["passed" if condition else "failed"] += 1
        if not condition:
            self.issue("failure", check, context, detail)

    def compare(self, check, actual, expected, context):
        self.check(check, same(actual, expected), context, actual=actual, expected=expected)

    def limited(self, check, context, **detail):
        self.issue("model_limitation", check, context, detail)

    def read_saved(self, path):
        data = path.read_bytes()
        self.snapshots[path] = hashlib.sha256(data).hexdigest()
        self.manifest[str(path)] = {"sha256": self.snapshots[path], "bytes": len(data)}
        return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def raw_index():
    files = {}
    for directory in sorted((BACKEND / "rowdata").iterdir()):
        if not directory.is_dir() or "[파생 옵션 코스피200 위클리]일중 매매정보(1분)" not in directory.name:
            continue
        for path in directory.glob("*.csv"):
            match = FILE_DATE.search(path.name)
            if match and match[1] >= "20230801":
                if match[1] in files:
                    raise ValueError(f"Duplicate raw date {match[1]}")
                files[match[1]] = path
    return dict(sorted(files.items()))


def expiry_groups(profile):
    """Reconstruct the catalog's observed expiry grouping, not official calendars."""
    latest = max(profile["per_date"])
    groups = {}
    for row in profile["codes"]:
        key = (kind(row["name"]), row["series"])
        groups[key] = max(groups.get(key, ""), row["last_trade_date"])
    return [{"product_kind": k, "series": s, "expiry_date": d}
            for (k, s), d in sorted(groups.items(), key=lambda item: item[1])
            if d >= "20230801" and not (d == latest and s[:4] > latest[2:6])]


def load_raw(path, group, audit):
    """Parse actual DRV rows; merge duplicates in file order, then forward-fill.

    'Actual' means a valid CSV row exists, even if its reported volume is zero.
    This intentionally reproduces the source loader's >=2 distinct bars rule.
    """
    stat = path.stat()
    audit.manifest[str(path)] = {"bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                                 "fingerprint": "size+mtime; raw contents not hashed"}
    contracts = {}
    with path.open(encoding="cp949", newline="") as source:
        reader = csv.DictReader(source)
        for row in reader:
            if row["시장ID"] != "DRV" or kind(row["종목명"]) != group["product_kind"]:
                continue
            series = SERIES.search(row["종목명"])
            if series is None or series[1] != group["series"]:
                continue
            try:
                minute = int(row["기준시각"].strip())
                o, h, l, c = (float(row[key]) for key in ("시가", "고가", "저가", "종가"))
                volume = int(float(row["거래량"]))
            except (ValueError, TypeError):
                audit.raw_stats["malformed_matching_rows_skipped"] += 1
                continue
            if minute not in INDEX:
                audit.raw_stats["matching_rows_outside_0845_1519"] += 1
                continue
            audit.raw_stats["matching_actual_rows_read"] += 1
            code = row["종목코드"]
            contract = contracts.setdefault(code, Contract(code, row["종목명"], row["콜풋구분"],
                                                          numeric(row.get("행사가격"))))
            existing = contract.raw.get(minute)
            if existing:
                audit.raw_stats["duplicate_rows_merged"] += 1
                existing.high = max(existing.high, h)
                existing.low = min(existing.low, l)
                existing.close = c
                existing.volume += volume
                existing.lines.append(reader.line_num)
                existing.records.append(dict(row))
            else:
                contract.raw[minute] = Bar(minute, o, h, l, c, volume,
                                          [reader.line_num], [dict(row)])
    result = {}
    for code, contract in contracts.items():
        if len(contract.raw) < 2:
            audit.raw_stats["single_bar_contracts_excluded"] += 1
            continue
        previous = None
        for minute in MINUTES:
            if minute in contract.raw:
                previous = contract.raw[minute].close
            contract.closes[minute] = previous
        result[code] = contract
    return result


def observations(contracts):
    values = {}
    for code, contract in contracts.items():
        for minute in sorted(m for m in contract.raw if 900 <= m <= 910):
            bar = contract.raw[minute]
            eligible = [(key, getattr(bar, key)) for key in ("open", "close", "high", "low")
                        if .4 <= getattr(bar, key) <= 1.2]
            if eligible:
                key, value = eligible[0]
                values[code] = {"p0": value, "minute": minute, "field": key}
                break
    return values


def half_close(contract, p0, *, accepted=True, start=900):
    threshold = p0 / 2 + 1e-9
    return next((m for m in sorted(contract.raw)
                 if m >= (max(911, start) if accepted else start)
                 and contract.raw[m].close <= threshold), None)


def day_closes(contract):
    previous = None
    values = []
    for minute in DAY_MINUTES:
        if minute in contract.raw:
            previous = contract.raw[minute].close
        values.append(previous)
    return values


def independent_ma(current, prior, *, diagnostics=None):
    now = day_closes(current)
    first = next((current.raw[m].open for m in sorted(current.raw) if m >= 900), None)
    before, factor = [], None
    if prior and first:
        previous = day_closes(prior)
        last = next((v for v in reversed(previous) if v is not None), None)
        if last is not None and last > 0:
            factor = first / last
            before = [None if v is None else v * factor for v in previous]
    combined = before + now
    means, fsum_means = {}, {}
    for j, minute in enumerate(DAY_MINUTES):
        end = len(before) + j + 1
        window = combined[max(0, end - 120):end]
        valid = len(window) == 120 and None not in window
        means[minute] = sum(window) / 120 if valid else None
        fsum_means[minute] = math.fsum(window) / 120 if valid else None
        if valid and diagnostics is not None:
            diagnostics["ma120_full_windows_compared"] += 1
            diagnostics["sum_vs_fsum_unequal_binary_values"] += means[minute] != fsum_means[minute]
            diagnostics["max_absolute_ma120_value_difference"] = max(
                diagnostics["max_absolute_ma120_value_difference"], abs(means[minute] - fsum_means[minute]))
    if diagnostics is not None:
        for minute in DAY_MINUTES[1:]:
            previous = MINUTES[INDEX[minute] - 1]
            if minute not in current.raw or current.closes[previous] is None or means[minute] is None or means[previous] is None:
                continue
            ordinary = current.closes[previous] <= means[previous] and current.closes[minute] > means[minute]
            precise = current.closes[previous] <= fsum_means[previous] and current.closes[minute] > fsum_means[minute]
            diagnostics["close_cross_predicates_compared"] += 1
            diagnostics["sum_vs_fsum_different_close_cross_predicates"] += ordinary != precise
    return means, factor


def reconstruct(contracts, prior, group, *, arithmetic="production_float", trace=None, ma_diagnostics=None):
    obs = observations(contracts)
    halves = {code: half_close(contracts[code], p["p0"]) for code, p in obs.items()}
    plans = []
    signal_found = False
    for code in sorted(obs, key=lambda c: (obs[c]["p0"], c)):
        contract, own = contracts[code], obs[code]
        p0 = own["p0"]
        opposite = [c for c in obs if contracts[c].side != contract.side]
        if not opposite:
            continue
        mate = min(opposite, key=lambda c: (round(abs(obs[c]["p0"] - p0), 8), obs[c]["p0"], c))
        decision = halves[mate]
        if decision is None or decision >= 1100 or (halves[code] is not None and halves[code] <= decision):
            continue
        signal_found = True
        close = contract.closes[decision]
        if close is None:
            continue
        means, factor = independent_ma(contract, prior.get(code), diagnostics=ma_diagnostics)
        cross = None
        if close < p0:
            ready = MINUTES[INDEX[decision] + 1]
            branch = "below_p0"
        else:
            for minute in MINUTES[INDEX[decision]:INDEX[1100] + 1]:
                prev = MINUTES[INDEX[minute] - 1]
                if (minute in contract.raw and contract.closes[prev] is not None
                        and means.get(minute) is not None and means.get(prev) is not None
                        and contract.closes[prev] <= means[prev] and contract.closes[minute] > means[minute]):
                    cross = minute
                    break
            if cross is None or cross >= 1100:
                continue
            ready = MINUTES[INDEX[cross] + 1]
            branch = "ma120_cross"
        metadata = {
            "signal_code": mate, "signal_call_put": contracts[mate].side,
            "signal_p0": obs[mate]["p0"], "signal_minute": decision,
            "signal_close": contracts[mate].raw[decision].close,
            "own_p0": p0, "own_p0_minute": own["minute"], "decision_close": close,
            "pair_rule": "exact_p0" if abs(p0 - obs[mate]["p0"]) < 1e-9 else "nearest_p0",
            "pair_series": group["series"], "pair_product_kind": group["product_kind"],
            "ma120_cross_minute": cross or "",
            "ma120_cross_close": contract.closes[cross] if cross else "",
            "ma120_cross_value": means[cross] if cross else "",
            "order_ready_minute": ready, "ma120_gap_anchor": "first_day_open",
            "ma120_cross_ma5": "", "ma120_cross_type": "price_ma120" if cross else "",
        }
        distances = [round(abs(obs[c]["p0"] - p0), 8) for c in opposite]
        distance = min(distances)
        tied = sorted((c for c in opposite if round(abs(obs[c]["p0"] - p0), 8) == distance),
                      key=lambda c: (obs[c]["p0"], c))
        plans.append({"code": code, "p0": p0, "ready": ready, "branch": branch,
                      "metadata": metadata, "own_half": halves[code], "means": means,
                      "gap_factor": factor, "p0_source": own, "mate_p0_source": obs[mate],
                      "tied_opposite_candidates": [{"code": c, "p0": obs[c]["p0"]} for c in tied]})
    remaining = Decimal(BUDGET) if arithmetic == "decimal_spec" else float(BUDGET)
    fills = []
    for minute in MINUTES[INDEX[911]:INDEX[1100] + 1]:
        if remaining <= 0:
            break
        for plan in plans:
            if remaining <= 0:
                break
            if minute < plan["ready"] or (plan["own_half"] is not None and minute > plan["own_half"]):
                continue
            bar = contracts[plan["code"]].raw.get(minute)
            if not bar:
                continue
            price = bar.open + TICK
            if price <= plan["p0"] / 2 + 1e-9:
                continue
            # Reproduce the implementation's principal-only floor, then charge fees.
            unit = ((Decimal(str(bar.open)) + Decimal("0.01")) * MULTIPLIER
                    if arithmetic == "decimal_spec" else price * MULTIPLIER)
            quantity = min(int(remaining // unit), int(bar.volume * .1))
            if trace is not None and plan["code"] == "KR4BAFBXA388" and 916 <= minute <= 928:
                trace.append({"minute": minute, "code": plan["code"], "raw_open": str(bar.open),
                              "open_plus_tick_float_repr": repr(price), "budget_before_repr": repr(remaining),
                              "budget_before_hex": remaining.hex() if isinstance(remaining, float) else None,
                              "unit_principal_repr": repr(unit), "budget_floor_quantity": int(remaining // unit),
                              "bar_volume": bar.volume, "volume_cap": int(bar.volume * .1), "quantity": quantity})
            if quantity <= 0:
                continue
            # Preserve left-to-right float arithmetic: regrouping this expression
            # changes a last-contract floor on 2026-09-14 by ~1e-9 KRW.
            # This is a code reproduction detail, not economically meaningful cash.
            if arithmetic == "decimal_spec":
                cost = quantity * unit + quantity * FEE
            elif arithmetic == "regrouped_float":
                cost = quantity * (price * MULTIPLIER + FEE)
            else:
                cost = quantity * price * MULTIPLIER + quantity * FEE
            remaining -= cost
            fills.append({**plan, "minute": minute, "price": price, "quantity": quantity,
                          "cost": float(cost), "remaining_budget": float(remaining)})
    sides = {contracts[p["code"]].side for p in fills}
    status = ("matched_buy_both" if len(sides) == 2 else "matched_buy_call" if "CALL" in sides
              else "matched_buy_put" if "PUT" in sides else "pair_signal_unfilled" if signal_found
              else "no_pair_signal" if obs else "no_candidate")
    return fills, {"status": status, "signal_found": signal_found,
                   "eligible_p0_contracts": len(obs), "entry_plans": len(plans)}


def liquidation(fill, contract, multiple):
    stop, target = fill["p0"] / 2, fill["price"] * multiple
    # Deliberately exclude the entry candle, matching the implementation.
    for minute in sorted(m for m in contract.raw if m > fill["minute"]):
        bar = contract.raw[minute]
        hit_target = bar.high + 1e-9 >= target + TICK
        hit_stop = bar.low <= stop + 1e-9
        if hit_target or hit_stop:
            return {"minute": minute, "price": target if hit_target else stop,
                    "reason": f"TARGET_{multiple}X_ALL" if hit_target else "STOP_HALF",
                    "both": hit_target and hit_stop, "stop": stop, "target": target}
    minute = max(contract.raw)
    return {"minute": minute, "price": contract.raw[minute].close, "reason": "SETTLE",
            "both": False, "stop": stop, "target": target}


def expected_rows(fill, exit_, contract, sid, date):
    rows = []
    for side, minute, price, reason, stage in (
        ("BUY", fill["minute"], fill["price"], "PAIR_ENTRY_" + fill["branch"].upper(), 1),
        ("SELL", exit_["minute"], exit_["price"], exit_["reason"], 2),
    ):
        principal = fill["quantity"] * price * MULTIPLIER
        fee = fill["quantity"] * FEE
        cash = -(principal + fee) if side == "BUY" else principal - fee
        rows.append({"strategy": sid, "date": date, "campaign": 1, "minute": minute,
                     "code": contract.code, "call_put": contract.side, "side": side,
                     "reason": reason, "stage": stage, "quantity": fill["quantity"],
                     "price": round(price, 4), "principal": round(principal), "fee": fee,
                     "cash_flow": round(cash), "bar_volume": "", **fill["metadata"]})
    return rows


def evidence(fill, exit_, current, prior, path, prior_path, saved):
    contract = current[fill["code"]]
    meta = fill["metadata"]
    mate = current[meta["signal_code"]]
    cross = meta["ma120_cross_minute"]
    previous = MINUTES[INDEX[cross] - 1] if cross else None
    early = half_close(mate, meta["signal_p0"], accepted=False,
                       start=fill["mate_p0_source"]["minute"])
    first = min((m for m in contract.raw if m >= 900), default=None)
    prior_contract = prior.get(contract.code)
    prior_last = max((m for m in prior_contract.raw if m >= 900), default=None) if prior_contract else None
    return {
        "saved_rows": saved, "own_p0_selection": fill["p0_source"],
        "own_p0_bar": view(contract, meta["own_p0_minute"], path),
        "signal_p0_selection": fill["mate_p0_source"],
        "signal_p0_bar": view(mate, fill["mate_p0_source"]["minute"], path),
        "opposite_tie_candidates": fill["tied_opposite_candidates"],
        "signal_first_threshold_close_after_p0": view(mate, early, path),
        "signal_first_accepted_close": view(mate, meta["signal_minute"], path),
        "own_decision_bar": view(contract, meta["signal_minute"], path),
        "own_first_accepted_half_close": fill["own_half"],
        "branch": fill["branch"], "order_ready_minute": fill["ready"],
        "ma120_gap_factor": fill["gap_factor"],
        "current_first_day_open": view(contract, first, path),
        "prior_same_code_last_day_close": view(prior_contract, prior_last, prior_path) if prior_contract else None,
        "cross_bar": view(contract, cross or None, path),
        "previous_cross_bar": view(contract, previous, path),
        "cross_ma120": fill["means"].get(cross),
        "previous_cross_ma120": fill["means"].get(previous),
        "entry_bar": view(contract, fill["minute"], path),
        "exit_bar": view(contract, exit_["minute"], path),
        "reconstructed_exit": exit_, "remaining_daily_budget_with_fees": fill["remaining_budget"],
    }


def audit_position(audit, fill, exit_, current, prior, path, prior_path, saved, context):
    c = current[fill["code"]]
    bar = c.raw[fill["minute"]]
    meta = fill["metadata"]
    ev = evidence(fill, exit_, current, prior, path, prior_path, saved)
    metrics = audit.position_metrics[context["strategy"]]
    metrics["independently_replayed_buy_positions"] += 1
    metrics["branch_" + fill["branch"]] += 1
    metrics["pair_" + meta["pair_rule"]] += 1
    metrics["p0_selected_from_" + fill["p0_source"]["field"]] += 1
    if len(fill["tied_opposite_candidates"]) > 1:
        metrics["closest_pair_tie_break_positions"] += 1
    if ev["signal_first_threshold_close_after_p0"] and early_minute(ev) < meta["signal_minute"]:
        metrics["threshold_close_earlier_than_accepted_signal_positions"] += 1
    if not ev["own_decision_bar"]["actual"]:
        metrics["decision_uses_forward_filled_close_positions"] += 1
    audit.check("fill_after_confirmed_signal", fill["minute"] > meta["signal_minute"], context)
    audit.check("fill_after_cross_confirmation", not meta["ma120_cross_minute"] or
                fill["minute"] > meta["ma120_cross_minute"], context)
    audit.check("entry_at_or_before_1100", fill["minute"] <= 1100, context)
    audit.check("entry_volume_10pct", fill["quantity"] <= int(bar.volume * .1), context,
                quantity=fill["quantity"], actual_volume=bar.volume)
    audit.check("fill_above_stop", fill["price"] > fill["p0"] / 2 + 1e-9, context)
    audit.check("own_half_does_not_precede_signal", fill["own_half"] is None or
                fill["own_half"] > meta["signal_minute"], context)
    # These statements apply to independently matched rows; field comparisons below
    # separately establish whether the saved trades have these properties.
    flags = []
    if fill["price"] > bar.high + 1e-9:
        flags.append(("buy_open_plus_tick_above_high", {"fill": fill["price"], "high": bar.high}))
    if bar.low <= exit_["stop"] + 1e-9:
        flags.append(("entry_candle_stop_touch_ignored", {"stop": exit_["stop"], "low": bar.low,
                       "intrabar_order_unknown": True}))
    if exit_["both"]:
        flags.append(("same_candle_target_stop_target_first", {"optimistic_exit": exit_["price"],
                       "stop_first_alternative_pnl_delta": round((exit_["stop"] - exit_["price"]) *
                                                                 fill["quantity"] * MULTIPLIER)}))
    if fill["remaining_budget"] < -1e-7:
        flags.append(("daily_cost_with_fees_above_5000000", {"overrun": -fill["remaining_budget"]}))
    if exit_["reason"] == "STOP_HALF":
        xbar = c.raw[exit_["minute"]]
        if not xbar.low - 1e-9 <= exit_["price"] <= xbar.high + 1e-9:
            flags.append(("reconstructed_stop_outside_exit_ohlc", {"stop": exit_["price"]}))
    # Explicitly inspect stored stops even when reconstruction disagrees.
    if len(saved) > 1 and saved[1].get("reason") == "STOP_HALF":
        stored_bar = c.raw.get(int(saved[1]["minute"]))
        price = float(saved[1]["price"])
        if stored_bar and not stored_bar.low - 1e-9 <= price <= stored_bar.high + 1e-9:
            ev["stored_exit_bar"] = view(c, stored_bar.minute, path)
            flags.append(("stored_stop_outside_exit_ohlc", {"stored_stop": price,
                           "stored_exit_minute": stored_bar.minute}))
    if len(saved) > 1:
        xbar = c.raw.get(int(saved[1]["minute"]))
        if xbar and int(saved[1]["quantity"]) > int(xbar.volume * .1):
            flags.append(("exit_quantity_above_10pct_volume", {"quantity": int(saved[1]["quantity"]),
                           "actual_exit_volume": xbar.volume}))
    for name, detail in flags:
        audit.limited(name, context, **detail, evidence_ref=audit.record_evidence(context, ev))
    tags = {name for name, _ in flags}
    if meta["pair_rule"] == "nearest_p0":
        tags.add("closest_pair")
    if len(fill["tied_opposite_candidates"]) > 1:
        tags.add("pair_tie_break")
    if ev["signal_first_threshold_close_after_p0"] and early_minute(ev) < meta["signal_minute"]:
        tags.add("early_threshold_vs_accepted_signal")
    tags.add(fill["branch"])
    # One representative per version/tag plus the requested dated examples.
    for tag in sorted(tags):
        if not any(r["strategy"] == context["strategy"] and r["tag"] == tag for r in audit.examples):
            audit.examples.append({**context, "tag": tag, "evidence_ref": audit.record_evidence(context, ev)})
    if context["date"] in ("20260105", "20260112", "20260115", "20260319"):
        audit.examples.append({**context, "tag": "requested_actual_date", "evidence_ref": audit.record_evidence(context, ev)})


def early_minute(ev):
    return ev["signal_first_threshold_close_after_p0"]["minute"]


def budget_boundary_diagnostic(audit, current, prior, group, path):
    """Trace the real 20260914 discrepancy without tolerances or strategy calls."""
    date, code = group["expiry_date"], "KR4BAFBXA388"
    if date != "20260914" or code not in current:
        return
    details, mode_fills = {}, {}
    for mode in ("production_float", "regrouped_float", "decimal_spec"):
        trace = []
        fills, _ = reconstruct(current, prior, group, arithmetic=mode, trace=trace)
        mode_fills[mode] = fills
        details[mode] = {
            "cost_expression": {"production_float": "q * fill * 250000 + q * 500 (left to right)",
                                "regrouped_float": "q * (fill * 250000 + 500)",
                                "decimal_spec": "Decimal(raw open) + Decimal('0.01'); exact-decimal cost and principal floor"}[mode],
            "fills": [{k: f[k] for k in ("code", "minute", "price", "quantity", "cost", "remaining_budget")} for f in fills],
            "budget_decisions_for_focus_contract": trace,
        }
    source_ref = audit.record_evidence({"strategy": "numerical", "date": date, "position": 1},
        {"saved_rows": [], "raw_0917": view(current[code], 917, path),
         "raw_0928": view(current[code], 928, path),
         "prior_cost_bars_0913": [view(current[c], 913, path) for c in sorted(current)
                                  if c in {f["code"] for f in details["production_float"]["fills"]}]})
    key = "20260914_binary_float_budget_floor"
    local_pnl = {}
    for sid, _, multiple in VARIANTS:
        local_pnl[sid] = {}
        for mode, fills in mode_fills.items():
            last_fill = fills[-1]
            exit_ = liquidation(last_fill, current[last_fill["code"]], multiple)
            proceeds = last_fill["quantity"] * exit_["price"] * MULTIPLIER - last_fill["quantity"] * FEE
            local_pnl[sid][mode] = {"entry_minute": last_fill["minute"], "exit": exit_,
                                    "net_pnl": round(proceeds - last_fill["cost"])}
    audit.numerical_details.append({
        "id": key, "date": date, "code": code, "raw_evidence_ref": source_ref,
        "diagnosis": "Not an MA120 sum or sliding-window discrepancy. This entry uses below_p0, ready at 09:13. Reassociation of cash-cost multiplication changes a principal-floor boundary.",
        "production_boundary": "09:17 remaining=57499.99999999977, unit principal=57500.0, floor=0; 09:28 raw open=0.21, fill=0.22, principal=55000, floor=1 (matches stored BUY).",
        "mathematical_boundary": "Exact decimal remaining=57500.00 permits one 0.23 contract at 09:17 under the IMPLEMENTATION's principal-only floor, then a 500 fee overruns the budget. A fee-inclusive mathematical budget would reject it; that is a separate rule change.",
        "exact_5000000_fee_inclusive_budget_at_0917": {"remaining": "57500.00", "one_contract_total": "58000.00", "quantity": 0},
        "saved_vs_decimal_pnl_effect": "For the final one-contract lot only, decimal principal-only replay exits 09:20 instead of 09:29, with the same 0.21 stop; net PnL is 2500 KRW lower in each variant. This is not an alternate-portfolio backtest.",
        "tolerance_policy": "No rounding/epsilon is added to budget or MA comparisons. Saved numeric values are compared with exact parsed float equality. Only the explicit production 1e-9 stop/target thresholds remain.",
        "replays": details,
        "final_lot_pnl_by_variant_and_arithmetic": local_pnl,
    })
    for sid, _, _ in VARIANTS:
        audit.limited("floating_budget_boundary_changes_fill", {"strategy": sid, "date": date,
                      "code": code, "minute": 928, "position": len(details["production_float"]["fills"])},
                      numerical_detail_ref=key)


def direct_saved_checks(audit, rows, contracts, path, sid, date):
    """Inspect every saved row even if fill count/order disagrees with replay."""
    obs = observations(contracts)
    volume = Counter()
    for n, row in enumerate(rows):
        ctx = {"strategy": sid, "date": date, "row_in_day": n + 1,
               "code": row["code"], "minute": row["minute"]}
        contract = contracts.get(row["code"])
        minute = int(row["minute"])
        bar = contract.raw.get(minute) if contract else None
        audit.check("saved_execution_has_actual_raw_bar", bar is not None, ctx,
                    source=str(path), saved_row=row)
        if not bar:
            continue
        audit.compare("saved_direction", row["call_put"], contract.side, ctx)
        q, price = int(row["quantity"]), float(row["price"])
        audit.check("saved_quantity_positive", q > 0, ctx)
        audit.compare("saved_principal", row["principal"], round(q * price * MULTIPLIER), ctx)
        audit.compare("saved_fee", row["fee"], q * FEE, ctx)
        expected_cash = -(q * price * MULTIPLIER + q * FEE) if row["side"] == "BUY" else q * price * MULTIPLIER - q * FEE
        audit.compare("saved_cash_flow", row["cash_flow"], round(expected_cash), ctx)
        if row["side"] != "BUY":
            continue
        audit.compare("saved_buy_open_plus_tick", price, round(bar.open + TICK, 4), ctx)
        audit.check("saved_buy_cutoff", minute <= 1100, ctx)
        audit.check("saved_signal_then_fill", minute > int(row["signal_minute"]), ctx)
        volume[(contract.code, minute)] += q
        own = obs.get(contract.code)
        audit.check("saved_own_p0_eligible", own is not None, ctx)
        if own is None:
            continue
        audit.compare("saved_own_p0_value", row["own_p0"], own["p0"], ctx)
        audit.compare("saved_own_p0_time", row["own_p0_minute"], own["minute"], ctx)
        opposite = [c for c in obs if contracts[c].side != contract.side]
        chosen = min(opposite, key=lambda c: (round(abs(obs[c]["p0"] - own["p0"]), 8), obs[c]["p0"], c)) if opposite else None
        audit.compare("saved_closest_pair_not_atm", row["signal_code"], chosen, ctx)
        if chosen:
            sig = half_close(contracts[chosen], obs[chosen]["p0"])
            audit.compare("saved_signal_first_accepted_time", row["signal_minute"], sig, ctx)
            audit.compare("saved_signal_p0", row["signal_p0"], obs[chosen]["p0"], ctx)
            audit.compare("saved_signal_close", row["signal_close"], contracts[chosen].raw[sig].close if sig else None, ctx)
            audit.compare("saved_signal_direction", row["signal_call_put"], contracts[chosen].side, ctx)
            audit.compare("saved_same_week", row["pair_series"], SERIES.search(contract.name)[1], ctx)
            audit.compare("saved_same_product", row["pair_product_kind"], kind(contract.name), ctx)
            decision = contract.closes.get(sig)
            audit.compare("saved_own_decision_close", row["decision_close"], decision, ctx)
            if decision is not None:
                expected_reason = "PAIR_ENTRY_BELOW_P0" if decision < own["p0"] else "PAIR_ENTRY_MA120_CROSS"
                audit.compare("saved_decision_branch", row["reason"], expected_reason, ctx)
    for (code, minute), qty in volume.items():
        audit.check("saved_aggregate_volume_10pct", qty <= int(contracts[code].raw[minute].volume * .1),
                    {"strategy": sid, "date": date, "code": code, "minute": minute}, quantity=qty,
                    actual_volume=contracts[code].raw[minute].volume)


def daily_checks(audit, daily, rows, expected, fills, status, sid, date, previous_cash):
    ctx = {"strategy": sid, "date": date}
    buys = [r for r in rows if r["side"] == "BUY"]
    sells = [r for r in rows if r["side"] == "SELL"]
    sums = {"entry_quantity": sum(int(r["quantity"]) for r in buys),
            "buy_principal": sum(int(r["principal"]) for r in buys),
            "gross_sales": sum(int(r["principal"]) for r in sells),
            "fees": sum(int(r["fee"]) for r in rows),
            "expired_quantity": sum(int(r["quantity"]) for r in sells if r["reason"] == "SETTLE"),
            "pnl": sum(int(r["cash_flow"]) for r in rows),
            "initial_positions": len(buys), "campaign_count": len(buys)}
    audit.compare("daily_cash_chain", daily["start_cash"], previous_cash, ctx)
    audit.compare("daily_end_cash", daily["end_cash"], previous_cash + sums["pnl"], ctx)
    for field_, value in sums.items():
        audit.compare("daily_" + field_, daily[field_], value, ctx)
    audit.compare("daily_status", daily["status"], status["status"], ctx)
    for key, value in (("signal_found", status["signal_found"] or bool(fills)),
                       ("entry_filled", bool(fills)), ("trade_day", bool(fills))):
        audit.compare("daily_" + key, daily[key], value, ctx)
    audit.check("daily_principal_5000000", sums["buy_principal"] <= BUDGET, ctx,
                actual=sums["buy_principal"])
    expected_pnl = sum(int(row["cash_flow"]) for row in expected)
    audit.compare("daily_independent_replay_pnl", daily["pnl"], expected_pnl, ctx)
    by_code = Counter()
    for row in rows:
        by_code[row["code"]] += int(row["quantity"]) * (1 if row["side"] == "BUY" else -1)
    audit.check("daily_no_unclosed_contracts", not any(by_code.values()), ctx, balances=dict(by_code))
    # Stored rows are BUY/SELL pairs, not chronological. Same-minute SELL before BUY
    # maximizes available cash: shortages here cannot be fixed by intrabar ordering.
    cash = previous_cash
    for row in sorted(enumerate(rows), key=lambda item: (int(item[1]["minute"]), item[1]["side"] == "BUY", item[0])):
        n, r = row
        before = cash
        cash += int(r["cash_flow"])
        if r["side"] == "BUY" and cash < 0:
            audit.limited("cash_exhaustion_buy_even_sells_first", {**ctx, "code": r["code"],
                           "minute": r["minute"], "row_in_day": n + 1}, cash_before=before,
                           buy_cost=-int(r["cash_flow"]), cash_after=cash,
                           stored_row_ref=audit.row_reference(ctx, n + 1),
                           same_minute_order="all sells before all buys (optimistic cash availability)")
    return previous_cash + sums["pnl"]


def run():
    start = time.monotonic()
    audit = Audit()
    files = raw_index()
    profile_path = OUTPUT / "data_profile.json"
    profile_bytes = profile_path.read_bytes()
    audit.snapshots[profile_path] = hashlib.sha256(profile_bytes).hexdigest()
    audit.manifest[str(profile_path)] = {"sha256": audit.snapshots[profile_path], "bytes": len(profile_bytes)}
    groups = expiry_groups(json.loads(profile_bytes))
    daily, trades, by_date = {}, {}, {}
    for sid, stem, _ in VARIANTS:
        daily[sid] = audit.read_saved(OUTPUT / (stem + "_daily.csv"))
        trades[sid] = audit.read_saved(OUTPUT / (stem + "_trades.csv"))
        by_date[sid] = defaultdict(list)
        for source_line, r in enumerate(trades[sid], 2):
            by_date[sid][r["date"]].append(r)
            row_in_day = len(by_date[sid][r["date"]])
            audit.saved_row_locations[(sid, r["date"], row_in_day)] = {
                "source": stem + "_trades.csv", "csv_line": source_line,
                "strategy": sid, "date": r["date"], "row_in_day": row_in_day}
        dates = [r["date"] for r in daily[sid]]
        audit.check("daily_dates_unique_sorted", dates == sorted(set(dates)), {"strategy": sid})
        audit.check("trades_have_daily_record", set(by_date[sid]) <= set(dates), {"strategy": sid})
    all_dates = sorted({r["date"] for ds in daily.values() for r in ds})
    group_by_date = defaultdict(list)
    for group in groups:
        group_by_date[group["expiry_date"]].append(group)
    cash = {sid: SEED for sid, _, _ in VARIANTS}
    lookup = {sid: {r["date"]: r for r in ds} for sid, ds in daily.items()}
    for i, date in enumerate(all_dates, 1):
        ctx = {"date": date}
        audit.check("one_observed_expiry_group", len(group_by_date[date]) == 1, ctx,
                    groups=group_by_date[date])
        audit.check("raw_expiry_file_exists", date in files, ctx)
        if len(group_by_date[date]) != 1 or date not in files:
            continue
        group = group_by_date[date][0]
        path = files[date]
        current = load_raw(path, group, audit)
        prior, prior_date = {}, None
        # Latest earlier file containing this expiry group, then exact same code.
        for earlier in reversed([d for d in files if d < date]):
            prior = load_raw(files[earlier], group, audit)
            if prior:
                prior_date = earlier
                break
        fills, status = reconstruct(current, prior, group, ma_diagnostics=audit.ma_arithmetic_metrics)
        budget_boundary_diagnostic(audit, current, prior, group, path)
        audit.coverage.append({"date": date, "group": group, "raw_contracts": len(current),
                               "prior_date": prior_date, "prior_contracts": len(prior),
                               "replayed_positions": len(fills), **status})
        for sid, _, multiple in VARIANTS:
            audit.check("variant_has_day", date in lookup[sid], {"strategy": sid, "date": date})
            if date not in lookup[sid]:
                continue
            rows = by_date[sid][date]
            direct_saved_checks(audit, rows, current, path, sid, date)
            expected = []
            for j, fill in enumerate(fills):
                contract = current[fill["code"]]
                exit_ = liquidation(fill, contract, multiple)
                expected.extend(expected_rows(fill, exit_, contract, sid, date))
                saved = rows[j * 2:j * 2 + 2]
                audit_position(audit, fill, exit_, current, prior, path,
                               files[prior_date] if prior_date else None, saved,
                               {"strategy": sid, "date": date, "position": j + 1,
                                "code": fill["code"], "minute": fill["minute"]})
            audit.compare("replayed_trade_row_count", len(rows), len(expected), {"strategy": sid, "date": date})
            for n, (actual, exp) in enumerate(zip(rows, expected)):
                context = {"strategy": sid, "date": date, "row_in_day": n + 1,
                           "code": actual["code"], "minute": actual["minute"]}
                for field_, value in exp.items():
                    audit.compare("replay_" + field_, actual.get(field_), value, context)
            cash[sid] = daily_checks(audit, lookup[sid][date], rows, expected, fills, status, sid, date, cash[sid])
        if i == 1 or i % 20 == 0 or i == len(all_dates):
            print(f"raw audit {i}/{len(all_dates)} {date}: fills={len(fills)} failures={len(audit.failures)} "
                  f"limitations={len(audit.limitations)} elapsed={time.monotonic() - start:.1f}s", flush=True)
    # Detect concurrent regeneration of saved inputs and raw-file changes.
    for path, digest in audit.snapshots.items():
        audit.check("saved_source_unchanged_during_audit", hashlib.sha256(path.read_bytes()).hexdigest() == digest,
                    {"source": str(path)})
    for path, data in list(audit.manifest.items()):
        if "mtime_ns" in data:
            stat = Path(path).stat()
            audit.check("raw_source_stat_unchanged_during_audit",
                        stat.st_size == data["bytes"] and stat.st_mtime_ns == data["mtime_ns"], {"source": path})
    failures = Counter(r["check"] for r in audit.failures)
    limitations = Counter(r["check"] for r in audit.limitations)
    per_variant = {}
    for sid, _, _ in VARIANTS:
        own_limits = [r for r in audit.limitations if r.get("strategy") == sid]
        per_variant[sid] = {
            "daily_rows": len(daily[sid]), "saved_trade_rows": len(trades[sid]),
            "saved_buy_positions": sum(r["side"] == "BUY" for r in trades[sid]),
            "saved_buy_positions_by_year": dict(Counter(r["date"][:4] for r in trades[sid] if r["side"] == "BUY")),
            "independent_position_checks": dict(audit.position_metrics[sid]),
            "cash_from_saved_daily_flows": cash[sid], "pnl": cash[sid] - SEED,
            "failure_count": sum(r.get("strategy") == sid for r in audit.failures),
            "model_limitations": {name: sum(r["check"] == name for r in own_limits)
                                  for name in LIMITATION_TYPES},
            "limitation_affected_days": {name: len({r.get("date") for r in own_limits if r["check"] == name})
                                         for name in LIMITATION_TYPES},
        }
    report = {
        "summary": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "implementation_reproduction_passed": not audit.failures,
            "live_execution_validated": False,
            "mathematical_robustness_fully_validated": False,
            "runtime_python": sys.version,
            "failure_count": len(audit.failures), "failures_by_check": dict(failures),
            "model_limitation_count": len(audit.limitations),
            "model_limitations": {name: limitations[name] for name in LIMITATION_TYPES},
            "limitation_count_unit": "per variant and position/buy event; shared entries counted in each variant",
            "unique_limitation_events_across_variants": len({(r["check"], r.get("date"), r.get("code"),
                                                               str(r.get("minute")), r.get("position", r.get("row_in_day")))
                                                              for r in audit.limitations}),
            "saved_date_count": len(all_dates), "date_range": [all_dates[0], all_dates[-1]],
            "raw_day_groups_reconstructed": len(audit.coverage), "raw_parse_counts": dict(audit.raw_stats),
            "unique_raw_source_files": sum("mtime_ns" in entry for entry in audit.manifest.values()),
            "checks": dict(audit.checks), "variants": per_variant,
            "ma_arithmetic_comparison": dict(audit.ma_arithmetic_metrics),
            "saved_numeric_comparison": "Exact equality after numeric parsing; no match tolerance. No epsilon is added to quantity floors or close-cross comparisons.",
            "atm_selection_assessment": {
                "method": "Independently rank every eligible opposite contract by (rounded P0 distance, lower P0, code); compare every stored BUY signal_code. No ATM selector called.",
                "comparisons": dict(audit.checks["saved_closest_pair_not_atm"]),
                "conclusion": "Stored pair identities agree with closest-P0 pairing" if not audit.checks["saved_closest_pair_not_atm"]["failed"]
                              else "Stored pair identities disagree; inspect failures",
                "limit": "Agreement does not prove absence of every unused ATM code path; an ATM contract may coincide with the closest-P0 contract. No independent ATM strike calculation performed.",
            },
            "elapsed_seconds": round(time.monotonic() - start, 2),
        },
        "scope": {
            "independence": "stdlib only; raw CSV parsed and merged independently. Production engine and data loader are read for specification but never imported or called.",
            "raw_bar_rules": "DRV only; 08:45-15:19 grid; valid raw row means actual even if zero volume; duplicates first-open/max-high/min-low/last-close/summed-volume; >=2 distinct raw bars per contract.",
            "p0_and_pairing": "09:00-09:10 actual bars, open/close/high/low field priority, inclusive 0.40-1.20; same product and week; opposite closest P0, lower P0 then code ties.",
            "signal": "First actual close <= half P0 accepted from 09:11; distinguish earlier threshold closes; own accepted half close cannot precede/equal signal; decision uses own close (including loader forward-fill).",
            "ma": "Exact same code from latest earlier file containing expiry group; prior/current daytime closes forward-filled only after first daytime bar; prior scaled to current first daytime OPEN; full 120 values required; previous close <= previous MA and current actual close > MA. Independent Python sum over each full window reproduces production arithmetic; math.fsum separately compares values and cross predicates, without tolerances. fsum is not claimed to be exact rational arithmetic.",
            "entry_and_exit": "Minute then P0/code priority; full independent entry/budget replay through 11:00 inclusive; open+0.01; quantity min(principal-only remaining budget floor, 10% full bar volume); fees then deducted. Stop and target checks start next minute; target wins same-bar ties; final actual close settlement.",
            "cash": "Independent 20m fixed-seed cash chain and saved/reconstructed daily PnL; chronological saved cash ledger uses sells before buys within same minute. Cash availability is a model limitation, not a gate in implementation replay.",
            "limits_not_validated": [
                "Live exchange timestamps, quote spread, order book depth, latency, tick-by-tick target/stop ordering and actual fills unavailable.",
                "Full entry bar volume is unknown at its open; 10% participation verifies retrospective cap, not executable open liquidity.",
                "Exit prices and quantities are assumed immediately executable; no partial exit or exit volume cap in saved model.",
                "Expiry dates inferred from existing data_profile last-observed dates, not checked against an external exchange calendar. Raw file discovery starts at 20230801 just as catalog.",
                "All stored daily dates and all their trades are audited; completeness of missing dates outside saved catalogs and historical alternate/legacy exports is not asserted.",
                "No fee schedule/tick-size legality, taxes, margin, external market data or ATM-strike market reconstruction audited.",
                "Raw files use size/mtime integrity checks; saved input CSV/profile use SHA256. No cryptographic hash of all raw file contents.",
                "No full cash-constrained alternative strategy is backtested. Alternative same-bar stop-first delta is local only and cannot be summed into a validated portfolio return.",
                "Raw parse counters count read operations, including prior-group searches; they are not distinct original row counts.",
                "Principal-floor decisions reproduce binary-float operation order. Decimal budget arithmetic is traced only for 20260914, not backtested across the full period. See numerical_details for the exact boundary and separate fee-inclusive interpretation.",
                "The loader's >=2 distinct actual bars eligibility uses the whole day, potentially including afternoon information. Its causal-filter sensitivity is not measured here; reproduction of that filter is not proof of information availability at entry.",
            ],
        },
        "failures": audit.failures,
        "limitations": audit.limitations,
        "representative_actual_rows": audit.examples,
        "evidence_index": audit.evidence,
        "raw_bar_index": audit.raw_bars,
        "reference_guide": "Finding detail.evidence_ref and representative evidence_ref resolve in evidence_index. Its raw_bar_ref values resolve in raw_bar_index; saved_row_refs use the original catalog filename and physical CSV line. Those source CSV hashes are in source_manifest. numerical_detail_ref resolves to numerical_details.id.",
        "numerical_details": audit.numerical_details,
        "daily_coverage": audit.coverage,
        "source_manifest": audit.manifest,
    }
    out = OUTPUT / (PREFIX + ".json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    finding_path = OUTPUT / (PREFIX + "_findings.csv")
    keys = ("category", "check", "strategy", "date", "position", "row_in_day", "code", "minute", "detail")
    with finding_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys, extrasaction="ignore")
        writer.writeheader()
        for row in audit.failures + audit.limitations:
            writer.writerow({**row, "detail": json.dumps(row["detail"], ensure_ascii=False, separators=(",", ":"))})
    print(json.dumps({key: value for key, value in report["summary"].items() if key != "checks"},
                     ensure_ascii=False, indent=2))
    print(f"Saved {out}\nSaved {finding_path}", flush=True)
    return report


if __name__ == "__main__":
    result = run()
    raise SystemExit(0 if result["summary"]["implementation_reproduction_passed"] else 1)
