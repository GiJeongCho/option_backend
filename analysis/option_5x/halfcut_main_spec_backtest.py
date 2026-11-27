"""하프컷 리버스_main 전략규칙 및 재현 명세 v1.0(2026-11-23) 백테스트.

명세 문서의 규칙을 원본 1분봉에서 처음부터 다시 계산한다. S8·S10 운영 엔진 함수는 쓰지 않고,
원본 파일 목록·만기 그룹·종목명 파싱만 기존 모듈에서 가져온다.

명세와 다른 점(데이터 제약):
- 명세의 만기 매핑 파일(actual_expiry, complete_and_reconciled)이 없어 기존 data_profile 기반
  만기 그룹(derive_expiry_groups)을 사용한다.

실행: 저장소 루트에서 `python backend/analysis/option_5x/halfcut_main_spec_backtest.py`
출력: output/halfcut_main_x{2,3,4,5}_lots.csv, halfcut_main_daily.csv, halfcut_main_summary.json
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from count_opportunities import (DAY_MARKET_ID, PROFILE_PATH, derive_expiry_groups,  # noqa: E402
                                 extract_series, product_kind)
from inventory import option_file_index  # noqa: E402

OUT = Path(__file__).resolve().parent / "output"
WON_PER_CENT = 2_500          # 0.01 × 250,000원
FEE = 500                     # 편도 계약당
BUDGET = 5_000_000
SEED = 20_000_000
MULTIPLES = (2, 3, 4, 5)
P0_LOW, P0_HIGH = 40, 120     # 센트
END_DATE = "20261029"


def _minutes(start: int, end: int) -> list[int]:
    out, t = [], (start // 100) * 60 + start % 100
    while (t // 60) * 100 + t % 60 <= end:
        out.append((t // 60) * 100 + t % 60)
        t += 1
    return out


SESSION = _minutes(900, 1519)
POS = {m: i for i, m in enumerate(SESSION)}


def cents(value: float) -> int:
    return round(value * 100)


# --------------------------------------------------------------------------- #
# 3. 분봉 전처리
# --------------------------------------------------------------------------- #
def load_group(path: Path, kind: str, series: str) -> dict:
    """대상 상품군의 실제 거래 분봉. bars[code][minute] = dict(o,h,l,c 실수와 센트, v, row)."""
    raw: dict[tuple[str, int], list[tuple]] = defaultdict(list)
    side: dict[str, str] = {}
    invalid: dict[str, set[int]] = defaultdict(set)
    with path.open(encoding="cp949", newline="") as stream:
        for row_no, row in enumerate(csv.DictReader(stream), start=2):
            if row["시장ID"] != DAY_MARKET_ID:
                continue
            minute = int(row["기준시각"].strip())
            if minute not in POS:
                continue
            name = row["종목명"]
            if product_kind(name) != kind or extract_series(name) != series:
                continue
            volume = int(float(row["거래량"] or 0))
            if volume <= 0:
                continue
            code = row["종목코드"].removeprefix("KR4")
            side.setdefault(code, row["콜풋구분"])
            try:
                o, h, l, c = (float(row[k]) for k in ("시가", "고가", "저가", "종가"))
            except ValueError:
                invalid[code].add(minute)
                continue
            if min(o, h, l, c) <= 0 or h < max(o, h, l, c) or l > min(o, h, l, c):
                invalid[code].add(minute)
                continue
            raw[(code, minute)].append((o, h, l, c, volume, row_no))
    bars: dict[str, dict[int, dict]] = defaultdict(dict)
    conflict = False
    for (code, minute), rows in raw.items():
        unique = {r[:5]: r for r in rows}           # 완전 중복은 한 행만
        if len(unique) > 1:
            conflict = True
        o, h, l, c, v, row_no = next(iter(unique.values()))
        bars[code][minute] = {"o": o, "h": h, "l": l, "c": c, "v": v, "row": row_no,
                              "oc": cents(o), "hc": cents(h), "lc": cents(l), "cc": cents(c)}
    return {"bars": bars, "side": side, "invalid": invalid, "conflict": conflict, "file": path.name}


# --------------------------------------------------------------------------- #
# 5~7. P0 · 짝 · 반토막
# --------------------------------------------------------------------------- #
def p0_of(bars: dict[int, dict]) -> tuple[int, int, str] | None:
    for minute in sorted(m for m in bars if 900 <= m <= 910):
        bar = bars[minute]
        for field in ("oc", "cc", "hc", "lc"):                 # 시가→종가→고가→저가
            if P0_LOW <= bar[field] <= P0_HIGH:
                return bar[field], minute, field[0]
    return None


def half_minute(bars: dict[int, dict], p0c: int) -> int | None:
    for minute in sorted(m for m in bars if m >= 911):
        if bars[minute]["cc"] * 2 <= p0c:                     # 종가×200 ≤ P0정수
            return minute
    return None


# --------------------------------------------------------------------------- #
# 9. 갭보정 MA120
# --------------------------------------------------------------------------- #
def _reindexed(bars: dict[int, dict]) -> tuple[list[int], list[float]]:
    first = min(bars)
    minutes, closes, last = [], [], None
    for minute in SESSION[POS[first]:]:
        if minute in bars:
            last = bars[minute]["c"]
        minutes.append(minute)
        closes.append(last)
    return minutes, closes


def ma120_cross(cur: dict[int, dict], prior: dict[int, dict], signal: int) -> tuple[int, float, float] | None:
    """신호 분 이상 11:00 이하에서 첫 가격 종가의 MA120 상향 돌파 (실제 거래 분봉)."""
    p_minutes, p_closes = _reindexed(prior)
    c_minutes, c_closes = _reindexed(cur)
    ratio = cur[min(cur)]["o"] / p_closes[-1]
    series = pd.Series([p * ratio for p in p_closes] + c_closes, dtype="float64")
    ma = series.rolling(120).mean().tolist()
    values = series.tolist()
    offset = len(p_closes)
    for j, minute in enumerate(c_minutes):
        if minute < signal or minute > 1100 or minute not in cur:
            continue
        i = offset + j
        if i == 0:
            continue
        if values[i] > ma[i] and values[i - 1] <= ma[i - 1]:   # NaN 비교는 False
            return minute, values[i], ma[i]
    return None


# --------------------------------------------------------------------------- #
# 하루 계산
# --------------------------------------------------------------------------- #
def plan_day(day: dict, prior: dict | None) -> tuple[str, list[dict]]:
    bars, side = day["bars"], day["side"]
    if day["conflict"]:
        return "conflicting_duplicate", []
    p0s = {code: found for code, b in bars.items() if (found := p0_of(b))}
    halves = {code: half_minute(bars[code], p0s[code][0]) for code in p0s}
    plans = []
    for code, (p0c, p0_min, p0_field) in p0s.items():
        opposite = [o for o in p0s if side[o] != side[code]]
        if not opposite:
            continue
        opp = min(opposite, key=lambda o: (abs(p0s[o][0] - p0c), p0s[o][0], o))
        signal, own = halves[opp], halves[code]
        if signal is None or not 911 <= signal < 1100 or signal not in bars[code]:
            continue
        if own is not None and own <= signal:
            continue
        plan = {"code": code, "opp": opp, "p0": p0c, "p0_minute": p0_min, "p0_field": p0_field,
                "opp_p0": p0s[opp][0], "signal": signal, "own_half": own,
                "decision_close": bars[code][signal]["cc"]}
        if plan["decision_close"] < p0c:
            plan.update(entry_type="below_p0", activation=signal)
        else:
            plan.update(entry_type="ma120", activation=None)
        plans.append(plan)
    if any(day["invalid"].get(p["code"]) for p in plans):
        return "invalid_candidate_ohlc", []
    ma_plans = [p for p in plans if p["entry_type"] == "ma120"]
    prior_bars = prior["bars"] if prior else {}
    if any(not prior_bars.get(p["code"]) for p in ma_plans):
        return "missing_prior_for_ma", []
    for plan in ma_plans:
        cross = ma120_cross(bars[plan["code"]], prior_bars[plan["code"]], plan["signal"])
        if cross is not None:
            plan["activation"], plan["cross_close"], plan["cross_ma"] = cross
    return "ok", [p for p in plans if p["activation"] is not None]


def buy_lots(day: dict, plans: list[dict]) -> list[dict]:
    bars = day["bars"]
    budget, lots, seq = BUDGET, [], 0
    for minute in SESSION[POS[912]:POS[1100] + 1]:
        ready = [p for p in plans
                 if p["activation"] < minute
                 and (p["own_half"] is None or minute <= p["own_half"])
                 and minute in bars[p["code"]]]
        ready.sort(key=lambda p: (p["p0"], p["code"], p["opp"], p["signal"], p["activation"]))
        for p in ready:
            bar = bars[p["code"]][minute]
            buy = bar["oc"] + (1 if bar["oc"] < 1000 else 5)
            if bar["hc"] < buy or buy * 2 <= p["p0"]:
                continue
            principal = buy * WON_PER_CENT
            by_budget = budget // principal
            by_volume = bar["v"] // 10
            qty = min(by_budget, by_volume)
            if qty < 1:
                continue
            seq += 1
            before = budget
            budget -= qty * (principal + FEE)
            lots.append({**p, "buy_minute": minute, "buy": buy, "qty": qty, "principal": qty * principal,
                         "buy_row": bar["row"], "order_seq": seq, "budget_before": before,
                         "budget_after": budget, "qty_budget": by_budget, "qty_volume": by_volume,
                         "stop": (p["p0"] * 991 // 10000) if buy >= p["p0"] else None})
    return lots


def exit_lot(bars: dict[int, dict], lot: dict, multiple: int) -> tuple[int, int, str, int]:
    target = lot["buy"] * multiple
    if target >= 1000:
        target = -(-target // 5) * 5
    tick = 5 if target >= 1000 else 1
    stop = lot["stop"]
    for minute in sorted(m for m in bars if m > lot["buy_minute"]):
        bar = bars[minute]
        if stop is not None and bar["lc"] <= stop:                       # 같은 봉이면 손절 우선
            return minute, min(stop, bar["oc"], bar["hc"]), "stop", bar["row"]
        if bar["hc"] >= target + tick:
            return minute, max(target, bar["oc"]), "target", bar["row"]
    last = max(bars)
    return last, bars[last]["cc"], "last_close", bars[last]["row"]


# --------------------------------------------------------------------------- #
# 집계
# --------------------------------------------------------------------------- #
def drawdown(pnls: list[int]) -> int:
    cum = peak = worst = 0
    for pnl in pnls:
        cum += pnl
        peak = max(peak, cum)
        worst = min(worst, cum - peak)
    return worst


def stats(days: list[str], daily: dict[str, int], traded: set[str]) -> dict:
    pnls = [daily[d] for d in days if d in traded]
    total = sum(pnls)
    wins = sum(p > 0 for p in pnls)
    return {"period": f"{days[0]}~{days[-1]}" if days else "", "pnl": total,
            "return_pct": round(total / SEED * 100, 2), "trade_days": len(pnls), "win_days": wins,
            "win_rate_pct": round(wins / len(pnls) * 100, 1) if pnls else None,
            "max_drawdown_won": drawdown([daily[d] for d in days if d in traded])}


def seed_run(days: list[str], daily: dict[str, int], required: dict[str, int], traded: set[str]) -> dict:
    """참고용: 2,000만원 계좌에서 그날 필요한 현금이 잔고보다 크면 그날 전체를 건너뜀."""
    cash, skipped = SEED, 0
    for d in days:
        if d not in traded:
            continue
        if required[d] > cash:
            skipped += 1
            continue
        cash += daily[d]
    return {"end_cash": cash, "return_pct": round((cash - SEED) / SEED * 100, 2), "skipped_days": skipped}


LOT_FIELDS = ["date", "mode", "multiple", "code", "opp", "p0", "opp_p0", "p0_minute", "p0_field",
              "signal", "entry_type", "decision_close", "cross_close", "cross_ma", "activation",
              "buy_minute", "sell_minute", "buy", "sell", "qty", "reason", "pnl", "stop", "principal",
              "file", "buy_row", "sell_row", "order_seq", "budget_before", "budget_after",
              "qty_budget", "qty_volume"]


def main() -> None:
    files = option_file_index()
    all_dates = sorted(files)
    groups = [g for g in derive_expiry_groups(json.loads(PROFILE_PATH.read_text(encoding="utf-8")))
              if g["expiry_date"] in files and g["expiry_date"] <= END_DATE]
    excluded: dict[str, str] = {}
    lots_by_k: dict[int, list[dict]] = {k: [] for k in MULTIPLES}
    daily = {k: {} for k in MULTIPLES}
    required = {k: {} for k in MULTIPLES}
    traded: set[str] = set()
    used_days: list[str] = []
    for n, g in enumerate(groups, 1):
        date = g["expiry_date"]
        day = load_group(files[date], g["product_kind"], g["series"])
        idx = all_dates.index(date)
        prior = load_group(files[all_dates[idx - 1]], g["product_kind"], g["series"]) if idx else None
        status, plans = plan_day(day, prior)
        if status != "ok":
            excluded[date] = status
            continue
        used_days.append(date)
        lots = buy_lots(day, plans)
        if lots:
            traded.add(date)
        for k in MULTIPLES:
            total, flows = 0, []
            for lot in lots:
                minute, sell, reason, row = exit_lot(day["bars"][lot["code"]], lot, k)
                pnl = (sell - lot["buy"]) * lot["qty"] * WON_PER_CENT - lot["qty"] * 2 * FEE
                total += pnl
                flows += [(lot["buy_minute"], 0, -(lot["principal"] + lot["qty"] * FEE)),
                          (minute, 1, sell * lot["qty"] * WON_PER_CENT - lot["qty"] * FEE)]
                lots_by_k[k].append({**lot, "date": date, "mode": "range_adjusted", "multiple": k,
                                     "sell_minute": minute, "sell": sell, "reason": reason, "pnl": pnl,
                                     "sell_row": row, "file": day["file"]})
            running = lowest = 0
            for _, _, amount in sorted(flows):
                running += amount
                lowest = min(lowest, running)
            daily[k][date], required[k][date] = total, -lowest
        if n % 50 == 0:
            print(f"{n}/{len(groups)}", flush=True)

    OUT.mkdir(exist_ok=True)
    for k in MULTIPLES:
        with (OUT / f"halfcut_main_x{k}_lots.csv").open("w", encoding="utf-8-sig", newline="") as s:
            writer = csv.DictWriter(s, LOT_FIELDS, extrasaction="ignore")
            writer.writeheader()
            for lot in lots_by_k[k]:
                writer.writerow({**lot, **{f: lot.get(f, "") for f in LOT_FIELDS if f not in lot}})
    with (OUT / "halfcut_main_daily.csv").open("w", encoding="utf-8-sig", newline="") as s:
        writer = csv.writer(s)
        writer.writerow(["date", "status", "lots"] + [f"pnl_x{k}" for k in MULTIPLES])
        for g in groups:
            d = g["expiry_date"]
            n_lots = sum(1 for lot in lots_by_k[2] if lot["date"] == d)
            writer.writerow([d, excluded.get(d, "traded" if d in traded else "no_trade"), n_lots]
                            + [daily[k].get(d, "") for k in MULTIPLES])

    years = sorted({d[:4] for d in used_days})
    summary = {
        "spec": "하프컷 리버스_main 전략규칙 및 재현 명세 v1.0 (2026-11-23)",
        "expiry_days": len(groups), "computed_days": len(used_days),
        "excluded_days": excluded, "seed": SEED, "daily_budget": BUDGET,
    }
    for k in MULTIPLES:
        reasons = defaultdict(int)
        for lot in lots_by_k[k]:
            reasons[lot["reason"]] += 1
        summary[f"x{k}"] = {
            "lots": len(lots_by_k[k]), "exits": dict(reasons),
            "all": {**stats(used_days, daily[k], traded),
                    "seed_run": seed_run(used_days, daily[k], required[k], traded)},
            "years": {y: {**stats([d for d in used_days if d.startswith(y)], daily[k], traded),
                          "seed_run_fresh": seed_run([d for d in used_days if d.startswith(y)],
                                                     daily[k], required[k], traded)}
                      for y in years},
            "lots_2026": sum(1 for lot in lots_by_k[k] if lot["date"].startswith("2026")),
        }
    (OUT / "halfcut_main_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "excluded_days"}, ensure_ascii=False, indent=2))
    print("excluded", len(excluded), dict(sorted(excluded.items())))


if __name__ == "__main__":
    main()
