"""S10: 2026-11-22 specification, isolated from the existing S8 results.

S10-v0.2/0.3/0.4/0.5 mean 2/3/4/5x targets. Entry below its own P0 has no
price stop. Other fills stop at floor(P0 * 0.0991 / 0.01) * 0.01.
OHLC/volume fills are retrospective models, not tick-level execution evidence.
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from decimal import Decimal, ROUND_FLOOR

import minimal_baseline_backtest as base
import strategy6_v01_pair_half_backtest as pair
from count_opportunities import DAY_MARKET_ID, PROFILE_PATH, derive_expiry_groups, extract_series, product_kind, target_file_map
from strategy8_pair_multi_catalog import DAILY_FIELDS

D = lambda value: Decimal(str(value))
TICK = Decimal("0.01")
STOP_FRACTION = Decimal("0.0991")
INITIAL_CASH = 20_000_000
DAILY_BUDGET = 5_000_000
EXTRA_FIELDS = ["execution_id", "entry_minute", "entry_price", "entry_cash_cost", "stop_policy", "stop_price"]
TRADES_FIELDS = ["strategy", "date", "campaign", "minute", "code", "call_put", "side", "reason", "stage",
                 "quantity", "price", "principal", "fee", "cash_flow", "bar_volume", *pair.SIGNAL_FIELDS, *EXTRA_FIELDS]


def stop_price(p0, fill):
    if D(fill) < D(p0):
        return None
    return float((D(p0) * STOP_FRACTION / TICK).to_integral_value(rounding=ROUND_FLOOR) * TICK)


def load_day(path, group):
    """Only daytime bars; never require an afternoon second bar for eligibility."""
    raw_by_code = defaultdict(dict)
    metadata = {}
    with path.open(encoding="cp949", newline="") as stream:
        for row in csv.DictReader(stream):
            if (row["시장ID"] != DAY_MARKET_ID or product_kind(row["종목명"]) != group["product_kind"] or
                    extract_series(row["종목명"]) != group["series"]):
                continue
            try:
                minute = int(row["기준시각"].strip())
                raw = base.RawBar(minute, float(row["시가"]), float(row["고가"]), float(row["저가"]),
                                  float(row["종가"]), int(float(row["거래량"])))
            except (TypeError, ValueError):
                continue
            if not 900 <= minute <= 1519 or minute not in pair.IDX:
                continue
            code = row["종목코드"]
            previous = raw_by_code[code].get(minute)
            if previous:
                raw = base.RawBar(minute, previous.open, max(previous.high, raw.high), min(previous.low, raw.low),
                                  raw.close, previous.volume + raw.volume)
            raw_by_code[code][minute] = raw
            metadata.setdefault(code, {"name": row["종목명"], "call_put": row["콜풋구분"]})
    return {code: base.build_contract(code, metadata[code], bars) for code, bars in raw_by_code.items()}


def price_cross(contract, ma, start):
    for idx in range(max(1, start), pair.CUTOFF_IDX + 1):
        bar, previous = contract.bars[idx], contract.bars[idx - 1]
        if (bar.traded and bar.close is not None and previous.close is not None and
                ma[idx] is not None and ma[idx - 1] is not None and
                previous.close <= ma[idx - 1] + 1e-9 and bar.close > ma[idx] + 1e-9):
            return idx
    return None


def build_positions(group, current, prior):
    candidates = []
    for code, contract in current.items():
        observed = pair.p0_of(contract)
        if observed is not None:
            candidates.append((code, contract, *observed))
    candidates.sort(key=lambda item: (item[2], item[0]))
    halves = {code: pair.half_index(contract, p0, idx, field="close") for code, contract, p0, idx in candidates}
    plans = []
    for candidate in candidates:
        code, contract, p0, p0_idx = candidate
        opposite = pair.match_opposite_p0(candidate, candidates)
        if opposite is None:
            continue
        signal_code, signal_contract, signal_p0, _ = opposite
        signal_idx, own_half_idx = halves[signal_code], halves[code]
        if signal_idx is None or signal_idx >= pair.CUTOFF_IDX or (own_half_idx is not None and own_half_idx <= signal_idx):
            continue
        decision = contract.bars[signal_idx].close
        if decision is None:
            continue
        cross_idx = None
        branch = "below_p0" if decision < p0 else "ma120_cross"
        ma = pair.ma120_for_day(contract, prior.get(code))
        if branch == "ma120_cross":
            cross_idx = price_cross(contract, ma, signal_idx)
            if cross_idx is None:
                continue
        ready_idx = (signal_idx if cross_idx is None else cross_idx) + 1
        if ready_idx > pair.CUTOFF_IDX:
            continue
        details = {
            "signal_code": signal_code, "signal_call_put": signal_contract.call_put,
            "signal_p0": signal_p0, "signal_minute": signal_contract.bars[signal_idx].minute,
            "signal_close": signal_contract.bars[signal_idx].close, "own_p0": p0,
            "own_p0_minute": contract.bars[p0_idx].minute, "decision_close": decision,
            "pair_rule": "exact_p0" if abs(p0 - signal_p0) < 1e-9 else "nearest_p0",
            "pair_series": group["series"], "pair_product_kind": group["product_kind"],
            "ma120_cross_minute": contract.bars[cross_idx].minute if cross_idx is not None else "",
            "ma120_cross_close": contract.bars[cross_idx].close if cross_idx is not None else "",
            "ma120_cross_value": ma[cross_idx] if cross_idx is not None else "",
            "order_ready_minute": base.SESSION_MINUTES[ready_idx], "ma120_gap_anchor": "first_day_open",
            "ma120_cross_ma5": "", "ma120_cross_type": "price_ma120" if cross_idx is not None else "",
        }
        plans.append((ready_idx, code, contract, p0, own_half_idx, branch, details))
    remaining = D(DAILY_BUDGET)
    positions = []
    for idx in range(pair.IDX[911], pair.CUTOFF_IDX + 1):
        for ready, code, contract, p0, own_half, branch, details in plans:
            if idx < ready or (own_half is not None and idx > own_half):
                continue
            bar = contract.bars[idx]
            if not bar.traded or bar.open is None or bar.high is None:
                continue
            fill = D(bar.open) + TICK
            if fill > D(bar.high) or fill <= D(p0) * Decimal("0.5"):
                continue
            unit = fill * base.MULTIPLIER + base.COMMISSION_PER_CONTRACT
            qty = min(int(remaining // unit), bar.volume // 10)
            if qty < 1:
                continue
            cost = qty * unit
            remaining -= cost
            stop = stop_price(p0, fill)
            positions.append({"code": code, "call_put": contract.call_put, "contract": contract,
                              "p0": p0, "fill_idx": idx, "fill_minute": bar.minute, "fill_price": float(fill),
                              "qty": qty, "buy_cost": int(cost), "branch": branch,
                              "stop_policy": "NO_PRICE_STOP" if stop is None else "P0_0991_FLOOR",
                              "stop_price": stop, **details})
    return positions


def exit_position(position, multiple):
    contract, start = position["contract"], position["fill_idx"] + 1
    target = D(position["fill_price"]) * multiple
    stop = position["stop_price"]
    exit_idx, price, reason = None, None, None
    for idx in range(start, len(contract.bars)):
        bar = contract.bars[idx]
        if not bar.traded:
            continue
        # Literal target touch; a stop touch takes precedence in the same candle.
        if stop is not None and bar.low is not None and D(bar.low) <= D(stop):
            exit_idx, price, reason = idx, D(stop), "STOP_P0_0991"
            break
        if bar.high is not None and D(bar.high) >= target:
            exit_idx, price, reason = idx, target, f"TARGET_{multiple}X_ALL"
            break
    if exit_idx is None:
        exit_idx = pair.last_traded_idx(contract)
        price = D(contract.bars[exit_idx].close)
        reason = "LAST_TRADE_CLOSE"
    principal = int(price * position["qty"] * base.MULTIPLIER)
    fee = position["qty"] * base.COMMISSION_PER_CONTRACT
    return {"minute": contract.bars[exit_idx].minute, "price": float(price), "reason": reason,
            "principal": principal, "fee": fee, "cash_flow": principal - fee,
            "pnl": principal - fee - position["buy_cost"]}


def run():
    files = target_file_map()
    dates = sorted(files)
    with (base.OUTPUT_DIR / "strategy8_v02_x2_daily.csv").open(encoding="utf-8-sig") as stream:
        cutoff = max(row["date"] for row in csv.DictReader(stream))
    groups = [g for g in derive_expiry_groups(json.loads(PROFILE_PATH.read_text(encoding="utf-8")))
              if g["expiry_date"] <= cutoff and g["expiry_date"] in files]
    daily = {multiple: [] for multiple in (2, 3, 4, 5)}
    trades = {multiple: [] for multiple in (2, 3, 4, 5)}
    for ordinal, group in enumerate(groups, 1):
        date = group["expiry_date"]
        current = load_day(files[date], group)
        prior = {}
        for previous_date in reversed([value for value in dates if value < date]):
            loaded = load_day(files[previous_date], group)
            if loaded:
                prior = loaded
                break
        positions = build_positions(group, current, prior)
        for multiple in daily:
            strategy = f"S10-v0.{multiple}"
            day = {"strategy": strategy, "date": date, "pnl": 0, "trade_day": bool(positions),
                   "signal_found": bool(positions), "entry_filled": bool(positions), "code": "", "call_put": "",
                   "initial_positions": len(positions), "campaign_count": len(positions), "entry_quantity": 0,
                   "buy_principal": 0, "gross_sales": 0, "fees": 0, "expired_quantity": 0,
                   "status": "spec_filled" if positions else "spec_no_fill"}
            for index, position in enumerate(positions, 1):
                sell = exit_position(position, multiple)
                qty, fill = position["qty"], D(position["fill_price"])
                buy_fee = qty * base.COMMISSION_PER_CONTRACT
                principal = position["buy_cost"] - buy_fee
                context = {"strategy": strategy, "date": date, "campaign": 1, "code": position["code"],
                           "call_put": position["call_put"], **{field: position.get(field, "") for field in pair.SIGNAL_FIELDS},
                           "execution_id": f"{strategy}:{date}:{position['code']}:{index}",
                           "entry_minute": position["fill_minute"], "entry_price": float(fill),
                           "entry_cash_cost": position["buy_cost"], "stop_policy": position["stop_policy"],
                           "stop_price": position["stop_price"] if position["stop_price"] is not None else ""}
                trades[multiple].extend([
                    {**context, "minute": position["fill_minute"], "side": "BUY", "stage": 1,
                     "reason": f"PAIR_ENTRY_{position['branch'].upper()}", "quantity": qty, "price": float(fill),
                     "principal": principal, "fee": buy_fee, "cash_flow": -position["buy_cost"], "bar_volume": position["contract"].bars[position["fill_idx"]].volume},
                    {**context, "minute": sell["minute"], "side": "SELL", "stage": 2, "reason": sell["reason"],
                     "quantity": qty, "price": sell["price"], "principal": sell["principal"], "fee": sell["fee"],
                     "cash_flow": sell["cash_flow"], "bar_volume": ""},
                ])
                day["pnl"] += sell["pnl"]
                day["entry_quantity"] += qty
                day["buy_principal"] += principal
                day["gross_sales"] += sell["principal"]
                day["fees"] += buy_fee + sell["fee"]
                if sell["reason"] == "LAST_TRADE_CLOSE": day["expired_quantity"] += qty
            daily[multiple].append(day)
        if ordinal % 25 == 0 or ordinal == len(groups): print(f"S10 spec {ordinal}/{len(groups)}", flush=True)
    report = {}
    for multiple, rows in daily.items():
        cash = INITIAL_CASH
        for row in rows:
            row["start_cash"] = cash
            cash += row["pnl"]
            row["end_cash"] = cash
        prefix = f"strategy10_v0{multiple}_x{multiple}"
        for suffix, values, fields in (("daily", rows, DAILY_FIELDS), ("trades", trades[multiple], TRADES_FIELDS)):
            with (base.OUTPUT_DIR / f"{prefix}_{suffix}.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader(); writer.writerows(values)
        years = {}
        for year in sorted({row["date"][:4] for row in rows}):
            selected = [row for row in rows if row["date"].startswith(year)]
            pnl = sum(row["pnl"] for row in selected)
            traded = [row for row in selected if row["trade_day"]]
            years[year] = {"pnl": pnl, "return_pct": pnl / INITIAL_CASH * 100,
                           "trade_days": len(traded), "wins": sum(row["pnl"] > 0 for row in traded)}
        report[f"S10-v0.{multiple}"] = {"total_pnl": cash - INITIAL_CASH, "return_pct": (cash - INITIAL_CASH) / INITIAL_CASH * 100,
                                        "buy_fills": len(trades[multiple]) // 2, "years": years}
    (base.OUTPUT_DIR / "strategy10_summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    run()
