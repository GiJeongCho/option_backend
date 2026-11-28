from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .data_service import DataNotFoundError
from .performance_metrics import build_performance_report
from .strategy_metadata import STRATEGY_METADATA
from .trade_profit import PAIRED_STRATEGIES, attach_execution_profits


LOGIC_DOCUMENTS: dict[str, str] = {f"S1-v0.{multiple}": "S1_v0.2_main.md" for multiple in (2, 3, 4, 5, 6)}


def _integer(value: str | int | float | None) -> int:
    if value in (None, ""):
        return 0
    return int(float(value))


def _number(value: str | int | float | None) -> float:
    if value in (None, ""):
        return 0.0
    return float(value)


def _boolean(value: str | bool | None) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() == "true"


def _trade_day_summary(
    daily_rows: list[dict[str, str]],
) -> dict[str, int | float]:
    trade_days = [
        row
        for row in daily_rows
        if _boolean(row.get("entry_filled"))
        or _boolean(row.get("trade_day"))
        or _integer(row.get("initial_positions")) > 0
    ]
    profitable_days = sum(
        _integer(row.get("pnl")) > 0 for row in trade_days
    )
    losing_days = sum(
        _integer(row.get("pnl")) < 0 for row in trade_days
    )
    break_even_days = len(trade_days) - profitable_days - losing_days
    return {
        "tradeDays": len(trade_days),
        "profitableDays": profitable_days,
        "losingDays": losing_days,
        "breakEvenDays": break_even_days,
        "winRatePct": (
            round(profitable_days / len(trade_days) * 100, 2)
            if trade_days
            else 0.0
        ),
        "totalPnl": sum(_integer(row.get("pnl")) for row in daily_rows),
    }


class StrategyAnalysisService:
    def __init__(self, backend_dir: Path | None = None) -> None:
        self.backend_dir = backend_dir or Path(__file__).resolve().parents[1]
        self.output_dir = self.backend_dir / "analysis" / "option_5x" / "output"
        self.performance_benchmark_path = (
            self.backend_dir
            / "rowdata"
            / "코스피200 선물 (F) 선물 과거 데이터.csv"
        )

    @staticmethod
    def _read_csv(path: Path) -> list[dict[str, str]]:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    @staticmethod
    def _version_row_has_trade(row: dict[str, str]) -> bool:
        return (
            _boolean(row.get("entry_filled"))
            or _boolean(row.get("trade_day"))
            or _integer(row.get("initial_positions")) > 0
            or _integer(row.get("entry_quantity")) > 0
            or _integer(row.get("campaign_count")) > 0
        )

    @staticmethod
    def _first_row_number(
        row: dict[str, str],
        *keys: str,
    ) -> float:
        for key in keys:
            if row.get(key) not in (None, ""):
                return _number(row[key])
        return 0.0

    @classmethod
    def _version_summary(
        cls,
        daily_rows: list[dict[str, str]],
    ) -> dict[str, object]:
        if not daily_rows:
            raise ValueError("전략 일별 결과가 없습니다.")
        rows = sorted(daily_rows, key=lambda row: row["date"])
        trade_rows = [
            row for row in rows if cls._version_row_has_trade(row)
        ]
        pnl_values = [_integer(row.get("pnl")) for row in rows]
        trade_pnls = [_integer(row.get("pnl")) for row in trade_rows]
        initial_cash = _integer(rows[0].get("start_cash"))
        ending_cash = _integer(rows[-1].get("end_cash"))
        total_pnl = sum(pnl_values)
        positive_pnl = sum(value for value in trade_pnls if value > 0)
        negative_pnl = sum(value for value in trade_pnls if value < 0)
        profitable_days = sum(value > 0 for value in trade_pnls)
        losing_days = sum(value < 0 for value in trade_pnls)
        break_even_days = (
            len(trade_rows) - profitable_days - losing_days
        )

        peak = float(initial_cash)
        maximum_drawdown = 0.0
        maximum_drawdown_pct = 0.0
        for row in rows:
            equity = _number(row.get("end_cash"))
            peak = max(peak, equity)
            drawdown = equity - peak
            maximum_drawdown = min(maximum_drawdown, drawdown)
            if peak > 0:
                maximum_drawdown_pct = min(
                    maximum_drawdown_pct,
                    drawdown / peak * 100.0,
                )

        total_buy_principal = sum(
            cls._first_row_number(
                row,
                "total_buy_principal",
                "buy_principal",
                "initial_buy_principal",
            )
            for row in rows
        )
        total_fees = sum(
            cls._first_row_number(row, "total_fees", "fees")
            or (
                _number(row.get("buy_fee"))
                + _number(row.get("sell_fee"))
            )
            for row in rows
        )
        expired_quantity = sum(
            _integer(row.get("expired_quantity")) for row in rows
        )
        best_days = sorted(pnl_values, reverse=True)
        return {
            "period": {
                "start": rows[0]["date"],
                "end": rows[-1]["date"],
            },
            "expiryDays": len(rows),
            "signalDays": sum(
                _boolean(row.get("signal_found"))
                or cls._version_row_has_trade(row)
                for row in rows
            ),
            "tradeDays": len(trade_rows),
            "profitableDays": profitable_days,
            "losingDays": losing_days,
            "breakEvenDays": break_even_days,
            "noTradeDays": len(rows) - len(trade_rows),
            "winRatePct": (
                profitable_days / len(trade_rows) * 100.0
                if trade_rows
                else 0.0
            ),
            "initialCash": initial_cash,
            "endingCash": ending_cash,
            "totalPnl": total_pnl,
            "totalReturnPct": (
                total_pnl / initial_cash * 100.0
                if initial_cash
                else 0.0
            ),
            "profitFactor": (
                positive_pnl / abs(negative_pnl)
                if negative_pnl
                else None
            ),
            "averageTradeDayPnl": (
                total_pnl / len(trade_rows) if trade_rows else 0.0
            ),
            "minimumDayPnl": min(pnl_values, default=0),
            "maximumDayPnl": max(pnl_values, default=0),
            "maxDrawdown": round(maximum_drawdown),
            "maxDrawdownPct": maximum_drawdown_pct,
            "pnlExcludingBest3Days": total_pnl - sum(best_days[:3]),
            "pnlExcludingBest5Days": total_pnl - sum(best_days[:5]),
            "totalBuyPrincipal": round(total_buy_principal),
            "totalFees": round(total_fees),
            "expiredQuantity": expired_quantity,
        }

    @staticmethod
    def _version_metadata(
        strategy_version: str,
        label: str,
    ) -> dict[str, object]:
        metadata = STRATEGY_METADATA.get(strategy_version)
        if metadata is not None:
            return metadata
        family = strategy_version.split("-", 1)[0]
        return {
            "family": family,
            "familyLabel": family.replace("S", "전략 "),
            "title": label,
            "summary": "저장된 백테스트 결과를 표시하는 전략 버전입니다.",
            "status": "연구 버전",
            "entry": ["백테스트 원본 규칙 참조"],
            "exit": ["백테스트 원본 규칙 참조"],
            "risk": ["실거래 전 별도 전진검증 필요"],
        }

    def strategy_version_catalog(self) -> dict[str, object]:
        strategies: list[dict[str, object]] = []
        for version, (label, daily_path, trades_path) in (
            self._trade_sources().items()
        ):
            if not daily_path.exists() or not trades_path.exists():
                continue
            strategies.append(
                {
                    "version": version,
                    "label": label,
                    "metadata": self._version_metadata(version, label),
                    "summary": self._version_summary(
                        self._read_csv(daily_path)
                    ),
                }
            )
        if not strategies:
            raise DataNotFoundError("표시할 전략 결과가 없습니다.")
        ranked = sorted(
            strategies,
            key=lambda item: _number(
                dict(item["summary"]).get("totalReturnPct")
            ),
            reverse=True,
        )
        rank_by_version = {
            str(item["version"]): index
            for index, item in enumerate(ranked, start=1)
        }
        for item in strategies:
            item["returnRank"] = rank_by_version[str(item["version"])]
        return {
            "count": len(strategies),
            "defaultStrategyVersion": "S1-v0.2" if any(item["version"] == "S1-v0.2" for item in strategies) else strategies[0]["version"],
            "rankingBasis": "누적수익률 = 누적 순손익 ÷ 시작자금",
            "comparisonWarning": (
                "전략별 시작자금과 분석기간이 다르므로 순위는 저장된 "
                "백테스트 구간의 단순 누적수익률 비교입니다."
            ),
            "strategies": strategies,
        }

    def strategy_version_comparison(self, strategy_versions, year=None, start_date=None, end_date=None):
        versions = list(dict.fromkeys(strategy_versions))
        if len(versions) < 2 or len(versions) > 50:
            raise ValueError("등록된 전략을 2개 이상 선택하세요. 한 번에 최대 50개까지 비교할 수 있습니다.")
        series, dates = [], []
        for version in versions:
            detail = self.strategy_version_detail(version, year, start_date, end_date)
            summary = detail["summary"]
            initial = summary["initialCash"]
            points = [{"date": row["date"], "endCash": row["endCash"], "pnl": row["pnl"],
                       "returnPct": (row["endCash"]-initial)/initial*100} for row in detail["daily"]]
            dates.extend(row["date"] for row in points)
            series.append({"version": version, "label": detail["strategyLabel"], "family": detail["metadata"]["family"],
                           "title": detail["metadata"]["title"], "period": summary["period"], "initialCash": initial,
                           "endingCash": summary["endingCash"], "totalPnl": summary["totalPnl"],
                           "totalReturnPct": summary["totalReturnPct"], "winRatePct": summary["winRatePct"], "points": points})
        return {"period": {"start": min(dates), "end": max(dates)}, "valueBasis": "Net profit / identical initial capital",
                "selectedCount": len(series), "series": series}

    def strategy_version_logic(
        self,
        strategy_version: str,
    ) -> dict[str, object]:
        sources = self._trade_sources()
        if strategy_version not in sources:
            raise ValueError(f"지원하지 않는 전략: {strategy_version}")
        label, daily_path, trades_path = sources[strategy_version]
        if not daily_path.exists() or not trades_path.exists():
            raise DataNotFoundError(
                f"{strategy_version} 거래 결과 파일이 없습니다."
            )
        metadata = self._version_metadata(strategy_version, label)
        summary = self._version_summary(self._read_csv(daily_path))
        document_name = LOGIC_DOCUMENTS.get(strategy_version)
        document_path = (
            self.backend_dir / "docs" / document_name
            if document_name
            else None
        )
        document_content = None
        if document_path is not None and document_path.exists():
            document_content = document_path.read_text(encoding="utf-8")
        return {
            "strategyVersion": strategy_version,
            "strategyLabel": label,
            "metadata": metadata,
            "summary": summary,
            "document": {
                "available": document_content is not None,
                "name": document_name,
                "content": document_content,
                "note": (
                    "연결된 상세 Markdown 문서를 함께 표시합니다."
                    if document_content is not None
                    else (
                        "이 버전의 전용 Markdown 문서는 아직 없습니다. "
                        "진입·청산·위험관리 메타데이터를 표시합니다."
                    )
                ),
            },
        }

    @staticmethod
    def _version_exit_reasons(
        trade_rows: list[dict[str, str]],
    ) -> list[dict[str, object]]:
        campaigns: dict[
            tuple[str, str, str],
            list[dict[str, str]],
        ] = defaultdict(list)
        for row in trade_rows:
            campaigns[
                (
                    row.get("date", ""),
                    row.get("code", ""),
                    row.get("campaign", "1") or "1",
                )
            ].append(row)
        grouped: dict[str, list[int]] = defaultdict(list)
        for rows in campaigns.values():
            ordered = sorted(
                rows,
                key=lambda row: (
                    _integer(row.get("minute")),
                    0 if row.get("side") == "BUY" else 1,
                ),
            )
            exits = [
                row
                for row in ordered
                if row.get("side") in {"SELL", "EXPIRE"}
            ]
            reason = (
                exits[-1].get("reason", "UNKNOWN")
                if exits
                else "OPEN_OR_UNRESOLVED"
            )
            grouped[reason].append(
                sum(_integer(row.get("cash_flow")) for row in ordered)
            )
        result = []
        for reason, values in grouped.items():
            result.append(
                {
                    "reason": reason,
                    "count": len(values),
                    "profitableCount": sum(value > 0 for value in values),
                    "losingCount": sum(value < 0 for value in values),
                    "breakEvenCount": sum(value == 0 for value in values),
                    "totalPnl": sum(values),
                    "averagePnl": sum(values) / len(values),
                }
            )
        return sorted(result, key=lambda row: _integer(row["totalPnl"]))

    @staticmethod
    def _version_monthly_losses(
        daily_rows: list[dict[str, str]],
    ) -> list[dict[str, object]]:
        grouped: dict[str, list[int]] = defaultdict(list)
        for row in daily_rows:
            pnl = _integer(row.get("pnl"))
            if pnl < 0:
                date_value = row.get("date", "")
                grouped[
                    f"{date_value[:4]}-{date_value[4:6]}"
                ].append(pnl)
        return [
            {
                "month": month,
                "lossDays": len(values),
                "totalLoss": sum(values),
                "averageLoss": sum(values) / len(values),
                "worstLoss": min(values),
            }
            for month, values in sorted(grouped.items())
        ]

    def strategy_version_detail(
        self,
        strategy_version: str,
        year: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, object]:
        sources = self._trade_sources()
        if strategy_version not in sources:
            raise ValueError(f"지원하지 않는 전략: {strategy_version}")
        label, daily_path, trades_path = sources[strategy_version]
        if not daily_path.exists() or not trades_path.exists():
            raise DataNotFoundError(
                f"{strategy_version} 거래 결과 파일이 없습니다."
            )
        all_rows = sorted(
            self._read_csv(daily_path),
            key=lambda row: row["date"],
        )
        all_trades = self._read_csv(trades_path)
        available_years = sorted(
            {row["date"][:4] for row in all_rows if row.get("date")}
        )
        selected_year = year if year and year != "ALL" else None
        if selected_year and selected_year not in available_years:
            raise DataNotFoundError(
                f"{strategy_version} 전략에 {selected_year}년 데이터가 없습니다."
            )

        if start_date and end_date and start_date > end_date:
            raise ValueError("시작일이 종료일보다 늦습니다.")
        def included(date):
            return ((not selected_year or date.startswith(selected_year)) and
                    (not start_date or date >= start_date) and (not end_date or date <= end_date))
        selected_rows = [row for row in all_rows if included(row["date"])]
        if not selected_rows:
            raise DataNotFoundError("선택한 기간에 계산 가능한 날짜가 없습니다.")
        daily_rows = []
        running = _integer(all_rows[0].get("start_cash"))
        for row in selected_rows:
            rebased = dict(row)
            rebased["start_cash"] = str(running)
            running += _integer(row["pnl"])
            rebased["end_cash"] = str(running)
            daily_rows.append(rebased)
        trade_rows = [row for row in all_trades if included(row["date"])]

        summary = self._version_summary(daily_rows)
        catalog = self.strategy_version_catalog()
        selected_catalog = next(
            item
            for item in list(catalog["strategies"])
            if dict(item)["version"] == strategy_version
        )
        daily = [
            {
                "date": row["date"],
                "startCash": _integer(row.get("start_cash")),
                "endCash": _integer(row.get("end_cash")),
                "pnl": _integer(row.get("pnl")),
                "tradeDay": self._version_row_has_trade(row),
            }
            for row in daily_rows
        ]
        loss_days = sorted(
            (row for row in daily if _integer(row["pnl"]) < 0),
            key=lambda row: _integer(row["pnl"]),
        )
        profit_days = sorted(
            (row for row in daily if _integer(row["pnl"]) > 0),
            key=lambda row: _integer(row["pnl"]),
            reverse=True,
        )
        return {
            "strategyVersion": strategy_version,
            "strategyLabel": label,
            "metadata": self._version_metadata(strategy_version, label),
            "dataAvailability": self._main_availability(strategy_version, selected_year, len(daily_rows), start_date, end_date),
            "availableYears": available_years,
            "selectedYear": selected_year,
            "summary": summary,
            "ranking": {
                "returnRank": dict(selected_catalog)["returnRank"],
                "strategyCount": catalog["count"],
                "isHighestReturn": (
                    catalog["defaultStrategyVersion"] == strategy_version
                ),
                "basis": catalog["rankingBasis"],
                "warning": catalog["comparisonWarning"],
            },
            "daily": daily,
            "worstDays": loss_days[:15],
            "bestDays": profit_days[:10],
            "monthlyLosses": self._version_monthly_losses(daily_rows),
            "exitReasons": self._version_exit_reasons(trade_rows),
        }

    def _main_availability(self, strategy_version, year, computed_days, start_date=None, end_date=None):
        if strategy_version not in STRATEGY_METADATA:
            return None
        report = json.loads((self.output_dir / "strategy1_main_summary.json").read_text(encoding="utf-8"))
        excluded = [{"date": row["expiry_date"], "reason": row["status"]} for row in report["excluded_days"]
                    if (not year or row["expiry_date"].startswith(year)) and (not start_date or row["expiry_date"] >= start_date) and (not end_date or row["expiry_date"] <= end_date)]
        return {"candidateDays": computed_days + len(excluded), "computedDays": computed_days,
                "excludedDays": len(excluded), "excluded": excluded, "officialMappingVerified": False}

    def strategy_seed_backtest(
        self,
        strategy_version: str,
        initial_cash: int,
    ) -> dict[str, object]:
        if initial_cash <= 0:
            raise ValueError("시작 시드는 0원보다 커야 합니다.")
        sources = self._trade_sources()
        if strategy_version not in sources:
            raise ValueError(f"지원하지 않는 전략: {strategy_version}")
        label, daily_path, trades_path = sources[strategy_version]
        if not daily_path.exists() or not trades_path.exists():
            raise DataNotFoundError(
                f"{strategy_version} 거래 결과 파일이 없습니다."
            )

        source_daily = sorted(
            self._read_csv(daily_path),
            key=lambda row: row["date"],
        )
        source_trades = self._read_csv(trades_path)
        trades_by_date: dict[str, list[dict[str, str]]] = defaultdict(list)
        for row in source_trades:
            trades_by_date[row["date"]].append(row)

        required_cash_by_date: dict[str, int] = {}
        for date_value, rows in trades_by_date.items():
            running_cash_flow = 0
            lowest_cash_flow = 0
            for row in sorted(
                rows,
                key=lambda item: (
                    _integer(item.get("minute")),
                    0 if item.get("side") == "BUY" else 1,
                    item.get("code", ""),
                    _integer(item.get("campaign")),
                ),
            ):
                running_cash_flow += _integer(row.get("cash_flow"))
                lowest_cash_flow = min(
                    lowest_cash_flow,
                    running_cash_flow,
                )
            required_cash_by_date[date_value] = abs(lowest_cash_flow)

        boolean_trade_fields = (
            "entry_filled",
            "trade_day",
            "late_reentry_filled",
        )
        numeric_trade_fields = (
            "initial_positions",
            "entry_quantity",
            "campaign_count",
            "entry_stages",
            "entry_quantity",
            "added_quantity",
            "total_quantity",
            "buy_principal",
            "initial_buy_principal",
            "late_buy_principal",
            "total_buy_principal",
            "maximum_deployed_principal",
            "fees",
            "total_fees",
            "buy_fee",
            "sell_fee",
            "gross_sales",
            "failed_sale_proceeds",
            "expired_quantity",
        )
        cash = initial_cash
        replay_rows: list[dict[str, str]] = []
        daily: list[dict[str, object]] = []
        executed_trade_dates: set[str] = set()
        skipped_dates: list[dict[str, object]] = []
        for source_row in source_daily:
            row = dict(source_row)
            date_value = row["date"]
            source_trade_day = self._version_row_has_trade(row)
            required_cash = required_cash_by_date.get(date_value, 0)
            executable = (
                not source_trade_day or required_cash <= cash
            )
            pnl = _integer(row.get("pnl")) if executable else 0
            start_cash = cash
            cash += pnl
            row["start_cash"] = str(start_cash)
            row["end_cash"] = str(cash)
            row["pnl"] = str(pnl)
            if source_trade_day and executable:
                executed_trade_dates.add(date_value)
            elif source_trade_day:
                for field in boolean_trade_fields:
                    if field in row:
                        row[field] = "False"
                for field in numeric_trade_fields:
                    if field in row:
                        row[field] = "0"
                skipped_dates.append(
                    {
                        "date": date_value,
                        "availableCash": start_cash,
                        "requiredCash": required_cash,
                    }
                )
            replay_rows.append(row)
            daily.append(
                {
                    "date": date_value,
                    "startCash": start_cash,
                    "endCash": cash,
                    "pnl": pnl,
                    "tradeDay": source_trade_day and executable,
                    "requiredCash": required_cash,
                    "skippedForCash": source_trade_day and not executable,
                }
            )

        summary = self._version_summary(replay_rows)
        loss_days = sorted(
            (row for row in daily if _integer(row["pnl"]) < 0),
            key=lambda row: _integer(row["pnl"]),
        )
        profit_days = sorted(
            (row for row in daily if _integer(row["pnl"]) > 0),
            key=lambda row: _integer(row["pnl"]),
            reverse=True,
        )
        executed_trades = [
            row
            for row in source_trades
            if row["date"] in executed_trade_dates
        ]
        performance = build_performance_report(
            strategy_version,
            f"{label} · 시드 {initial_cash:,}원",
            replay_rows,
            self.performance_benchmark_path,
        )
        return {
            "strategyVersion": strategy_version,
            "strategyLabel": label,
            "initialCash": initial_cash,
            "originalInitialCash": _integer(
                source_daily[0].get("start_cash")
            ),
            "rules": {
                "changedParameter": "initial_cash",
                "entryExitRules": "원본 전략과 동일",
                "positionQuantities": "원본 전략과 동일",
                "leverage": "사용하지 않음",
                "insufficientCashAction": "해당 날짜 신규진입 전체 건너뜀",
            },
            "summary": summary,
            "execution": {
                "originalTradeDays": sum(
                    self._version_row_has_trade(row)
                    for row in source_daily
                ),
                "executedTradeDays": len(executed_trade_dates),
                "skippedTradeDays": len(skipped_dates),
                "skippedDates": skipped_dates,
            },
            "daily": daily,
            "worstDays": loss_days[:15],
            "bestDays": profit_days[:10],
            "monthlyLosses": self._version_monthly_losses(replay_rows),
            "exitReasons": self._version_exit_reasons(executed_trades),
            "performanceMetrics": performance,
        }

    def strategy_performance_metrics(
        self,
        strategy_version: str,
        risk_free_annual_pct: float = 0.0,
        target_annual_pct: float = 0.0,
    ) -> dict[str, object]:
        sources = self._trade_sources()
        if strategy_version not in sources:
            raise ValueError(f"지원하지 않는 전략: {strategy_version}")
        label, daily_path, _ = sources[strategy_version]
        if not daily_path.exists():
            raise DataNotFoundError(
                f"{strategy_version} 일별 결과 파일이 없습니다."
            )
        if not self.performance_benchmark_path.exists():
            raise DataNotFoundError(
                "코스피200 선물 벤치마크 파일이 없습니다."
            )
        try:
            return build_performance_report(
                strategy_version,
                label,
                self._read_csv(daily_path),
                self.performance_benchmark_path,
                risk_free_annual_pct=risk_free_annual_pct,
                target_annual_pct=target_annual_pct,
            )
        except FileNotFoundError as error:
            raise DataNotFoundError(str(error)) from error

    def _trade_sources(self) -> dict[str, tuple[str, Path, Path]]:
        return {version: (STRATEGY_METADATA[version]["title"],
                         self.output_dir / f"strategy1_main_v0{multiple}_x{multiple}_daily.csv",
                         self.output_dir / f"strategy1_main_v0{multiple}_x{multiple}_trades.csv")
                for multiple in (2, 3, 4, 5, 6) for version in (f"S1-v0.{multiple}",)}

    def _trade_position_sources(self) -> dict[str, Path]:
        return {}

    @staticmethod
    def _strategy_trade_context(strategy_version, position):
        return None

    @staticmethod
    def _pair_signal_context(row: dict[str, str]) -> dict[str, object] | None:
        if not row.get("signal_code"):
            return None
        return {
            "code": row["signal_code"],
            "callPut": row["signal_call_put"],
            "p0": _number(row["signal_p0"]),
            "minute": _integer(row["signal_minute"]),
            "close": _number(row["signal_close"]),
            "ownP0": _number(row["own_p0"]),
            "ownP0Minute": _integer(row["own_p0_minute"]),
            "decisionClose": _number(row["decision_close"]),
            "pairRule": row["pair_rule"],
            "series": row["pair_series"],
            "productKind": row["pair_product_kind"],
            "ma120CrossMinute": _integer(row.get("ma120_cross_minute")) or None,
            "ma120CrossClose": _number(row["ma120_cross_close"]) if row.get("ma120_cross_close") else None,
            "ma120CrossValue": _number(row["ma120_cross_value"]) if row.get("ma120_cross_value") else None,
            "orderReadyMinute": _integer(row.get("order_ready_minute")) or None,
            "ma120GapAnchor": row.get("ma120_gap_anchor", ""),
            "ma120CrossMa5": _number(row["ma120_cross_ma5"]) if row.get("ma120_cross_ma5") else None,
            "ma120CrossType": row.get("ma120_cross_type", ""),
            **({"ma120PriorDate": row["ma120_prior_date"], "ma120PriorCode": row.get("ma120_prior_code", ""),
                "signalPriorCode": row.get("signal_prior_code", ""),
                "ma120CrossPrevClose": _number(row["ma120_cross_prev_close"]) if row.get("ma120_cross_prev_close") else None,
                "ma120CrossPrevValue": _number(row["ma120_cross_prev_value"]) if row.get("ma120_cross_prev_value") else None}
               if row.get("ma120_prior_date") else {}),
        }

    def strategy_trade_records(
        self, strategy_version: str, losses_only: bool = True
    ) -> dict[str, object]:
        sources = self._trade_sources()
        if strategy_version not in sources:
            raise ValueError(f"지원하지 않는 전략: {strategy_version}")
        label, daily_path, trades_path = sources[strategy_version]
        if not daily_path.exists() or not trades_path.exists():
            raise DataNotFoundError(
                f"{strategy_version} 거래 결과 파일이 없습니다."
            )
        daily_rows = self._read_csv(daily_path)
        selected_summary = _trade_day_summary(daily_rows)
        call_put_by_key = {
            (row.get("date", ""), row.get("code", "")): row.get(
                "call_put", ""
            )
            for row in daily_rows
        }
        position_by_key: dict[
            tuple[str, str, str], dict[str, str]
        ] = {}
        position_path = self._trade_position_sources().get(
            strategy_version
        )
        if position_path is not None and position_path.exists():
            position_by_key = {
                (
                    row["date"],
                    row["code"],
                    row.get("campaign", "1") or "1",
                ): row
                for row in self._read_csv(position_path)
            }
        grouped: dict[
            tuple[str, str, str], list[dict[str, str]]
        ] = defaultdict(list)
        trade_bytes = trades_path.read_bytes()
        trade_rows = list(csv.DictReader(io.StringIO(trade_bytes.decode("utf-8-sig"))))
        trade_rows = attach_execution_profits(trade_rows, strategy_version)
        data_revision = hashlib.sha256(trade_bytes).hexdigest()[:16]
        data_updated_at = datetime.fromtimestamp(trades_path.stat().st_mtime, timezone.utc).isoformat()
        for row in trade_rows:
            key = (
                row["date"],
                row["code"],
                row.get("campaign", "1") or "1",
            )
            grouped[key].append(row)

        records: list[dict[str, object]] = []
        for (date_value, code, campaign), rows in grouped.items():
            ordered = sorted(
                rows,
                key=lambda row: (
                    _integer(row["minute"]),
                    0 if row["side"] == "BUY" else 1,
                ),
            )
            pnl = sum(_integer(row["cash_flow"]) for row in ordered)
            if losses_only and pnl >= 0:
                continue
            actionable = [
                row
                for row in ordered
                if row["side"] in {"BUY", "SELL"}
            ]
            if not actionable:
                continue
            call_put = (
                ordered[0].get("call_put")
                or call_put_by_key.get((date_value, code), "")
            )
            records.append(
                {
                    "id": (
                        f"{strategy_version}:{date_value}:"
                        f"{code}:{campaign}"
                    ),
                    "date": date_value,
                    "code": code,
                    "callPut": call_put,
                    "campaign": _integer(campaign),
                    "pnl": pnl,
                    "buyPrincipal": sum(
                        _integer(row["principal"])
                        for row in ordered
                        if row["side"] == "BUY"
                    ),
                    "fees": sum(
                        _integer(row["fee"]) for row in ordered
                    ),
                    "firstMinute": min(
                        _integer(row["minute"]) for row in actionable
                    ),
                    "lastMinute": max(
                        _integer(row["minute"]) for row in actionable
                    ),
                    "pairSignal": self._pair_signal_context(ordered[0]),
                    "strategyContext": self._strategy_trade_context(
                        strategy_version,
                        position_by_key.get(
                            (date_value, code, campaign)
                        ),
                    ),
                    "trades": [
                        {
                            "minute": _integer(row["minute"]),
                            "side": row["side"],
                            "reason": row["reason"],
                            "stage": _integer(row.get("stage")),
                            "quantity": _integer(row["quantity"]),
                            "price": _number(row["price"]),
                            "principal": _integer(row["principal"]),
                            "fee": _integer(row["fee"]),
                            "cashFlow": _integer(row["cash_flow"]),
                            **{field: row[field] for field in (
                                "executionId", "entryMinute", "entryPrice", "entryCashCost",
                                "realizedPnl", "realizedReturnPct",
                                "stopPolicy", "stopPrice",
                                "executionContext",
                            ) if field in row},
                        }
                        for row in ordered
                        if row["side"] in {"BUY", "SELL", "EXPIRE"}
                    ],
                }
            )
        records.sort(
            key=lambda row: (
                str(row["date"]),
                _integer(row["firstMinute"]),
            ),
            reverse=True,
        )
        return {
            "strategyVersion": strategy_version,
            "strategyLabel": label,
            "lossesOnly": losses_only,
            "executionProfitAvailable": strategy_version in PAIRED_STRATEGIES,
            "dataRevision": data_revision,
            "dataUpdatedAt": data_updated_at,
            "count": len(records),
            "summary": selected_summary,
            "records": records,
            "strategies": [
                {
                    "version": version,
                    "label": source[0],
                    **_trade_day_summary(self._read_csv(source[1])),
                }
                for version, source in sources.items()
                if source[1].exists() and source[2].exists()
            ],
        }
