"""Risk Manager — deterministic risk rules (NO LLM, pure math).

Has VETO POWER over any trade decision.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path

from core.deep_analysis import TradeDecision
from core.trade_journal import TradeJournal

import config

logger = logging.getLogger(__name__)


@dataclass
class RiskVerdict:
    approved: bool
    leverage: int
    position_size_usdt: float
    stop_loss: float
    veto_reasons: list[str]


class RiskManager:
    """Deterministic risk management — math, not hallucinations."""

    # Default brackets from config (confidence → max leverage)
    DEFAULT_BRACKETS: list[tuple[float, int]] = config.LEVERAGE_BRACKETS

    def __init__(self, journal: TradeJournal):
        self._journal = journal
        self._peak_balance: float = 0.0
        self._daily_loss_start: float = 0.0
        self._daily_loss_date: str = ""
        self._paused_until: datetime | None = None
        self._leverage_brackets: list[tuple[float, int]] = list(self.DEFAULT_BRACKETS)
        self._brackets_path = config.BASE_DIR / "leverage_brackets.json"
        self._load_brackets()

    def evaluate(self, decision: TradeDecision, balance: float, current_price: float, atr: float | None) -> RiskVerdict:
        """Evaluate a trade decision against all risk rules. Returns verdict."""
        veto_reasons: list[str] = []

        # --- Check if trading is paused ---
        if self._paused_until and datetime.now(timezone.utc) < self._paused_until:
            remaining = (self._paused_until - datetime.now(timezone.utc)).total_seconds() / 3600
            return RiskVerdict(
                approved=False, leverage=0, position_size_usdt=0, stop_loss=0,
                veto_reasons=[f"Trading paused for {remaining:.1f}h (daily loss limit)"],
            )

        # --- Confidence check ---
        if decision.confidence < config.MIN_CONFIDENCE:
            veto_reasons.append(f"Confidence {decision.confidence:.2f} < minimum {config.MIN_CONFIDENCE}")

        # --- NO_TRADE from LLM ---
        if decision.action == "NO_TRADE":
            return RiskVerdict(
                approved=False, leverage=0, position_size_usdt=0, stop_loss=0,
                veto_reasons=["LLM decided NO_TRADE"],
            )

        # --- Daily loss limit ---
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._daily_loss_date:
            self._daily_loss_start = balance
            self._daily_loss_date = today

        daily_loss_pct = (1 - balance / self._daily_loss_start) * 100 if self._daily_loss_start > 0 else 0
        if daily_loss_pct >= config.DAILY_LOSS_LIMIT_PCT:
            self._paused_until = datetime.now(timezone.utc) + timedelta(hours=24)
            veto_reasons.append(f"Daily loss {daily_loss_pct:.1f}% >= {config.DAILY_LOSS_LIMIT_PCT}% limit. Paused 24h.")

        # --- Total drawdown ---
        self._peak_balance = max(self._peak_balance, balance)
        drawdown_pct = (1 - balance / self._peak_balance) * 100 if self._peak_balance > 0 else 0
        if drawdown_pct >= config.TOTAL_DRAWDOWN_LIMIT_PCT:
            veto_reasons.append(f"Total drawdown {drawdown_pct:.1f}% >= {config.TOTAL_DRAWDOWN_LIMIT_PCT}% limit. FULL STOP.")

        # --- Max open positions ---
        open_trades = self._journal.get_open_trades()
        if len(open_trades) >= config.MAX_POSITIONS:
            veto_reasons.append(f"Max positions reached: {len(open_trades)}/{config.MAX_POSITIONS}")

        # --- Adaptive leverage ---
        leverage = self._calculate_leverage(decision.confidence)

        # --- Position size ---
        risk_pct = min(decision.position_size_pct, config.MAX_RISK_PER_TRADE_PCT)
        position_size = balance * (risk_pct / 100)

        # --- Exposure check ---
        total_exposure = sum(
            float(t.get("position_size_usdt", 0)) * float(t.get("leverage", 1))
            for t in open_trades
        )
        new_exposure = position_size * leverage
        max_exposure = balance * (config.MAX_EXPOSURE_PCT / 100)

        if total_exposure + new_exposure > max_exposure:
            # Reduce position to fit within exposure limit
            available = max_exposure - total_exposure
            if available <= 0:
                veto_reasons.append(f"Max exposure reached: ${total_exposure:.2f} / ${max_exposure:.2f}")
            else:
                position_size = available / leverage
                logger.warning("Position reduced to $%.2f to fit exposure limit", position_size)

        # --- Stop loss validation ---
        sl = decision.stop_loss
        if sl <= 0:
            # Calculate SL from ATR if not provided
            if atr and atr > 0:
                if decision.action == "LONG":
                    sl = current_price - (atr * config.STOP_LOSS_ATR_MULTIPLIER)
                else:
                    sl = current_price + (atr * config.STOP_LOSS_ATR_MULTIPLIER)
            else:
                veto_reasons.append("No stop loss and no ATR available")

        # --- SL must not be beyond liquidation ---
        if sl > 0 and leverage > 1:
            if decision.action == "LONG":
                liq_price = current_price * (1 - 1 / leverage)
                min_sl = liq_price * (1 + 1 / config.LIQUIDATION_BUFFER)
                if sl < min_sl:
                    sl = min_sl
                    logger.warning("SL adjusted up to $%.2f (liquidation buffer)", sl)
            else:
                liq_price = current_price * (1 + 1 / leverage)
                max_sl = liq_price * (1 - 1 / config.LIQUIDATION_BUFFER)
                if sl > max_sl:
                    sl = max_sl
                    logger.warning("SL adjusted down to $%.2f (liquidation buffer)", sl)

        # --- Risk/Reward check ---
        if decision.risk_reward_ratio < 2.0:
            veto_reasons.append(f"Risk/Reward {decision.risk_reward_ratio:.1f} < 2.0 minimum")

        # --- Minimum position size ---
        if position_size < 1.0:
            veto_reasons.append(f"Position size ${position_size:.2f} too small (min $1.00)")

        # --- Build verdict ---
        approved = len(veto_reasons) == 0

        if not approved:
            logger.warning("VETO: %s", "; ".join(veto_reasons))
        else:
            logger.info(
                "APPROVED: %s %dx, size=$%.2f, SL=$%.2f",
                decision.action, leverage, position_size, sl,
            )

        return RiskVerdict(
            approved=approved,
            leverage=leverage,
            position_size_usdt=round(position_size, 2),
            stop_loss=round(sl, 2),
            veto_reasons=veto_reasons,
        )

    def _calculate_leverage(self, confidence: float) -> int:
        """Adaptive leverage based on current (possibly adjusted) brackets."""
        for min_conf, max_lev in self._leverage_brackets:
            if confidence >= min_conf:
                return max_lev
        return 1

    # --- Dynamic Leverage Brackets ---

    def recalibrate_brackets(self) -> dict:
        """Recalibrate leverage brackets based on recent performance.

        - win rate < 55% → lower all brackets by 1 step
        - win rate > 70% → raise all brackets by 1 step
        - Otherwise keep current

        Returns report of changes made.
        """
        trades = self._journal.get_closed_trades(limit=50)
        if len(trades) < 10:
            return {"action": "skip", "reason": "Not enough trades", "count": len(trades)}

        wins = sum(1 for t in trades if (t.get("net_pnl_usdt") or 0) > 0)
        win_rate = wins / len(trades) * 100

        old_brackets = list(self._leverage_brackets)
        action = "unchanged"

        if win_rate < 55:
            # Lower by 1 step
            self._leverage_brackets = [
                (conf, max(1, lev - self._step_size(lev, "down")))
                for conf, lev in self._leverage_brackets
            ]
            action = "lowered"
        elif win_rate > 70:
            # Raise by 1 step (capped at defaults)
            default_map = {conf: lev for conf, lev in self.DEFAULT_BRACKETS}
            self._leverage_brackets = [
                (conf, min(default_map.get(conf, lev), lev + self._step_size(lev, "up")))
                for conf, lev in self._leverage_brackets
            ]
            action = "raised"

        self._save_brackets()

        report = {
            "action": action,
            "win_rate": round(win_rate, 1),
            "trades_analyzed": len(trades),
            "old_brackets": old_brackets,
            "new_brackets": list(self._leverage_brackets),
        }

        if action != "unchanged":
            logger.info("Leverage brackets %s: %s → %s (WR=%.1f%%)",
                        action, old_brackets, self._leverage_brackets, win_rate)
        else:
            logger.info("Leverage brackets unchanged (WR=%.1f%%)", win_rate)

        return report

    @staticmethod
    def _step_size(current_lev: int, direction: str) -> int:
        """Step size based on current level: 10→7→5→3→2→1."""
        steps_down = {10: 3, 7: 2, 5: 2, 3: 1, 2: 1, 1: 0}
        steps_up = {1: 1, 2: 1, 3: 2, 5: 2, 7: 3}
        if direction == "down":
            return steps_down.get(current_lev, 1)
        return steps_up.get(current_lev, 1)

    def _load_brackets(self):
        """Load saved brackets from disk."""
        try:
            if self._brackets_path.exists():
                data = json.loads(self._brackets_path.read_text())
                self._leverage_brackets = [(b[0], b[1]) for b in data["brackets"]]
                logger.info("Loaded leverage brackets: %s", self._leverage_brackets)
        except Exception as e:
            logger.warning("Failed to load brackets, using defaults: %s", e)
            self._leverage_brackets = list(self.DEFAULT_BRACKETS)

    def _save_brackets(self):
        """Persist current brackets to disk."""
        try:
            self._brackets_path.write_text(json.dumps({
                "brackets": self._leverage_brackets,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }, indent=2))
        except Exception as e:
            logger.error("Failed to save brackets: %s", e)

    @property
    def leverage_brackets(self) -> list[tuple[float, int]]:
        return list(self._leverage_brackets)

    def reset_daily(self):
        """Reset daily counters (called at midnight UTC)."""
        self._daily_loss_date = ""
        self._paused_until = None

    def force_stop(self):
        """Emergency stop — block all trading."""
        self._paused_until = datetime.now(timezone.utc) + timedelta(days=365)
        logger.critical("EMERGENCY STOP activated")

    def resume(self):
        """Resume trading after stop."""
        self._paused_until = None
        logger.info("Trading resumed")
