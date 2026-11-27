"""Add per-execution realized net PnL to an existing S8 browser CSV copy.

Preserves the original 34 columns verbatim. Matching uses all fill amounts and
the original result hash; no FIFO assumption and no source-file overwrite.
"""
from __future__ import annotations

import csv
import hashlib
import sys
from collections import defaultdict, deque
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from backend.app.trade_profit import attach_execution_profits


def minute(text):
    hour, minute_value = text.split(":")
    return int(hour) * 100 + int(minute_value)


def key_export(row):
    return (row[0].replace("-", ""), row[1], int(row[3]), "BUY" if row[25] else "SELL",
            minute(row[6]), Decimal(row[7]), int(row[8]), int(row[9]), int(row[10]), int(row[11]))


def key_native(row):
    return (row["date"], row["code"], int(row["campaign"]), row["side"], int(row["minute"]),
            Decimal(row["price"]), int(row["quantity"]), int(row["principal"]), int(row["fee"]), int(row["cash_flow"]))


def run(source: Path):
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header, rows = next(reader), list(reader)
    if len(header) != 34 or any(len(row) != 34 for row in rows):
        raise ValueError("원본 S8 내보내기의 34개 열을 확인할 수 없습니다.")
    native = ROOT / "backend/analysis/option_5x/output/strategy8_v02_x2_trades.csv"
    revision = hashlib.sha256(native.read_bytes()).hexdigest()[:16]
    if {row[33] for row in rows} != {revision}:
        raise ValueError("CSV의 결과 ID와 저장 결과가 달라 체결 손익을 연결하지 않았습니다.")
    with native.open(encoding="utf-8-sig", newline="") as stream:
        executions = attach_execution_profits(list(csv.DictReader(stream)), "S8-v0.2")
    lookup = defaultdict(deque)
    for row in executions:
        lookup[key_native(row)].append(row)
    enriched = []
    for row in rows:
        matches = lookup[key_export(row)]
        if not matches:
            raise ValueError(f"매수·매도 연결 실패: {row[:9]}")
        trade = matches.popleft()
        hhmm = int(trade["entryMinute"])
        enriched.append(row + [trade["executionId"], f"{hhmm // 100:02d}:{hhmm % 100:02d}",
                               trade["entryPrice"], trade["entryCashCost"],
                               trade["realizedPnl"] if trade["realizedPnl"] is not None else "",
                               round(trade["realizedReturnPct"], 6) if trade["realizedReturnPct"] is not None else ""])
    output = source.with_name(source.stem + "_실현손익추가.csv")
    with output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header + ["체결연결ID", "대응매수시각", "대응매수가", "대응매수원가(수수료포함)", "실현손익(원)", "실현수익률(%)"])
        writer.writerows(enriched)
    realized = sum(int(row[38]) for row in enriched if row[38] != "")
    assert realized == sum(int(row[11]) for row in rows)
    print(str(output))
    print(f"rows={len(enriched)} realized_pnl={realized} source_revision={revision}")


if __name__ == "__main__":
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else next((ROOT / "backend/test").glob("S8-v0.2_*_db8692bc.csv"))
    run(source)
