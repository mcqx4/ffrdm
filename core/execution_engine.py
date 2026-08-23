"""Execution Engine — places orders on Bybit and monitors positions.

Handles order placement, partial closes, trailing stop, and trade journaling.
"""

import json
import logging
from dataclasses import dataclass

from pybit.unified_trading import HTTP as BybitHTTP

from core.deep_analysis import TradeDecision
from core.risk_manager import RiskVerdict
from core.trade_journal import TradeJournal, Trade, LLMDecision, MarketSnapshot
from core.data_collector import MarketData

import config

logger = logging.getLogger(__name__)


@dataclass
class OrderResult:
    success: bool
    order_id: str | None
    trade_id: str | None
    message: str


@dataclass
class PositionState:
    """Tracks partial close and trailing stop state for an open position."""
    trade_id: str
    pair: str
    symbol: str
    side: str        # "Buy" or "Sell"
    direction: str   # "LONG" or "SHORT"
    entry_price: float
    total_qty: float
    remaining_qty: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float | None
    atr: float
    tp1_hit: bool = False
    tp2_hit: bool = False
    trailing_active: bool = False
    trailing_stop: float = 0.0


@dataclass
class PartialCloseResult:
    """Result of a partial position close."""
    trade_id: str
    pair: str
    exit_reason: str   # tp1_partial, tp2_partial
    close_pct: float   # 40.0
    qty: float
    exit_price: float
    pnl_usdt: float
    new_stop_loss: float | None = None


class ExecutionEngine:
    """Handles order execution and position management on Bybit."""

    def __init__(self, journal: TradeJournal):
        self._bybit = BybitHTTP(
            testnet=config.BYBIT_TESTNET,
            api_key=config.BYBIT_API_KEY,
            api_secret=config.BYBIT_API_SECRET,
            demo=config.BYBIT_DEMO,
            recv_window=10000,
        )
        self._journal = journal
        self._positions: dict[str, PositionState] = {}  # trade_id → state

    # --- Order Execution ---

    async def execute(
        self,
        decision: TradeDecision,
        verdict: RiskVerdict,
        data: MarketData,
        balance: float,
    ) -> OrderResult:
        """Execute a trade: set leverage, place order with SL only, register for monitoring."""
        symbol = data.pair.replace("/", "")
        side = "Buy" if decision.action == "LONG" else "Sell"

        try:
            # 1. Set leverage
            self._bybit.set_leverage(
                category="linear",
                symbol=symbol,
                buyLeverage=str(verdict.leverage),
                sellLeverage=str(verdict.leverage),
            )

            # 2. Calculate quantity (contracts)
            qty = self._calculate_qty(verdict.position_size_usdt, data.price, symbol)
            if qty <= 0:
                return OrderResult(False, None, None, "Quantity too small")

            # 3. Place market order with SL only (TP exits managed by position monitor)
            order_resp = self._bybit.place_order(
                category="linear",
                symbol=symbol,
                side=side,
                orderType="Market",
                qty=str(qty),
                stopLoss=str(round(verdict.stop_loss, 2)),
                slOrderType="Market",
            )

            order_id = order_resp.get("result", {}).get("orderId", "")
            if not order_id:
                return OrderResult(False, None, None, f"Order failed: {order_resp}")

            # 4. Record in journal
            trade = Trade(
                pair=data.pair,
                direction=decision.action,
                leverage=verdict.leverage,
                entry_price=data.price,
                stop_loss=verdict.stop_loss,
                take_profit_1=decision.take_profit_1,
                take_profit_2=decision.take_profit_2,
                position_size_usdt=verdict.position_size_usdt,
                qty=qty,
                balance_before=balance,
                llm_model=decision.raw_response.model if decision.raw_response else "",
                llm_decision=LLMDecision(
                    confidence=decision.confidence,
                    bullish_score=decision.bullish_score,
                    bearish_score=decision.bearish_score,
                    reasoning=decision.reasoning,
                    raw_response=decision.raw_response.content if decision.raw_response else "",
                ),
                market_snapshot=MarketSnapshot(
                    rsi_14=data.indicators.rsi_14,
                    macd_signal=data.indicators.macd_cross,
                    bb_position=data.indicators.bb_position,
                    vwap_relation=data.indicators.vwap_relation,
                    atr_14=data.indicators.atr_14,
                    volume_ratio=data.indicators.volume_ratio,
                    funding_rate=data.funding.funding_rate,
                    open_interest_change_pct=data.funding.oi_change_pct,
                    fear_greed_index=data.fear_greed_index,
                    order_book_imbalance=data.order_book.imbalance,
                ),
                active_rules=[r["rule_id"] for r in self._journal.get_active_rules()],
                tags=decision.tags,
            )

            trade_id = self._journal.open_trade(trade)

            # 5. Register position for partial close / trailing stop monitoring
            self._positions[trade_id] = PositionState(
                trade_id=trade_id,
                pair=data.pair,
                symbol=symbol,
                side=side,
                direction=decision.action,
                entry_price=data.price,
                total_qty=qty,
                remaining_qty=qty,
                stop_loss=verdict.stop_loss,
                take_profit_1=decision.take_profit_1,
                take_profit_2=decision.take_profit_2,
                atr=data.indicators.atr_14 or 0,
            )

            logger.info(
                "ORDER EXECUTED: %s %s %s %dx qty=%s SL=$%.2f TP1=$%.2f TP2=%s",
                trade_id, decision.action, data.pair, verdict.leverage,
                qty, verdict.stop_loss, decision.take_profit_1,
                f"${decision.take_profit_2:.2f}" if decision.take_profit_2 else "none",
            )

            return OrderResult(True, order_id, trade_id, "Order placed successfully")

        except Exception as e:
            logger.error("Order execution failed: %s", e)
            return OrderResult(False, None, None, str(e))

    # --- Position Monitoring ---

    def monitor_positions(self) -> list[PartialCloseResult]:
        """Check managed positions for TP hits and update trailing stops.

        Called every scan cycle from the trading loop.
        Returns list of partial close actions taken.
        """
        if not self._positions:
            return []

        results = []
        positions = self.get_positions()

        for trade_id, state in list(self._positions.items()):
            bybit_pos = self._find_bybit_position(positions, state.symbol)

            if not bybit_pos:
                # Position gone (SL hit or closed externally)
                logger.info("Position %s no longer on exchange, removing from monitor", trade_id)
                del self._positions[trade_id]
                continue

            current_price = float(bybit_pos.get("markPrice", 0))
            if current_price <= 0:
                continue

            try:
                # Check TP1
                if not state.tp1_hit:
                    if self._tp_reached(state.direction, current_price, state.take_profit_1):
                        result = self._execute_partial_close(state, current_price, 0.40, "tp1_partial")
                        if result:
                            state.tp1_hit = True
                            # Move SL to breakeven
                            self._set_trading_stop(state.symbol, state.entry_price)
                            state.stop_loss = state.entry_price
                            result.new_stop_loss = state.entry_price
                            results.append(result)
                            logger.info("TP1 hit %s: closed 40%%, SL → breakeven $%.2f",
                                        trade_id, state.entry_price)

                # Check TP2
                elif not state.tp2_hit and state.take_profit_2:
                    if self._tp_reached(state.direction, current_price, state.take_profit_2):
                        result = self._execute_partial_close(state, current_price, 0.40, "tp2_partial")
                        if result:
                            state.tp2_hit = True
                            # Activate trailing stop
                            state.trailing_active = True
                            trailing = self._calc_trailing_stop(state.direction, current_price, state.atr)
                            self._set_trading_stop(state.symbol, trailing)
                            state.trailing_stop = trailing
                            state.stop_loss = trailing
                            result.new_stop_loss = trailing
                            results.append(result)
                            logger.info("TP2 hit %s: closed 40%%, trailing → $%.2f",
                                        trade_id, trailing)

                # Update trailing stop
                elif state.trailing_active:
                    new_trailing = self._calc_trailing_stop(state.direction, current_price, state.atr)
                    if self._trailing_improved(state.direction, new_trailing, state.trailing_stop):
                        self._set_trading_stop(state.symbol, new_trailing)
                        state.trailing_stop = new_trailing
                        state.stop_loss = new_trailing
                        logger.debug("Trailing updated %s → $%.2f", trade_id, new_trailing)

            except Exception as e:
                logger.error("Position monitor error for %s: %s", trade_id, e)

        return results

    def load_managed_positions(self):
        """Reconstruct position states from journal after bot restart."""
        open_trades = self._journal.get_open_trades()
        positions = self.get_positions()

        for trade in open_trades:
            trade_id = trade["trade_id"]
            symbol = trade["pair"].replace("/", "")

            bybit_pos = self._find_bybit_position(positions, symbol)
            if not bybit_pos:
                continue  # Position closed, _check_reflections will handle it

            remaining_qty = float(bybit_pos.get("size", 0))
            if remaining_qty <= 0:
                continue

            # Get partial closes to determine state
            partials = self._journal.get_partial_closes(trade_id)
            tp1_hit = any(p["exit_reason"] == "tp1_partial" for p in partials)
            tp2_hit = any(p["exit_reason"] == "tp2_partial" for p in partials)

            # Reconstruct total qty
            closed_qty = sum(p["qty"] for p in partials)
            total_qty = remaining_qty + closed_qty

            # Get ATR from market snapshot
            snapshot = trade.get("market_snapshot", "{}")
            if isinstance(snapshot, str):
                try:
                    snapshot = json.loads(snapshot)
                except (json.JSONDecodeError, TypeError):
                    snapshot = {}
            atr = snapshot.get("atr_14") or 0

            state = PositionState(
                trade_id=trade_id,
                pair=trade["pair"],
                symbol=symbol,
                side="Buy" if trade["direction"] == "LONG" else "Sell",
                direction=trade["direction"],
                entry_price=trade["entry_price"],
                total_qty=total_qty,
                remaining_qty=remaining_qty,
                stop_loss=float(bybit_pos.get("stopLoss", 0)) or trade["stop_loss"],
                take_profit_1=trade["take_profit_1"],
                take_profit_2=trade.get("take_profit_2"),
                atr=atr,
                tp1_hit=tp1_hit,
                tp2_hit=tp2_hit,
                trailing_active=tp2_hit,
                trailing_stop=float(bybit_pos.get("stopLoss", 0)) if tp2_hit else 0,
            )

            self._positions[trade_id] = state
            logger.info("Restored position %s: tp1=%s tp2=%s remaining=%.6f",
                        trade_id, tp1_hit, tp2_hit, remaining_qty)

    # --- Partial Close Helpers ---

    def _execute_partial_close(
        self, state: PositionState, current_price: float,
        fraction: float, exit_reason: str,
    ) -> PartialCloseResult | None:
        """Close a fraction of the position via reduce-only counter order."""
        close_qty = round(state.total_qty * fraction, self._qty_decimals(state.symbol))

        if close_qty < self._min_qty(state.symbol):
            logger.warning("Partial close qty too small (%.6f), skipping", close_qty)
            return None

        # Don't close more than remaining
        close_qty = min(close_qty, state.remaining_qty)

        close_side = "Sell" if state.side == "Buy" else "Buy"

        try:
            self._bybit.place_order(
                category="linear",
                symbol=state.symbol,
                side=close_side,
                orderType="Market",
                qty=str(close_qty),
                reduceOnly=True,
            )
        except Exception as e:
            logger.error("Partial close order failed for %s: %s", state.trade_id, e)
            return None

        state.remaining_qty = round(state.remaining_qty - close_qty, self._qty_decimals(state.symbol))

        # Calculate P&L for this portion
        if state.direction == "LONG":
            pnl = (current_price - state.entry_price) * close_qty
        else:
            pnl = (state.entry_price - current_price) * close_qty

        # Record in journal
        self._journal.record_partial_close(
            trade_id=state.trade_id,
            close_pct=fraction * 100,
            qty=close_qty,
            exit_price=current_price,
            pnl_usdt=round(pnl, 4),
            exit_reason=exit_reason,
        )

        return PartialCloseResult(
            trade_id=state.trade_id,
            pair=state.pair,
            exit_reason=exit_reason,
            close_pct=fraction * 100,
            qty=close_qty,
            exit_price=current_price,
            pnl_usdt=round(pnl, 4),
        )

    def _set_trading_stop(self, symbol: str, stop_loss: float):
        """Modify stop loss on existing position."""
        try:
            self._bybit.set_trading_stop(
                category="linear",
                symbol=symbol,
                stopLoss=str(round(stop_loss, 2)),
                slTriggerBy="MarkPrice",
                positionIdx=0,
            )
        except Exception as e:
            logger.error("Failed to set trading stop for %s: %s", symbol, e)
            raise

    @staticmethod
    def _tp_reached(direction: str, current_price: float, tp_price: float) -> bool:
        if direction == "LONG":
            return current_price >= tp_price
        return current_price <= tp_price

    @staticmethod
    def _calc_trailing_stop(direction: str, current_price: float, atr: float) -> float:
        """Calculate trailing stop at 1x ATR from current price."""
        if direction == "LONG":
            return round(current_price - atr, 2)
        return round(current_price + atr, 2)

    @staticmethod
    def _trailing_improved(direction: str, new_stop: float, old_stop: float) -> bool:
        """Only move trailing stop in the direction of profit."""
        if direction == "LONG":
            return new_stop > old_stop
        return new_stop < old_stop

    def _find_bybit_position(self, positions: list[dict], symbol: str) -> dict | None:
        for p in positions:
            if p.get("symbol") == symbol and float(p.get("size", 0)) > 0:
                return p
        return None

    def unregister_position(self, trade_id: str):
        """Remove position from monitoring (after full close)."""
        self._positions.pop(trade_id, None)

    # --- Balance & Positions ---

    def get_balance(self) -> float:
        """Get current USDT balance from Bybit."""
        try:
            resp = self._bybit.get_wallet_balance(accountType="UNIFIED", coin="USDT")
            coins = resp.get("result", {}).get("list", [{}])[0].get("coin", [])
            for c in coins:
                if c.get("coin") == "USDT":
                    return float(c.get("walletBalance", 0))
            return 0.0
        except Exception as e:
            logger.error("Failed to get balance: %s", e)
            return 0.0

    def get_positions(self) -> list[dict]:
        """Get current open positions from Bybit."""
        try:
            resp = self._bybit.get_positions(category="linear", settleCoin="USDT")
            positions = resp.get("result", {}).get("list", [])
            return [
                p for p in positions
                if float(p.get("size", 0)) > 0
            ]
        except Exception as e:
            logger.error("Failed to get positions: %s", e)
            return []

    def check_closed_positions(self) -> list[dict]:
        """Check for recently closed positions (for reflection trigger)."""
        try:
            resp = self._bybit.get_closed_pnl(category="linear", limit=10)
            return resp.get("result", {}).get("list", [])
        except Exception as e:
            logger.error("Failed to get closed PnL: %s", e)
            return []

    # --- Helpers ---

    def _calculate_qty(self, size_usdt: float, price: float, symbol: str) -> float:
        """Calculate order quantity based on USDT amount and price."""
        if price <= 0:
            return 0.0
        raw_qty = size_usdt / price
        return round(raw_qty, self._qty_decimals(symbol))

    @staticmethod
    def _qty_decimals(symbol: str) -> int:
        if "BTC" in symbol:
            return 3  # BTC: 0.001 min
        elif "ETH" in symbol:
            return 2  # ETH: 0.01 min
        return 1      # Others: 0.1 min

    @staticmethod
    def _min_qty(symbol: str) -> float:
        if "BTC" in symbol:
            return 0.001
        elif "ETH" in symbol:
            return 0.01
        return 0.1
