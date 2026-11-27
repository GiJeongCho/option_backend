"""Controlled research comparisons; never writes operational S8/S9 results.

Replays the same expiry groups and changes one assumption at a time. Sensitivity
cases are bounds/approximations, not reconstructed tick-level live executions.
"""
from __future__ import annotations

import csv
import hashlib
import inspect
import json
from collections import Counter, defaultdict
from contextlib import ExitStack
from unittest.mock import patch

import minimal_baseline_backtest as base
import strategy6_v01_pair_half_backtest as pair
import strategy9_s8_samebar_legacy_catalog as legacy
from count_opportunities import PROFILE_PATH, derive_expiry_groups, target_file_map


def modified_function(function, replacements):
    source = inspect.getsource(function)
    for old, new in replacements:
        if old not in source:
            raise ValueError(f"Research patch no longer matches: {old}")
        source = source.replace(old, new)
    namespace = dict(function.__globals__)
    exec(compile(source, f"<research:{function.__name__}>", "exec"), namespace)
    return namespace[function.__name__]


def run():
    files = target_file_map()
    dates = sorted(files)
    with (base.OUTPUT_DIR / "strategy8_v02_x2_daily.csv").open(encoding="utf-8-sig") as stream:
        cutoff = max(row["date"] for row in csv.DictReader(stream))
    groups = [group for group in derive_expiry_groups(json.loads(PROFILE_PATH.read_text(encoding="utf-8")))
              if group["expiry_date"] <= cutoff and group["expiry_date"] in files]
    original_buy = pair.buy_side
    original_ma = pair.ma120_for_day
    original_exit = pair.exit_detail
    inclusive_loader = modified_function(base.load_expiry_day, [("if len(raw) >= 2", "if len(raw) >= 1")])
    samebar_buy = modified_function(original_buy, [
        ("first_order_idx = entry_start + 1", "first_order_idx = entry_start"),
        ("trigger_idx = decision_idx + 1", "trigger_idx = decision_idx"),
        ("trigger_idx = cross_idx + 1", "trigger_idx = cross_idx"),
    ])
    feasible_buy = modified_function(original_buy, [
        ("fill_price = bar.open + SLIP", "fill_price = bar.open + SLIP\n            if bar.high is None or fill_price > bar.high + 1e-9:\n                continue"),
    ])
    volume_buy = modified_function(original_buy, [
        ("by_vol = int(bar.volume * PART)", "by_vol = int(min(bar.volume, contract.bars[t - 1].volume) * PART)"),
    ])
    fee_buy = modified_function(original_buy, [
        ("remaining // (fill_price * MULT)", "remaining // (fill_price * MULT + COMM)"),
    ])
    stop_first_exit = modified_function(original_exit, [("target_idx <= stop_idx", "target_idx < stop_idx")])
    entry_bar_exit = modified_function(original_exit, [("fill_idx + 1", "fill_idx")])
    gap_stop_exit = modified_function(original_exit, [
        ("exit_price = HALF * p0", "exit_price = min(HALF * p0, contract.bars[stop_idx].open)"),
    ])
    scenarios = [
        ("legacy_samebar_close_anchor", "legacy", None, True),
        ("legacy_nextbar_close_anchor", "legacy", original_buy, True),
        ("legacy_nextbar_open_anchor", "legacy", original_buy, False),
        ("paired_nextbar_close_anchor", "paired", original_buy, True),
        ("current_paired_nextbar_open_anchor", "paired", original_buy, False),
        ("paired_samebar_open_anchor", "paired", samebar_buy, False),
        ("paired_ma5_cross", "paired_ma5", original_buy, False),
        ("sensitivity_fill_inside_ohlc", "paired", feasible_buy, False),
        ("sensitivity_prior_volume_cap", "paired", volume_buy, False),
        ("sensitivity_budget_includes_fees", "paired", fee_buy, False),
        ("sensitivity_include_singlebar_current_universe", "paired_singlebar", original_buy, False),
        ("sensitivity_ma_boundary_tolerance", "paired_tolerance", original_buy, False),
    ]
    totals = defaultdict(lambda: defaultdict(lambda: {"pnl": 0, "positions": 0, "trade_days": 0, "wins": 0}))
    daily = []
    source_matches = {"current_entry_mismatches": [], "saved_pnl_mismatches": []}
    expected_entries = defaultdict(Counter)
    expected_pnl = {}
    hashes = {}
    for family, prefix in (("S8", "strategy8"), ("S9", "strategy9")):
        for multiple in (2, 3, 4):
            suffix = f"v0{multiple}_x{multiple}" if family == "S8" else f"v0{multiple}_samebar_x{multiple}"
            path = base.OUTPUT_DIR / f"{prefix}_{suffix}_daily.csv"
            hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
            with path.open(encoding="utf-8-sig") as stream:
                for row in csv.DictReader(stream):
                    expected_pnl[family, multiple, row["date"]] = int(row["pnl"])
    with (base.OUTPUT_DIR / "strategy8_v02_x2_trades.csv").open(encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            if row["side"] == "BUY":
                expected_entries[row["date"]][(row["code"], int(row["minute"]), int(row["quantity"]), round(float(row["price"]), 4))] += 1

    def record(name, date, positions, exit_function=original_exit):
        for multiple in (2, 3, 4):
            pnl = round(sum(exit_function(position, f"x{multiple}")["pnl"] for position in positions))
            cell = totals[name][date[:4], multiple]
            cell["pnl"] += pnl
            cell["positions"] += len(positions)
            cell["trade_days"] += bool(positions)
            cell["wins"] += bool(positions) and pnl > 0
            daily.append({"scenario": name, "date": date, "target": multiple, "pnl": pnl, "positions": len(positions)})
            family = "S8" if name == "current_paired_nextbar_open_anchor" else "S9" if name == "legacy_samebar_close_anchor" else None
            if family and pnl != expected_pnl.get((family, multiple, date)):
                source_matches["saved_pnl_mismatches"].append({"scenario": name, "date": date, "multiple": multiple, "replayed": pnl, "saved": expected_pnl.get((family, multiple, date))})

    for ordinal, group in enumerate(groups, 1):
        date = group["expiry_date"]
        all_current = inclusive_loader(files[date], group)
        current = {code: contract for code, contract in all_current.items() if sum(bar.traded for bar in contract.bars) >= 2}
        prior_path, prior = None, {}
        for previous in reversed([value for value in dates if value < date]):
            loaded = base.load_expiry_day(files[previous], group)
            if loaded:
                prior_path, prior = files[previous], loaded
                break
        ma_cache = {}

        def ma(current_contract, prior_contract, *, legacy_close_anchor=False):
            key = id(current_contract), id(prior_contract), legacy_close_anchor
            if key not in ma_cache:
                ma_cache[key] = original_ma(current_contract, prior_contract, legacy_close_anchor=legacy_close_anchor)
            return ma_cache[key]

        def ma5_cross(contract, slow, start):
            fast = pair.gap_ma_for_day(contract, prior.get(contract.code), 5)
            return pair.ma5_cross_up(contract, fast, slow, start)

        def tolerant_cross(contract, slow, start):
            for idx in range(max(start, 1), pair.CUTOFF_IDX + 1):
                bar, previous = contract.bars[idx], contract.bars[idx - 1]
                if (bar.traded and bar.close is not None and previous.close is not None and
                        slow[idx] is not None and slow[idx - 1] is not None and
                        previous.close <= slow[idx - 1] + 1e-9 and bar.close > slow[idx] + 1e-9):
                    return idx
            return None

        with patch.object(base, "load_expiry_day", side_effect=lambda path, _group: current if path == files[date] else prior):
            current_positions = None
            for name, mode, buy, close_anchor in scenarios:
                with ExitStack() as stack:
                    stack.enter_context(patch.object(pair, "ma120_for_day", side_effect=lambda c, p, **_: ma(c, p, legacy_close_anchor=close_anchor)))
                    if mode.startswith("paired"):
                        stack.enter_context(patch.object(pair, "buy_side", buy))
                        if mode == "paired_ma5":
                            stack.enter_context(patch.object(pair, "cross_up_idx", ma5_cross))
                        if mode == "paired_tolerance":
                            stack.enter_context(patch.object(pair, "cross_up_idx", tolerant_cross))
                        if mode == "paired_singlebar":
                            stack.enter_context(patch.object(base, "load_expiry_day", side_effect=lambda path, _group: all_current if path == files[date] else prior))
                        _, positions = pair.build_day(group, files[date], prior_path)
                    else:
                        if buy is not None:
                            stack.enter_context(patch.object(legacy, "legacy_buy_side", buy))
                        _, positions = legacy.legacy_build_day(group, files[date], prior_path)
                record(name, date, positions)
                if name == "current_paired_nextbar_open_anchor":
                    current_positions = positions
                    actual = Counter((position["code"], position["fill_minute"], position["qty"], round(position["fill_price"], 4)) for position in positions)
                    if actual != expected_entries[date]:
                        source_matches["current_entry_mismatches"].append({"date": date, "extra": list((actual - expected_entries[date]).elements()), "missing": list((expected_entries[date] - actual).elements())})
            for name, exit_function in (("sensitivity_stop_first", stop_first_exit), ("sensitivity_include_entry_bar", entry_bar_exit), ("sensitivity_gap_stop_at_open", gap_stop_exit)):
                record(name, date, current_positions, exit_function)
        if ordinal % 25 == 0 or ordinal == len(groups):
            print(f"research comparison {ordinal}/{len(groups)}", flush=True)

    summary = {}
    for name, values in totals.items():
        years = {}
        for (year, multiple), cell in values.items():
            years.setdefault(year, {})[f"x{multiple}"] = {**cell, "return_pct": cell["pnl"] / pair.INITIAL_CASH * 100}
        overall = {f"x{multiple}": {"pnl": sum(cell["pnl"] for (year, m), cell in values.items() if m == multiple),
                                    "return_pct": sum(cell["pnl"] for (year, m), cell in values.items() if m == multiple) / pair.INITIAL_CASH * 100}
                   for multiple in (2, 3, 4)}
        summary[name] = {"overall": overall, "years": years}
    chain = ["legacy_samebar_close_anchor", "legacy_nextbar_close_anchor", "legacy_nextbar_open_anchor", "current_paired_nextbar_open_anchor"]
    attribution = []
    for before, after in zip(chain, chain[1:]):
        attribution.append({"from": before, "to": after,
                            "overall_delta_pnl": {key: summary[after]["overall"][key]["pnl"] - summary[before]["overall"][key]["pnl"] for key in ("x2", "x3", "x4")},
                            "2026_delta_pnl": {key: summary[after]["years"]["2026"][key]["pnl"] - summary[before]["years"]["2026"][key]["pnl"] for key in ("x2", "x3", "x4")}})
    report = {"expiry_days": len(groups), "period": [groups[0]["expiry_date"], groups[-1]["expiry_date"]],
              "seed": pair.INITIAL_CASH, "source_hashes": hashes, "checks": source_matches,
              "scenarios": summary, "sequential_attribution": attribution,
              "interpretation": "Attribution depends on the stated sequence. Legacy ATM is maximum eligible P0, not independently proven true ATM. Sensitivities are not tick-level live results."}
    (base.OUTPUT_DIR / "audit_s8_research_differences.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with (base.OUTPUT_DIR / "audit_s8_research_differences_daily.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["scenario", "date", "target", "pnl", "positions"])
        writer.writeheader()
        writer.writerows(daily)
    print(json.dumps({"checks": source_matches, "overall": {name: item["overall"] for name, item in summary.items()}, "attribution": attribution}), flush=True)
    if any(source_matches.values()):
        raise SystemExit("Stored operational results were not reproduced; see audit JSON.")


if __name__ == "__main__":
    run()
