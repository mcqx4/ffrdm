"""Context Builder — assembles market data into structured LLM prompts.

Two formats:
- compact: for quick scan (minimal tokens)
- full: for deep analysis (comprehensive)
"""

import json
import logging
from pathlib import Path

from core.data_collector import MarketData
from core.trade_journal import TradeJournal

import config

logger = logging.getLogger(__name__)

PROMPTS_DIR = config.PROMPTS_DIR


def _load_prompt(name: str) -> str:
    path = PROMPTS_DIR / name
    return path.read_text(encoding="utf-8")


class ContextBuilder:
    """Builds LLM prompts from market data, rules, and trade history."""

    def __init__(self, journal: TradeJournal):
        self._journal = journal

    def build_quick_scan(self, data: MarketData) -> tuple[str, str]:
        """Build system + user prompt for quick scan. Returns (system, user)."""
        system = _load_prompt("quick_scan.md")

        # Inject active rules into system prompt
        rules = self._journal.get_active_rules()
        if rules:
            rules_text = "\n".join(
                f"- {r['rule_id']}: IF {r['condition']} THEN {r['action']}"
                for r in rules
            )
            system += f"\n\n## Active Trading Rules (learned from experience)\n{rules_text}"

        user = self._format_compact(data)
        return system, user

    def build_deep_analysis(self, data: MarketData) -> tuple[str, str]:
        """Build system + user prompt for deep analysis. Returns (system, user)."""
        system = _load_prompt("deep_analysis.md")

        rules = self._journal.get_active_rules()
        if rules:
            rules_text = "\n".join(
                f"- {r['rule_id']}: IF {r['condition']} THEN {r['action']} (hits: {r['hit_count']}, success: {r['success_count']})"
                for r in rules
            )
            system += f"\n\n## Active Trading Rules\n{rules_text}"

        user = self._format_full(data)

        # Add recent trade history for context
        recent = self._journal.get_recent_trades(limit=5)
        if recent:
            trades_text = self._format_recent_trades(recent)
            user += f"\n\n## Recent Trades\n{trades_text}"

        return system, user

    def build_reflection(self, trade: dict, data: MarketData | None) -> tuple[str, str]:
        """Build system + user prompt for post-trade reflection. Returns (system, user)."""
        system = _load_prompt("reflection.md")

        user = f"""## Closed Trade Details
- Trade ID: {trade['trade_id']}
- Pair: {trade['pair']}
- Direction: {trade['direction']}
- Leverage: {trade['leverage']}x
- Entry: ${trade['entry_price']}
- Exit: ${trade['exit_price']}
- P&L: ${trade['net_pnl_usdt']:.2f} ({trade['pnl_pct']:.1f}%)
- Exit reason: {trade['exit_reason']}
- Balance before: ${trade['balance_before']:.2f}
- Balance after: ${trade['balance_after']:.2f}

## LLM Decision at Entry
{trade.get('llm_decision', '{}')}

## Market Snapshot at Entry
{trade.get('market_snapshot', '{}')}

## Active Rules at Time of Trade
{trade.get('active_rules', '[]')}
"""

        # Add overall stats for context
        stats = self._journal.get_stats()
        user += f"""
## Current Performance
- Total trades: {stats['total_trades']}
- Win rate: {stats['win_rate']:.1f}%
- Total P&L: ${stats['total_pnl']:.2f}
- Best trade: ${stats['best_trade']:.2f}
- Worst trade: ${stats['worst_trade']:.2f}
"""
        return system, user

    # --- Formatting ---

    def _format_compact(self, data: MarketData) -> str:
        """Compact format for quick scan — minimal tokens."""
        ind = data.indicators
        lines = [
            f"## {data.pair} | ${data.price:,.2f} | {data.timestamp}",
            "",
            f"RSI(14): {ind.rsi_14}",
            f"MACD: {ind.macd_cross} (hist: {ind.macd_hist})",
            f"BB: {ind.bb_position}",
            f"VWAP: {ind.vwap_relation} (${ind.vwap})",
            f"ATR(14): ${ind.atr_14}",
            f"Volume ratio: {ind.volume_ratio}x",
            f"EMA 20/50/200: ${ind.ema_20} / ${ind.ema_50} / ${ind.ema_200}",
            "",
            f"Order book imbalance: {data.order_book.imbalance:.2f} (>0.5 = buyers)",
            f"Funding rate: {data.funding.funding_rate}",
            f"OI change: {data.funding.oi_change_pct}%",
            f"Fear & Greed: {data.fear_greed_index}",
        ]

        if data.news:
            lines.append("")
            lines.append("Headlines:")
            for n in data.news[:3]:
                lines.append(f"  [{n.sentiment}] {n.title}")

        return "\n".join(lines)

    def _format_full(self, data: MarketData) -> str:
        """Full format for deep analysis — comprehensive."""
        ind = data.indicators
        sections = [self._format_compact(data)]

        # Add more detail
        sections.append(f"""
## Detailed Indicators
- RSI(14): {ind.rsi_14} {'(oversold <30)' if ind.rsi_14 and ind.rsi_14 < 30 else '(overbought >70)' if ind.rsi_14 and ind.rsi_14 > 70 else ''}
- MACD: value={ind.macd_value}, signal={ind.macd_signal}, histogram={ind.macd_hist}
- MACD Cross: {ind.macd_cross}
- BB Upper/Mid/Lower: ${ind.bb_upper} / ${ind.bb_middle} / ${ind.bb_lower}
- BB Position: {ind.bb_position}
- ATR(14): ${ind.atr_14} ({ind.atr_14 / data.price * 100:.2f}% of price)
- Volume: {ind.volume_ratio}x average

## Order Book
- Bid volume: {data.order_book.bid_volume:.2f}
- Ask volume: {data.order_book.ask_volume:.2f}
- Imbalance: {data.order_book.imbalance:.3f}
- Spread: {data.order_book.spread_pct:.4f}%

## Funding & OI
- Funding rate: {data.funding.funding_rate} ({'shorts pay longs' if data.funding.funding_rate and data.funding.funding_rate < 0 else 'longs pay shorts'})
- Open Interest: ${data.funding.open_interest:,.0f}
- OI Change: {data.funding.oi_change_pct}%

## Sentiment
- Fear & Greed Index: {data.fear_greed_index} ({'Extreme Fear' if data.fear_greed_index and data.fear_greed_index < 25 else 'Fear' if data.fear_greed_index and data.fear_greed_index < 40 else 'Neutral' if data.fear_greed_index and data.fear_greed_index < 60 else 'Greed' if data.fear_greed_index and data.fear_greed_index < 75 else 'Extreme Greed'})
""")

        if data.news:
            sections.append("## News")
            for n in data.news:
                sections.append(f"- [{n.sentiment}] {n.title} ({n.source}, {n.published_at})")

        return "\n".join(sections)

    def _format_recent_trades(self, trades: list[dict]) -> str:
        lines = []
        for t in trades:
            pnl = t.get("net_pnl_usdt", 0) or 0
            emoji = "+" if pnl > 0 else ""
            lines.append(
                f"- {t['pair']} {t['direction']} {t['leverage']}x | "
                f"${t['entry_price']} → ${t['exit_price']} | "
                f"{emoji}${pnl:.2f} | {t['exit_reason']}"
            )
        return "\n".join(lines)
