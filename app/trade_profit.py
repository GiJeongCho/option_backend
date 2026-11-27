"""Attach buy/sell lot profits from the pair exporters' explicit row pairs.

These exporters write BUY, SELL for each position before the API sorts the rows.
Do not infer FIFO: a later entry can hit its target before an older entry.
"""
from __future__ import annotations

PAIRED_STRATEGIES = {f"S1-v0.{multiple}" for multiple in (2, 3, 4, 5, 6)}


def attach_execution_profits(rows: list[dict[str, str]], strategy: str) -> list[dict[str, object]]:
    if strategy not in PAIRED_STRATEGIES:
        return [dict(row) for row in rows]
    if len(rows) % 2:
        raise ValueError(f"{strategy}: 매수·매도 체결 짝의 행 수가 맞지 않습니다.")
    annotated = []
    for index in range(0, len(rows), 2):
        buy, sell = rows[index:index + 2]
        if (buy.get("side") != "BUY" or sell.get("side") != "SELL" or
                any(buy.get(key) != sell.get(key) for key in ("date", "code", "campaign", "quantity")) or
                int(sell["minute"]) < int(buy["minute"])):
            raise ValueError(f"{strategy}: 원본 {index + 2}행의 매수·매도 연결을 확인할 수 없습니다.")
        cost = -int(buy["cash_flow"])
        if cost <= 0:
            raise ValueError(f"{strategy}: 매수 원가가 올바르지 않습니다.")
        realized = int(sell["cash_flow"]) - cost
        context = {
            "executionId": f"{strategy}:{buy['date']}:{buy['code']}:{index // 2 + 1}",
            "entryMinute": int(buy["minute"]),
            "entryPrice": float(buy["price"]),
            "entryCashCost": cost,
        }
        if "stop_policy" in buy:
            context.update({"stopPolicy": buy["stop_policy"],
                            "stopPrice": float(buy["stop_price"]) if buy.get("stop_price") else None})
        if buy.get("source_buy_row"):
            context["executionContext"] = {"mode": buy["mode"], "targetMultiple": int(buy["target_multiple"]),
                "activationMinute": int(buy["activation_minute"]), "p0Field": buy["p0_field"],
                "sourceBuyFile": buy["source_buy_file"], "sourceBuyRow": int(buy["source_buy_row"]),
                "sourceSellFile": buy["source_sell_file"], "sourceSellRow": int(buy["source_sell_row"]),
                "orderSequence": int(buy["order_sequence"]), "budgetBefore": int(buy["budget_before"]),
                "budgetAfter": int(buy["budget_after"]), "quantityByBudget": int(buy["quantity_by_budget"]),
                "quantityByVolume": int(buy["quantity_by_volume"]), "targetPrice": float(buy["target_price"])}
        annotated.extend([
            {**buy, **context, "realizedPnl": None, "realizedReturnPct": None},
            {**sell, **context, "realizedPnl": realized, "realizedReturnPct": realized / cost * 100},
        ])
    return annotated
