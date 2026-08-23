"""PROJECT ALPHA — Main Orchestrator.

Entry point for the AI trading system.
Starts the web dashboard. Trading loop starts only via Start button / API.
"""

import asyncio
import signal
import logging
import sys
import collections
from datetime import datetime, timezone, timedelta

import uvicorn
from aiogram import Bot

import config
from core.llm_client import LLMClient
from core.data_collector import DataCollector, MarketData
from core.context_builder import ContextBuilder
from core.quick_scan import QuickScanner
from core.deep_analysis import DeepAnalyzer
from core.risk_manager import RiskManager
from core.execution_engine import ExecutionEngine
from core.trade_journal import TradeJournal
from core.self_reflection import SelfReflection
from notifications import telegram_bot
from web.app import app as web_app, setup as web_setup

# --- Logging ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(config.BASE_DIR / "alpha.log"),
    ],
)
logger = logging.getLogger("alpha")


class Orchestrator:
    """Main trading loop — controlled via web dashboard."""

    def __init__(self):
        # Core components
        self.journal = TradeJournal()
        self.llm = LLMClient()
        self.data = DataCollector()
        self.context = ContextBuilder(self.journal)
        self.scanner = QuickScanner(self.llm, self.context)
        self.analyzer = DeepAnalyzer(self.llm, self.context)
        self.risk = RiskManager(self.journal)
        self.engine = ExecutionEngine(self.journal)
        self.reflection = SelfReflection(self.llm, self.context, self.journal)

        # Telegram
        self.bot: Bot | None = None
        self._running = False
        self._loop_task: asyncio.Task | None = None
        self._weekly_task: asyncio.Task | None = None
        self._backup_task: asyncio.Task | None = None

        # Activity log for dashboard (last 50 events)
        self.activity: collections.deque = collections.deque(maxlen=50)
        self.scan_count: int = 0
        self.last_scan_time: str | None = None

        # Pre-filter stats
        self.pre_filter_skips: int = 0
        self.pre_filter_passes: int = 0

    def _log_activity(self, event_type: str, pair: str, message: str, **extra):
        """Log an activity event visible on the dashboard."""
        entry = {
            "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
            "type": event_type,  # scan, setup, analysis, veto, trade, error
            "pair": pair,
            "message": message,
            **extra,
        }
        self.activity.appendleft(entry)
        self.last_scan_time = entry["time"]

    @property
    def is_running(self) -> bool:
        return self._running

    async def start_trading(self):
        """Start the trading loop (called from web dashboard)."""
        if self._running:
            logger.warning("Trading loop already running")
            return

        logger.info("=" * 60)
        logger.info("TRADING STARTED")
        logger.info("Provider: %s | Demo: %s", config.LLM_PROVIDER, config.BYBIT_DEMO)
        logger.info("Pairs: %s | Scan interval: %ds", config.TRADING_PAIRS, config.SCAN_INTERVAL_SEC)
        logger.info("=" * 60)

        # Init Telegram if configured
        if config.TELEGRAM_BOT_TOKEN and not self.bot:
            self.bot = Bot(token=config.TELEGRAM_BOT_TOKEN)
            telegram_bot.setup(self.bot, self.engine, self.journal, self.risk, self)
            dp = telegram_bot.create_dispatcher()
            asyncio.create_task(dp.start_polling(self.bot))

        if self.bot:
            await telegram_bot.notify(
                "<b>PROJECT ALPHA started</b>\n"
                f"Pairs: {', '.join(config.TRADING_PAIRS)}\n"
                f"Mode: {'DEMO' if config.BYBIT_DEMO else 'TESTNET' if config.BYBIT_TESTNET else 'LIVE'}"
            )

        self._running = True

        # Restore position monitoring state after restart
        self.engine.load_managed_positions()

        self._loop_task = asyncio.create_task(self._trading_loop())
        self._weekly_task = asyncio.create_task(self._weekly_calibration_loop())
        self._backup_task = asyncio.create_task(self._daily_backup_loop())

    async def stop_trading(self):
        """Stop the trading loop (called from web dashboard)."""
        if not self._running:
            logger.warning("Trading loop not running")
            return

        logger.info("Stopping trading loop...")
        self._running = False

        for task_attr in ("_loop_task", "_weekly_task", "_backup_task"):
            task = getattr(self, task_attr)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                setattr(self, task_attr, None)

        if self.bot:
            await telegram_bot.notify("<b>PROJECT ALPHA stopped</b>")

        logger.info("Trading loop stopped.")

    async def shutdown(self):
        """Full shutdown — stop trading + close connections."""
        await self.stop_trading()

        if self.bot:
            await self.bot.session.close()

        await self.data.close()
        self.journal.close()
        logger.info("Shutdown complete.")

    async def _weekly_calibration_loop(self):
        """Run weekly calibration every Sunday 00:00 UTC."""
        while self._running:
            try:
                # Calculate seconds until next Sunday 00:00 UTC
                now = datetime.now(timezone.utc)
                days_until_sunday = (6 - now.weekday()) % 7
                if days_until_sunday == 0 and now.hour > 0:
                    days_until_sunday = 7
                next_sunday = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=days_until_sunday)
                wait_seconds = (next_sunday - now).total_seconds()

                logger.info("Weekly calibration scheduled in %.1f hours", wait_seconds / 3600)
                await asyncio.sleep(wait_seconds)

                # Run calibration
                logger.info("Running weekly calibration...")
                self._log_activity("calibration", "ALL", "Running weekly calibration...")
                report = await self.reflection.weekly_calibration()

                # Recalibrate leverage brackets based on recent performance
                bracket_report = self.risk.recalibrate_brackets()

                summary = (
                    f"Win rate: {report['overall'].get('win_rate', 0):.1f}%\n"
                    f"Total P&L: ${report['overall'].get('total_pnl', 0):.2f}\n"
                    f"Active rules: {report['active_rules']}\n"
                    f"Deactivated: {len(report['deactivated_rules'])}"
                )

                bracket_action = bracket_report.get("action", "skip")
                if bracket_action != "skip":
                    bracket_line = (
                        f"Leverage brackets: {bracket_action} "
                        f"(WR={bracket_report.get('win_rate', 0):.1f}%)"
                    )
                    summary += f"\n{bracket_line}"
                    self._log_activity("calibration", "ALL",
                        f"Leverage brackets {bracket_action}: {bracket_report.get('old_brackets')} → {bracket_report.get('new_brackets')}")

                self._log_activity("calibration", "ALL", f"Weekly report: {summary}")

                if self.bot:
                    await telegram_bot.notify(
                        f"<b>WEEKLY CALIBRATION</b>\n{summary}"
                    )

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Weekly calibration error: %s", e, exc_info=True)
                await asyncio.sleep(3600)  # Retry in 1 hour

    async def _daily_backup_loop(self):
        """Backup journal to JSON every 24 hours at 01:00 UTC."""
        while self._running:
            try:
                now = datetime.now(timezone.utc)
                next_backup = now.replace(hour=1, minute=0, second=0, microsecond=0)
                if now.hour >= 1:
                    next_backup += timedelta(days=1)
                wait_seconds = (next_backup - now).total_seconds()

                logger.info("Next backup in %.1f hours", wait_seconds / 3600)
                await asyncio.sleep(wait_seconds)

                filepath = self.journal.backup(config.BACKUP_DIR)
                TradeJournal.cleanup_backups(config.BACKUP_DIR, keep=config.BACKUP_KEEP_DAYS)
                self._log_activity("backup", "ALL", f"Backup saved: {filepath.name}")

                if self.bot:
                    await telegram_bot.notify(f"<b>BACKUP</b>\nSaved: {filepath.name}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Backup error: %s", e, exc_info=True)
                await asyncio.sleep(3600)

    async def _trading_loop(self):
        """Main loop: collect data -> scan -> analyze -> risk -> execute."""
        while self._running:
            try:
                for pair in config.TRADING_PAIRS:
                    if not self._running:
                        break
                    await self._process_pair(pair)

                # Monitor open positions: partial closes, trailing stop
                await self._monitor_positions()

                # Check for fully closed positions -> trigger reflection
                await self._check_reflections()

                # Wait before next scan
                logger.info("Sleeping %ds until next scan...", config.SCAN_INTERVAL_SEC)
                await asyncio.sleep(config.SCAN_INTERVAL_SEC)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Loop error: %s", e, exc_info=True)
                await telegram_bot.notify_alert("Loop Error", str(e))
                await asyncio.sleep(30)

    def _pre_filter(self, data: MarketData) -> tuple[bool, list[str], int]:
        """Check technical signals before calling LLM.

        Returns (should_call_llm, fired_signals, total_checked).
        """
        signals: list[str] = []
        ind = data.indicators

        # 1. RSI extreme
        if ind.rsi_14 is not None:
            if ind.rsi_14 < 30:
                signals.append(f"RSI oversold ({ind.rsi_14:.1f})")
            elif ind.rsi_14 > 70:
                signals.append(f"RSI overbought ({ind.rsi_14:.1f})")

        # 2. MACD cross
        if ind.macd_cross in ("bullish_cross", "bearish_cross"):
            signals.append(f"MACD {ind.macd_cross}")

        # 3. Bollinger Band extreme
        if ind.bb_position in ("below_lower", "lower_band"):
            signals.append(f"BB {ind.bb_position}")
        elif ind.bb_position in ("above_upper", "upper_band"):
            signals.append(f"BB {ind.bb_position}")

        # 4. Volume spike
        if ind.volume_ratio is not None and ind.volume_ratio > 1.5:
            signals.append(f"Volume spike ({ind.volume_ratio:.1f}x)")

        # 5. Order book pressure
        imb = data.order_book.imbalance
        if imb > 0.60:
            signals.append(f"OB buy pressure ({imb:.2f})")
        elif imb < 0.40:
            signals.append(f"OB sell pressure ({imb:.2f})")

        # 6. Funding rate extreme
        fr = data.funding.funding_rate
        if fr is not None and abs(fr) > 0.01:
            signals.append(f"Funding extreme ({fr:.4f})")

        # 7. Fear & Greed extreme
        fgi = data.fear_greed_index
        if fgi is not None:
            if fgi < 25:
                signals.append(f"Extreme Fear ({fgi})")
            elif fgi > 75:
                signals.append(f"Extreme Greed ({fgi})")

        total_checked = 7
        should_call = len(signals) >= config.PRE_FILTER_MIN_SIGNALS
        return should_call, signals, total_checked

    async def _process_pair(self, pair: str):
        """Process a single trading pair through the full pipeline."""
        # 1. Collect data
        data = await self.data.collect(pair)
        if data.price <= 0:
            logger.warning("No price data for %s, skipping", pair)
            return

        # 1.5. Pre-filter — skip LLM if market is flat
        should_call, signals, total = self._pre_filter(data)
        n_signals = len(signals)

        if not should_call:
            self.pre_filter_skips += 1
            self._log_activity("filter", pair,
                f"Pre-filter: {n_signals}/{total} signals (skipped) — ${data.price:,.2f}",
                signals=signals, price=data.price)
            logger.info("Pre-filter SKIP %s: %d/%d signals %s",
                        pair, n_signals, total, signals)
            return

        self.pre_filter_passes += 1
        self._log_activity("filter", pair,
            f"Pre-filter: {n_signals}/{total} signals → calling LLM",
            signals=signals, price=data.price)
        logger.info("Pre-filter PASS %s: %d/%d signals %s",
                    pair, n_signals, total, signals)

        # 2. Quick scan
        self._log_activity("scan", pair, f"Scanning... price=${data.price:,.2f}")
        scan = await self.scanner.scan(data)
        self.scan_count += 1
        if not scan.setup:
            self._log_activity("scan", pair,
                f"No setup (conf={scan.confidence:.2f})",
                confidence=scan.confidence)
            return

        self._log_activity("setup", pair,
            f"SETUP: {scan.direction} conf={scan.confidence:.2f}",
            direction=scan.direction, confidence=scan.confidence)

        # 3. Deep analysis
        self._log_activity("analysis", pair, "Running deep analysis...")
        decision = await self.analyzer.analyze(data)
        if decision.action == "NO_TRADE":
            self._log_activity("analysis", pair,
                f"NO_TRADE (bull={decision.bullish_score:.2f} bear={decision.bearish_score:.2f})")
            logger.info("Deep analysis: NO_TRADE for %s", pair)
            return

        self._log_activity("analysis", pair,
            f"{decision.action} conf={decision.confidence:.2f} RR={decision.risk_reward_ratio:.1f}")

        # 4. Risk check
        balance = self.engine.get_balance()
        verdict = self.risk.evaluate(decision, balance, data.price, data.indicators.atr_14)

        if not verdict.approved:
            self._log_activity("veto", pair, f"VETO: {'; '.join(verdict.veto_reasons)}")
            logger.warning("VETO on %s: %s", pair, verdict.veto_reasons)
            await telegram_bot.notify_veto(pair, verdict.veto_reasons)
            return

        # 5. Execute
        result = await self.engine.execute(decision, verdict, data, balance)

        if result.success:
            self._log_activity("trade", pair,
                f"OPENED {decision.action} {verdict.leverage}x size=${verdict.position_size_usdt:.2f}")
            await telegram_bot.notify_trade_opened(
                trade_id=result.trade_id,
                pair=pair,
                direction=decision.action,
                leverage=verdict.leverage,
                entry=data.price,
                sl=verdict.stop_loss,
                tp=decision.take_profit_1,
                size=verdict.position_size_usdt,
                confidence=decision.confidence,
            )
        else:
            self._log_activity("error", pair, f"Execution failed: {result.message}")
            logger.error("Execution failed for %s: %s", pair, result.message)
            await telegram_bot.notify_alert("Execution Failed", f"{pair}: {result.message}")

    async def _monitor_positions(self):
        """Monitor open positions for TP hits, partial closes, trailing stop."""
        results = self.engine.monitor_positions()
        for r in results:
            self._log_activity("partial_close", r.pair,
                f"{r.exit_reason}: closed {r.close_pct:.0f}% @ ${r.exit_price:,.2f} "
                f"P&L=${r.pnl_usdt:+.2f}")
            if r.new_stop_loss is not None:
                sl_label = "breakeven" if r.exit_reason == "tp1_partial" else "trailing"
                self._log_activity("sl_update", r.pair,
                    f"SL → ${r.new_stop_loss:,.2f} ({sl_label})")
            if self.bot:
                sl_text = f"\nSL → ${r.new_stop_loss:,.2f}" if r.new_stop_loss else ""
                await telegram_bot.notify(
                    f"<b>{r.exit_reason.upper()}</b> {r.pair}\n"
                    f"Closed {r.close_pct:.0f}% @ ${r.exit_price:,.2f}\n"
                    f"P&L: ${r.pnl_usdt:+.2f}{sl_text}"
                )

    async def _check_reflections(self):
        """Check for fully closed positions, aggregate P&L, run reflection."""
        open_trades = self.journal.get_open_trades()
        positions = self.engine.get_positions()

        for trade in open_trades:
            trade_id = trade["trade_id"]
            symbol = trade["pair"].replace("/", "")

            still_open = any(
                p.get("symbol") == symbol and
                float(p.get("size", 0)) > 0
                for p in positions
            )

            if still_open:
                continue

            # Position fully closed on exchange
            logger.info("Position %s (%s) fully closed", trade_id, symbol)

            # Get exit price for the final portion from Bybit
            exit_price = 0.0
            closed_entries = self.engine.check_closed_positions()
            for c in closed_entries:
                if c.get("symbol") == symbol:
                    exit_price = float(c.get("avgExitPrice", 0))
                    break

            # Aggregate P&L: partial closes + remaining portion
            partials = self.journal.get_partial_closes(trade_id)
            partial_pnl = sum(p["pnl_usdt"] for p in partials)
            partial_qty = sum(p["qty"] for p in partials)

            total_qty = trade.get("qty") or 0
            if total_qty == 0 and trade.get("position_size_usdt") and trade.get("entry_price"):
                total_qty = trade["position_size_usdt"] / trade["entry_price"]

            remaining_qty = total_qty - partial_qty
            remaining_pnl = 0.0
            if remaining_qty > 0 and exit_price > 0:
                if trade["direction"] == "LONG":
                    remaining_pnl = (exit_price - trade["entry_price"]) * remaining_qty
                else:
                    remaining_pnl = (trade["entry_price"] - exit_price) * remaining_qty

            total_pnl = partial_pnl + remaining_pnl

            # Estimate fees (0.06% of notional)
            fees = abs(trade.get("position_size_usdt", 0) * trade.get("leverage", 1) * 0.0006)

            balance = self.engine.get_balance()

            # Determine exit reason
            if partials:
                has_tp2 = any(p["exit_reason"] == "tp2_partial" for p in partials)
                exit_reason = "trailing_stop" if has_tp2 else "sl_breakeven"
            else:
                exit_reason = "unknown"
                if exit_price > 0 and trade.get("stop_loss"):
                    sl = trade["stop_loss"]
                    if sl > 0 and abs(exit_price - sl) / exit_price < 0.005:
                        exit_reason = "sl_hit"

            self.journal.close_trade(
                trade_id=trade_id,
                exit_price=exit_price,
                pnl_usdt=total_pnl,
                fees_usdt=fees,
                balance_after=balance,
                exit_reason=exit_reason,
            )

            # Clean up position monitoring
            self.engine.unregister_position(trade_id)

            net_pnl = total_pnl - fees
            pnl_pct = (net_pnl / float(trade.get("position_size_usdt", 1))) * 100

            n_partials = len(partials)
            self._log_activity("trade_closed", trade["pair"],
                f"CLOSED {trade['direction']} @ ${exit_price:,.2f} "
                f"P&L=${net_pnl:+.2f} ({pnl_pct:+.1f}%) [{exit_reason}]"
                f"{f' ({n_partials} partials)' if n_partials else ''}")

            await telegram_bot.notify_trade_closed(
                trade_id=trade_id,
                pair=trade["pair"],
                direction=trade["direction"],
                pnl=net_pnl,
                pnl_pct=pnl_pct,
                exit_reason=exit_reason,
                balance=balance,
            )

            # Run reflection
            await self.reflection.reflect(trade_id)


# --- Global orchestrator instance ---
orchestrator = Orchestrator()


async def main():
    # Wire up web dashboard
    web_setup(orchestrator.journal, orchestrator.engine, orchestrator)

    logger.info("=" * 60)
    logger.info("PROJECT ALPHA — Web Dashboard starting")
    logger.info("Open http://localhost:%d to control the bot", config.WEB_PORT)
    logger.info("=" * 60)

    # Graceful shutdown on signals
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(orchestrator.shutdown()))

    # Start web server (trading starts only via button)
    server_config = uvicorn.Config(
        web_app,
        host=config.WEB_HOST,
        port=config.WEB_PORT,
        log_level="info",
    )
    server = uvicorn.Server(server_config)
    await server.serve()


if __name__ == "__main__":
    asyncio.run(main())
