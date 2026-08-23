"""Web Dashboard — FastAPI backend with API endpoints.

Serves the dashboard and provides JSON API for data + trading control.
"""

import json
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config
from core.trade_journal import TradeJournal

logger = logging.getLogger(__name__)

app = FastAPI(title="PROJECT ALPHA", docs_url=None, redoc_url=None)

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Shared references — set by main.py
_journal: TradeJournal | None = None
_engine = None
_orchestrator = None  # Orchestrator reference for start/stop


def setup(journal: TradeJournal, engine=None, orchestrator=None):
    global _journal, _engine, _orchestrator
    _journal = journal
    _engine = engine
    _orchestrator = orchestrator


def _get_journal() -> TradeJournal:
    if _journal is None:
        return TradeJournal()
    return _journal


# --- Pages ---

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return templates.TemplateResponse("dashboard.html", {"request": request})


# --- Trading Control API ---

@app.post("/api/start")
async def api_start():
    if not _orchestrator:
        return {"ok": False, "error": "Orchestrator not initialized"}
    if _orchestrator.is_running:
        return {"ok": False, "error": "Already running"}
    await _orchestrator.start_trading()
    return {"ok": True, "status": "started"}


@app.post("/api/stop")
async def api_stop():
    if not _orchestrator:
        return {"ok": False, "error": "Orchestrator not initialized"}
    if not _orchestrator.is_running:
        return {"ok": False, "error": "Not running"}
    await _orchestrator.stop_trading()
    return {"ok": True, "status": "stopped"}


# --- Data API ---

@app.get("/api/status")
async def api_status():
    j = _get_journal()

    balance = 0.0
    positions = []
    try:
        if _engine:
            balance = _engine.get_balance()
            positions = _engine.get_positions()
    except Exception:
        pass

    stats = j.get_stats()
    open_trades = j.get_open_trades()

    return {
        "balance": balance,
        "open_positions": len(positions),
        "open_trades": len(open_trades),
        "total_trades": stats.get("total_trades") or 0,
        "win_rate": round(stats.get("win_rate") or 0, 1),
        "total_pnl": round(stats.get("total_pnl") or 0, 2),
        "best_trade": round(stats.get("best_trade") or 0, 2),
        "worst_trade": round(stats.get("worst_trade") or 0, 2),
        "testnet": config.BYBIT_TESTNET,
        "demo": config.BYBIT_DEMO,
        "provider": config.LLM_PROVIDER,
        "trading_active": _orchestrator.is_running if _orchestrator else False,
        "pairs": config.TRADING_PAIRS,
        "scan_interval": config.SCAN_INTERVAL_SEC,
        "scan_count": _orchestrator.scan_count if _orchestrator else 0,
        "last_scan_time": _orchestrator.last_scan_time if _orchestrator else None,
        "pre_filter_skips": _orchestrator.pre_filter_skips if _orchestrator else 0,
        "pre_filter_passes": _orchestrator.pre_filter_passes if _orchestrator else 0,
    }


@app.get("/api/activity")
async def api_activity():
    if not _orchestrator:
        return []
    return list(_orchestrator.activity)


@app.get("/api/trades")
async def api_trades(limit: int = 50):
    j = _get_journal()
    trades = j.get_recent_trades(limit=limit)
    for t in trades:
        for field in ("llm_decision", "market_snapshot", "active_rules", "triggered_rules", "reflection", "tags"):
            if t.get(field) and isinstance(t[field], str):
                try:
                    t[field] = json.loads(t[field])
                except (json.JSONDecodeError, TypeError):
                    pass
    return trades


@app.get("/api/equity")
async def api_equity():
    j = _get_journal()
    return j.get_equity_curve()


@app.get("/api/rules")
async def api_rules():
    j = _get_journal()
    return j.get_active_rules()


@app.get("/api/stats")
async def api_stats():
    j = _get_journal()
    return {
        "overall": j.get_stats(),
        "by_pair": j.get_stats_by_pair(),
    }


@app.get("/api/stats/time")
async def api_stats_time():
    j = _get_journal()
    return j.get_time_stats()


@app.get("/api/export/csv")
async def api_export_csv():
    j = _get_journal()
    csv_data = j.export_csv()
    return JSONResponse(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=alpha_trades.csv"},
    )
