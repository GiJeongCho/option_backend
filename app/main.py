from __future__ import annotations

import json
import asyncio
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from .data_service import DataNotFoundError, MarketDataService
from .multiple_charts_service import (
    MultipleChartsDataError,
    MultipleChartsService,
)
from .strategy_analysis_service import StrategyAnalysisService
from .strategy_export import build_strategy_workbook
from .paper_trading.worker import PaperWorker


@asynccontextmanager
async def lifespan(application):
    worker=PaperWorker()
    application.state.paper_worker=worker
    worker.start()
    try:yield
    finally:await worker.close()


app = FastAPI(
    title="코스피200 위클리옵션 로컬 차트 API",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://netbitex.com",
        "https://www.netbitex.com",
    ],
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

service = MarketDataService()
strategy_analysis_service = StrategyAnalysisService()
multiple_charts_service = MultipleChartsService()


@app.get('/api/paper/status')
async def paper_status():
    worker=getattr(app.state,'paper_worker',None)
    return worker.snapshot() if worker else PaperWorker().snapshot()


@app.get('/api/paper/entry-decisions')
async def paper_entry_decisions(date: str | None = Query(default=None,pattern=r'^\d{8}$')):
    if date:
        try:datetime.strptime(date,'%Y%m%d')
        except ValueError:raise HTTPException(status_code=400,detail='올바른 조회 날짜를 선택하세요.') from None
    worker=getattr(app.state,'paper_worker',None)
    return (worker or PaperWorker()).entry_report(date,limit=None)


@app.get('/api/paper/trades')
async def paper_trades(date: str | None = Query(default=None,pattern=r'^\d{8}$')):
    if date:
        try:datetime.strptime(date,'%Y%m%d')
        except ValueError:raise HTTPException(status_code=400,detail='올바른 거래 날짜를 선택하세요.') from None
    worker=getattr(app.state,'paper_worker',None)
    return (worker or PaperWorker()).trade_report(date)


@app.websocket('/api/paper/stream')
async def paper_status_stream(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.send_json(await paper_status())
            await asyncio.sleep(1)
    except (WebSocketDisconnect,RuntimeError):pass


@app.get("/api/health")
def health() -> dict[str, object]:
    dates = service.list_option_dates()
    refresh_path = (
        strategy_analysis_service.output_dir
        / "refresh_all_backtests_summary.json"
    )
    refresh: dict[str, object] = {}
    if refresh_path.exists():
        try:
            refresh = json.loads(refresh_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            refresh = {}
    raw_max_date = dates[-1] if dates else None
    refreshed_raw_max_date = refresh.get("raw_max_date")
    return {
        "status": "ok",
        "rowdataDirectory": str(service.rowdata_dir),
        "optionFileCount": len(dates),
        "optionMinDate": dates[0] if dates else None,
        "optionMaxDate": raw_max_date,
        "volatilityFile": str(service.volatility_path),
        "volatilityFileFound": service.volatility_path.exists(),
        "strategyRefreshCurrent": (
            raw_max_date is not None
            and refreshed_raw_max_date == raw_max_date
        ),
        "strategyRefreshRawMaxDate": refreshed_raw_max_date,
        "strategyLatestCompletedExpiry": refresh.get(
            "latest_completed_expiry"
        ),
    }


@app.get("/api/options/dates")
def option_dates() -> dict[str, object]:
    dates = service.list_option_dates()
    return {
        "dates": dates,
        "count": len(dates),
        "minDate": dates[0] if dates else None,
        "maxDate": dates[-1] if dates else None,
    }


@app.get("/api/options/contracts")
def option_contracts(
    date: str = Query(pattern=r"^\d{8}$"),
    session: Literal["day", "night"] = "day",
) -> dict[str, object]:
    try:
        contracts = service.list_contracts(date, session)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    return {
        "date": date,
        "session": session,
        "count": len(contracts),
        "contracts": contracts,
    }


@app.get("/api/options/bars")
def option_bars(
    date: str = Query(pattern=r"^\d{8}$"),
    code: str = Query(min_length=1, max_length=32),
    session: Literal["day", "night"] = "day",
    minute_grid: bool = False,
) -> dict[str, object]:
    try:
        bars = (
            service.option_bar_grid(date, code)
            if minute_grid and session == "day"
            else service.option_bars(date, code, session)
        )
        contracts = service.list_contracts(date, session)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    contract = next((item for item in contracts if item["code"] == code), None)
    return {
        "date": date,
        "session": session,
        "code": code,
        "contract": contract,
        "bars": bars,
    }


@app.get("/api/options/series-bars")
def option_series_bars(
    date: str = Query(pattern=r"^\d{8}$"),
    code: str = Query(min_length=1, max_length=32),
) -> dict[str, object]:
    try:
        return service.option_series_bars(date, code)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/volatility")
def volatility(
    start: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
) -> dict[str, object]:
    try:
        bars = service.volatility_bars()
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    if start is not None:
        bars = [item for item in bars if str(item["date"]) >= start]
    if end is not None:
        bars = [item for item in bars if str(item["date"]) <= end]

    return {
        "file": str(service.volatility_path),
        "count": len(bars),
        "bars": bars,
    }


@app.get("/api/market-context")
def market_context(
    date: str = Query(pattern=r"^\d{8}$"),
    minute: int = Query(default=930, ge=845, le=1520),
) -> dict[str, object]:
    try:
        return service.market_context(date, minute)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/multiple-charts/summary")
def multiple_charts_summary(
    band: Literal["low", "premium"] = "low",
) -> dict[str, object]:
    try:
        return multiple_charts_service.summary(band)
    except MultipleChartsDataError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/multiple-charts/contracts")
def multiple_charts_contracts(
    multiple_min: float = Query(alias="multipleMin", ge=1.0, le=1000.0),
    multiple_max: float | None = Query(
        default=None, alias="multipleMax", gt=1.0, le=1000.0
    ),
    multiple_max_inclusive: float | None = Query(
        default=None, alias="multipleMaxInclusive", ge=1.0, le=1000.0
    ),
    call_put: Literal["ALL", "CALL", "PUT"] = Query(
        default="ALL", alias="callPut"
    ),
    band: Literal["low", "premium"] = "low",
    year_from: str | None = Query(
        default=None, alias="yearFrom", pattern=r"^\d{4}$"
    ),
    year_to: str | None = Query(
        default=None, alias="yearTo", pattern=r"^\d{4}$"
    ),
    limit: int = Query(default=600, ge=1, le=2000),
) -> dict[str, object]:
    try:
        return multiple_charts_service.contracts(
            multiple_min,
            multiple_max_inclusive if multiple_max_inclusive is not None else multiple_max,
            call_put,
            band,
            year_from,
            year_to,
            limit,
            include_max=multiple_max_inclusive is not None,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except MultipleChartsDataError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/catalog")
def strategy_version_catalog() -> dict[str, object]:
    try:
        return strategy_analysis_service.strategy_version_catalog()
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/export")
def strategy_export(
    strategies: str = Query(min_length=1, max_length=1800),
    year: str | None = Query(default=None, pattern=r"^(ALL|\d{4})$"),
    start_date: str | None = Query(default=None, pattern=r"^\d{8}$"),
    end_date: str | None = Query(default=None, pattern=r"^\d{8}$"),
) -> Response:
    try:
        content = build_strategy_workbook(strategy_analysis_service, strategies.split(','), year, start_date, end_date)
        return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="halfcut_reverse_main.xlsx"', "Cache-Control": "no-store"})
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/comparison")
def strategy_version_comparison(
    strategies: str = Query(min_length=1, max_length=4096),
    year: str | None = Query(default=None, pattern=r"^(ALL|\d{4})$"),
) -> dict[str, object]:
    try:
        versions = [
            version.strip()
            for version in strategies.split(",")
            if version.strip()
        ]
        return strategy_analysis_service.strategy_version_comparison(versions, year=year)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/logic")
def strategy_version_logic(
    strategy: str = Query(min_length=1, max_length=32),
) -> dict[str, object]:
    try:
        return strategy_analysis_service.strategy_version_logic(strategy)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/version-detail")
def strategy_version_detail(
    strategy: str = Query(min_length=1, max_length=32),
    year: str | None = Query(default=None, max_length=8),
    start_date: str | None = Query(default=None, pattern=r"^\d{8}$"),
    end_date: str | None = Query(default=None, pattern=r"^\d{8}$"),
) -> dict[str, object]:
    try:
        return strategy_analysis_service.strategy_version_detail(
            strategy, year=year, start_date=start_date, end_date=end_date
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/seed-backtest")
def strategy_seed_backtest(
    strategy: str = Query(min_length=1, max_length=32),
    initial_cash: int = Query(
        alias="initialCash",
        ge=100_000,
        le=10_000_000_000,
    ),
) -> dict[str, object]:
    try:
        return strategy_analysis_service.strategy_seed_backtest(
            strategy,
            initial_cash,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/performance-metrics")
def strategy_performance_metrics(
    strategy: str = Query(min_length=1, max_length=32),
    risk_free_annual_pct: float = Query(
        default=0.0,
        alias="riskFreeAnnualPct",
        gt=-100.0,
        le=1000.0,
    ),
    target_annual_pct: float = Query(
        default=0.0,
        alias="targetAnnualPct",
        gt=-100.0,
        le=1000.0,
    ),
) -> dict[str, object]:
    try:
        return strategy_analysis_service.strategy_performance_metrics(
            strategy,
            risk_free_annual_pct,
            target_annual_pct,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/strategy-analysis/trade-records")
def strategy_trade_records(
    response: Response,
    strategy: str = Query(min_length=1, max_length=32),
    losses_only: bool = True,
) -> dict[str, object]:
    try:
        response.headers["Cache-Control"] = "no-store"
        return strategy_analysis_service.strategy_trade_records(
            strategy, losses_only
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DataNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
