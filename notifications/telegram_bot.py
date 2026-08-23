"""Telegram Bot — monitoring, alerts, and commands.

Commands: /status, /balance, /trades, /rules, /stop, /resume, /export, /stats
"""

import logging
import asyncio
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, Router
from aiogram.types import Message
from aiogram.filters import Command

import config

logger = logging.getLogger(__name__)
router = Router()

# These will be set by the orchestrator after init
_bot: Bot | None = None
_engine = None  # ExecutionEngine
_journal = None  # TradeJournal
_risk = None     # RiskManager
_orchestrator = None


def setup(bot: Bot, engine, journal, risk_manager, orchestrator=None):
    """Inject dependencies from orchestrator."""
    global _bot, _engine, _journal, _risk, _orchestrator
    _bot = bot
    _engine = engine
    _journal = journal
    _risk = risk_manager
    _orchestrator = orchestrator


async def notify(text: str):
    """Send notification to the configured chat."""
    if _bot and config.TELEGRAM_CHAT_ID:
        try:
            await _bot.send_message(
                chat_id=config.TELEGRAM_CHAT_ID,
                text=text,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error("Telegram send failed: %s", e)


async def notify_trade_opened(trade_id: str, pair: str, direction: str, leverage: int,
                               entry: float, sl: float, tp: float, size: float, confidence: float):
    text = (
        f"<b>NEW TRADE</b>\n"
        f"ID: <code>{trade_id}</code>\n"
        f"{'🟢' if direction == 'LONG' else '🔴'} {direction} {pair} {leverage}x\n"
        f"Entry: ${entry:,.2f}\n"
        f"SL: ${sl:,.2f} | TP: ${tp:,.2f}\n"
        f"Size: ${size:.2f} | Conf: {confidence:.0%}"
    )
    await notify(text)


async def notify_trade_closed(trade_id: str, pair: str, direction: str,
                               pnl: float, pnl_pct: float, exit_reason: str, balance: float):
    emoji = "✅" if pnl > 0 else "❌"
    text = (
        f"<b>TRADE CLOSED</b> {emoji}\n"
        f"ID: <code>{trade_id}</code>\n"
        f"{direction} {pair}\n"
        f"P&L: <b>${pnl:+.2f} ({pnl_pct:+.1f}%)</b>\n"
        f"Reason: {exit_reason}\n"
        f"Balance: ${balance:.2f}"
    )
    await notify(text)


async def notify_veto(pair: str, reasons: list[str]):
    text = (
        f"<b>VETO</b> ⛔\n"
        f"{pair}\n"
        f"Reasons:\n" + "\n".join(f"• {r}" for r in reasons)
    )
    await notify(text)


async def notify_alert(title: str, message: str):
    await notify(f"<b>⚠️ {title}</b>\n{message}")


# --- Commands ---

@router.message(Command("status"))
async def cmd_status(msg: Message):
    balance = _engine.get_balance() if _engine else 0
    positions = _engine.get_positions() if _engine else []
    stats = _journal.get_stats() if _journal else {}

    text = (
        f"<b>📊 Status</b>\n"
        f"Balance: ${balance:.2f}\n"
        f"Open positions: {len(positions)}\n"
        f"Total trades: {stats.get('total_trades', 0)}\n"
        f"Win rate: {stats.get('win_rate', 0):.1f}%\n"
        f"Total P&L: ${stats.get('total_pnl', 0):.2f}\n"
        f"Time: {datetime.now(timezone.utc).strftime('%H:%M UTC')}"
    )
    await msg.answer(text, parse_mode="HTML")


@router.message(Command("balance"))
async def cmd_balance(msg: Message):
    balance = _engine.get_balance() if _engine else 0
    await msg.answer(f"💰 Balance: <b>${balance:.2f}</b>", parse_mode="HTML")


@router.message(Command("trades"))
async def cmd_trades(msg: Message):
    trades = _journal.get_recent_trades(limit=10) if _journal else []
    if not trades:
        await msg.answer("No trades yet.")
        return

    lines = ["<b>📋 Recent Trades</b>\n"]
    for t in trades:
        pnl = t.get("net_pnl_usdt", 0) or 0
        emoji = "✅" if pnl > 0 else "❌" if pnl < 0 else "⏳"
        status = t.get("status", "open")
        lines.append(
            f"{emoji} {t['pair']} {t['direction']} {t['leverage']}x | "
            f"${pnl:+.2f} | {status}"
        )
    await msg.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("rules"))
async def cmd_rules(msg: Message):
    rules = _journal.get_active_rules() if _journal else []
    if not rules:
        await msg.answer("No active rules.")
        return

    lines = ["<b>📐 Active Rules</b>\n"]
    for r in rules:
        rate = f"{r['success_count']}/{r['hit_count']}" if r['hit_count'] > 0 else "new"
        lines.append(f"• <code>{r['rule_id']}</code> ({rate})\n  {r['condition'][:60]}")
    await msg.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("stats"))
async def cmd_stats(msg: Message):
    stats = _journal.get_stats() if _journal else {}
    by_pair = _journal.get_stats_by_pair() if _journal else []

    text = f"""<b>📈 Statistics</b>

Total trades: {stats.get('total_trades', 0)}
Win rate: {stats.get('win_rate', 0):.1f}%
Total P&L: ${stats.get('total_pnl', 0):.2f}
Avg P&L: ${stats.get('avg_pnl', 0):.2f}
Best: ${stats.get('best_trade', 0):.2f}
Worst: ${stats.get('worst_trade', 0):.2f}
Fees: ${stats.get('total_fees', 0):.2f}
"""

    if by_pair:
        text += "\n<b>By Pair:</b>\n"
        for p in by_pair:
            text += f"  {p['pair']}: {p['trades']} trades, ${p['total_pnl']:.2f}\n"

    await msg.answer(text, parse_mode="HTML")


@router.message(Command("stop"))
async def cmd_stop(msg: Message):
    if _risk:
        _risk.force_stop()
        await msg.answer("⛔ Trading STOPPED. Use /resume to restart.")
    else:
        await msg.answer("Risk manager not available.")


@router.message(Command("resume"))
async def cmd_resume(msg: Message):
    if _risk:
        _risk.resume()
        await msg.answer("✅ Trading RESUMED.")
    else:
        await msg.answer("Risk manager not available.")


@router.message(Command("export"))
async def cmd_export(msg: Message):
    if not _journal:
        await msg.answer("Journal not available.")
        return

    csv_data = _journal.export_csv()
    if not csv_data:
        await msg.answer("No trades to export.")
        return

    from aiogram.types import BufferedInputFile
    file = BufferedInputFile(csv_data.encode(), filename="trades_export.csv")
    await msg.answer_document(file, caption="📎 Trade Journal Export")


def create_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.include_router(router)
    return dp
