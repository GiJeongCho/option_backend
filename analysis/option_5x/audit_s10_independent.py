"""S10 독립 검산기 — 원본 1분봉 CSV에서 S10 규칙을 다시 계산해 저장 결과와 대조한다.

운영 엔진(strategy10_entry_stop_backtest / strategy6_v01_pair_half_backtest /
minimal_baseline_backtest)의 P0·짝·반토막·MA120·체결·청산 함수를 쓰지 않는다.
파일 목록·만기 그룹·종목명 파싱(데이터 선택)만 count_opportunities에서 가져온다.

실행: analysis/option_5x 에서 `python audit_s10_independent.py`
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from count_opportunities import (DAY_MARKET_ID, PROFILE_PATH, derive_expiry_groups,
                                 extract_series, product_kind, target_file_map)

OUT = Path(__file__).resolve().parent / "output"
MULT = 250_000
FEE = 500
SEED = 20_000_000
BUDGET = Decimal(5_000_000)
TICK = Decimal("0.01")
EPS = 1e-9


def minutes(start: int, end: int) -> list[int]:
    out, t = [], (start // 100) * 60 + start % 100
    while True:
        hhmm = (t // 60) * 100 + t % 60
        if hhmm > end:
            return out
        out.append(hhmm)
        t += 1


GRID = minutes(900, 1519)
POS = {m: i for i, m in enumerate(GRID)}


def load(path: Path, kind: str, series: str) -> tuple[dict, dict, int]:
    """종목코드 → {분: [o,h,l,c,v]} (09:00~15:19 주간). 15:19 이후 원본 분봉 수도 센다."""
    bars: dict[str, dict[int, list]] = defaultdict(dict)
    side: dict[str, str] = {}
    late = 0
    with path.open(encoding="cp949", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["시장ID"] != DAY_MARKET_ID:
                continue
            name = row["종목명"]
            if product_kind(name) != kind or extract_series(name) != series:
                continue
            try:
                m = int(row["기준시각"].strip())
                o, h, l, c = (float(row[k]) for k in ("시가", "고가", "저가", "종가"))
                v = int(float(row["거래량"]))
            except (TypeError, ValueError):
                continue
            if m > 1519:
                late += 1
            if m not in POS:
                continue
            code = row["종목코드"]
            side.setdefault(code, row["콜풋구분"])
            prev = bars[code].get(m)
            bars[code][m] = [o, h, l, c, v] if prev is None else \
                [prev[0], max(prev[1], h), min(prev[2], l), c, prev[4] + v]
    return bars, side, late


def ffill_close(b: dict[int, list]) -> list[float | None]:
    out, last = [], None
    for m in GRID:
        if m in b:
            last = b[m][3]
        out.append(last)
    return out


def p0(b):
    for m in GRID:
        if m > 910:
            return None
        if m in b:
            for price in b[m][:4][0:1] + [b[m][3], b[m][1], b[m][2]]:  # 시가→종가→고가→저가
                if 0.40 - EPS <= price <= 1.20 + EPS:
                    return price, m
    return None


def first_half(b, value, from_minute):
    for m in GRID:
        if m >= max(from_minute, 911) and m in b and b[m][3] <= value * 0.5 + EPS:
            return m
    return None


def ma120(cur, prior):
    cur_close = ffill_close(cur)
    first_open = next((cur[m][0] for m in GRID if m in cur), None)
    series_prior = []
    if prior is not None and first_open:
        pc = ffill_close(prior)
        last = next((c for c in reversed(pc) if c is not None), None)
        if last:
            series_prior = [c * first_open / last if c is not None else None for c in pc]
    seq = series_prior + cur_close
    out = {}
    for j, m in enumerate(GRID):
        end = len(series_prior) + j
        window = seq[end - 119:end + 1] if end >= 119 else None
        out[m] = None if window is None or any(x is None for x in window) else sum(window) / 120
    return out


def stop_of(p, fill: Decimal):
    if fill < Decimal(str(p)):
        return None
    return (Decimal(str(p)) * Decimal("0.0991") / TICK).to_integral_value(rounding=ROUND_FLOOR) * TICK


def simulate(cur, side, prior_all, fee_in_budget=True):
    info = {}
    for code, b in cur.items():
        found = p0(b)
        if found:
            info[code] = found
    order = sorted(info, key=lambda c: (info[c][0], c))
    halves = {c: first_half(cur[c], info[c][0], info[c][1]) for c in order}
    plans = []
    for code in order:
        mine = info[code][0]
        opp = [c for c in order if side[c] != side[code]]
        if not opp:
            continue
        sig = min(opp, key=lambda c: (round(abs(info[c][0] - mine), 8), info[c][0], c))
        s_min, own = halves[sig], halves[code]
        if s_min is None or s_min >= 1100 or (own is not None and own <= s_min):
            continue
        decision = ffill_close(cur[code])[POS[s_min]]
        if decision is None:
            continue
        trigger = s_min
        if decision >= mine:
            ma = ma120(cur[code], prior_all.get(code))
            closes = ffill_close(cur[code])
            trigger = None
            for m in GRID[max(POS[s_min], 1):POS[1100] + 1]:
                i = POS[m]
                pm = GRID[i - 1]
                if (m in cur[code] and closes[i - 1] is not None and ma[m] is not None and ma[pm] is not None
                        and closes[i - 1] <= ma[pm] + EPS and closes[i] > ma[m] + EPS):
                    trigger = m
                    break
            if trigger is None:
                continue
        ready = POS[trigger] + 1
        if ready > POS[1100]:
            continue
        plans.append((GRID[ready], code, mine, own))
    left, fills = BUDGET, []
    for m in GRID[POS[911]:POS[1100] + 1]:
        for ready, code, mine, own in plans:
            if m < ready or (own is not None and m > own) or m not in cur[code]:
                continue
            o, h, l, c, v = cur[code][m]
            fill = Decimal(str(o)) + TICK
            if fill > Decimal(str(h)) or fill <= Decimal(str(mine)) * Decimal("0.5"):
                continue
            unit = fill * MULT + FEE
            budget_unit = unit if fee_in_budget else fill * MULT  # 엑셀 비교용: 수수료를 예산 밖에서 차감
            qty = min(int(left // budget_unit), v // 10)
            if qty < 1:
                continue
            left -= qty * budget_unit
            fills.append({"code": code, "minute": m, "fill": fill, "qty": qty, "cost": int(qty * unit),
                          "p0": mine, "stop": stop_of(mine, fill)})
    return fills


def exit_of(cur_b, f, multiple):
    target = f["fill"] * multiple
    for m in GRID[POS[f["minute"]] + 1:]:
        if m not in cur_b:
            continue
        o, h, l, c, v = cur_b[m]
        if f["stop"] is not None and Decimal(str(l)) <= f["stop"]:
            return m, f["stop"], "STOP"
        if Decimal(str(h)) >= target:
            return m, target, "TARGET"
    last = max(m for m in cur_b)
    return last, Decimal(str(cur_b[last][3])), "LAST_CLOSE"


def seed_run(results, required, days):
    """시드 2,000만원 계좌: 그날 필요한 현금이 잔고보다 크면 그날 전체를 건너뛴다."""
    cash, low, skipped, traded, wins = SEED, SEED, 0, 0, 0
    for d in days:
        pnl, trade = results[d]
        if trade and required[d] > cash:
            skipped += 1
            continue
        cash += pnl
        low = min(low, cash)
        if trade:
            traded += 1
            wins += pnl > 0
    return {"end_cash": cash, "return_pct": round((cash - SEED) / SEED * 100, 2), "min_cash": low,
            "executed_days": traded, "skipped_days": skipped,
            "win_rate_pct": round(wins / traded * 100, 1) if traded else None}


def yearly(results, required, saved):
    out = {}
    for year in sorted({d[:4] for d in results}):
        days = [d for d in sorted(results) if d.startswith(year)]
        traded = [results[d][0] for d in days if results[d][1]]
        pnl = sum(results[d][0] for d in days)
        cum, peak, mdd = 0, 0, 0
        for d in days:
            cum += results[d][0]
            peak = max(peak, cum)
            mdd = min(mdd, cum - peak)
        out[year] = {
            "period": f"{days[0]}~{days[-1]}", "pnl": pnl, "return_pct": round(pnl / SEED * 100, 2),
            "saved_pnl_matches": pnl == sum(saved[d][0] for d in days),
            "trade_days": len(traded), "win_days": sum(p > 0 for p in traded),
            "win_rate_pct": round(sum(p > 0 for p in traded) / len(traded) * 100, 1) if traded else None,
            "avg_win": round(sum(p for p in traded if p > 0) / max(1, sum(p > 0 for p in traded))),
            "avg_loss": round(sum(p for p in traded if p < 0) / max(1, sum(p < 0 for p in traded))),
            "max_drawdown_won": mdd,
            "seed_run_fresh_20m": seed_run(results, required, days),
        }
    return out


def main():
    files = target_file_map()
    dates = sorted(files)
    with (OUT / "strategy10_v02_x2_daily.csv").open(encoding="utf-8") as s:
        cutoff = max(r["date"] for r in csv.DictReader(s))
    groups = [g for g in derive_expiry_groups(json.loads(PROFILE_PATH.read_text(encoding="utf-8")))
              if g["expiry_date"] <= cutoff and g["expiry_date"] in files]
    mine = {k: {} for k in (2, 3, 4, 5)}
    mine_fills = {k: Counter() for k in (2, 3, 4, 5)}
    reasons = {k: Counter() for k in (2, 3, 4, 5)}
    required = {k: {} for k in (2, 3, 4, 5)}
    late_rows = 0
    for n, g in enumerate(groups, 1):
        d = g["expiry_date"]
        cur, side, late = load(files[d], g["product_kind"], g["series"])
        late_rows += late
        prior = {}
        for pd in reversed([x for x in dates if x < d]):
            pb, _, _ = load(files[pd], g["product_kind"], g["series"])
            if pb:
                prior = pb
                break
        fills = simulate(cur, side, prior)
        for k in mine:
            pnl = 0
            flows = []
            for f in fills:
                m, price, why = exit_of(cur[f["code"]], f, k)
                sale = int(price * f["qty"] * MULT) - f["qty"] * FEE
                pnl += sale - f["cost"]
                flows += [(f["minute"], 0, -f["cost"]), (m, 1, sale)]
                reasons[k][why] += 1
                mine_fills[k][(d, f["code"], f["minute"], str(f["fill"]), f["qty"], m, str(price))] += 1
            running = lowest = 0
            for _, _, amount in sorted(flows):  # 같은 분은 매수 먼저(앱 시드 실행과 같은 순서)
                running += amount
                lowest = min(lowest, running)
            required[k][d] = -lowest
            mine[k][d] = (pnl, bool(fills))
        if n % 50 == 0:
            print(f"audit {n}/{len(groups)}", flush=True)
    report = {"late_rows_after_1519_ignored": late_rows}
    for k in mine:
        with (OUT / f"strategy10_v0{k}_x{k}_daily.csv").open(encoding="utf-8") as s:
            saved = {r["date"]: (int(float(r["pnl"])), r["trade_day"] == "True") for r in csv.DictReader(s)}
        with (OUT / f"strategy10_v0{k}_x{k}_trades.csv").open(encoding="utf-8") as s:
            rows = list(csv.DictReader(s))
        saved_fills = Counter()
        for b, sl in zip(rows[0::2], rows[1::2]):
            saved_fills[(b["date"], b["code"], int(b["minute"]), str(Decimal(b["price"]).quantize(TICK)),
                         int(b["quantity"]), int(sl["minute"]), str(Decimal(sl["price"])))] += 1
        norm = Counter({(a, b, c, str(Decimal(dd).quantize(TICK)), e, f, str(Decimal(str(float(gg))))): v
                        for (a, b, c, dd, e, f, gg), v in mine_fills[k].items()})
        pnl_diff = [d for d in mine[k] if mine[k][d][0] != saved.get(d, (None,))[0]]
        traded = [v for v in mine[k].values() if v[1]]
        wins = sum(p > 0 for p, t in traded)
        total = sum(p for p, _ in mine[k].values())
        report[f"S10-v0.{k}"] = {
            "days": len(mine[k]), "pnl_mismatch_days": pnl_diff[:20], "pnl_mismatch_count": len(pnl_diff),
            "fill_rows_only_in_audit": sum((norm - saved_fills).values()),
            "fill_rows_only_in_saved": sum((saved_fills - norm).values()),
            "total_pnl": total, "return_pct": round(total / SEED * 100, 4),
            "trade_days": len(traded), "win_days": wins, "win_rate_pct": round(wins / len(traded) * 100, 2),
            "exits": dict(reasons[k]),
            "seed_run_full_period": seed_run(mine[k], required[k], sorted(mine[k])),
            "years": yearly(mine[k], required[k], saved),
        }
    (OUT / "audit_s10_independent.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
