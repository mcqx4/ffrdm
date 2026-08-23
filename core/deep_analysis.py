"""Deep Analysis — thorough trade analysis when a setup is detected.

Uses full thinking mode for Devil's Advocate analysis:
bullish case vs bearish case → concrete trade plan.
"""

import json
import logging
from dataclasses import dataclass, field

from core.llm_client import LLMClient, LLMResponse, parse_json_response
from core.data_collector import MarketData
from core.context_builder import ContextBuilder

logger = logging.getLogger(__name__)


@dataclass
class TradeDecision:
    action: str  # LONG / SHORT / NO_TRADE
    confidence: float
    bullish_score: float
    bearish_score: float
    entry_price: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float | None
    leverage_suggestion: int
    position_size_pct: float
    risk_reward_ratio: float
    reasoning: str
    key_risk: str
    tags: list[str] = field(default_factory=list)
    raw_response: LLMResponse | None = None


class DeepAnalyzer:
    """Performs thorough trade analysis with Devil's Advocate reasoning."""

    def __init__(self, llm: LLMClient, context: ContextBuilder):
        self._llm = llm
        self._context = context

    async def analyze(self, data: MarketData) -> TradeDecision:
        """Run deep analysis on market data."""
        system, user = self._context.build_deep_analysis(data)

        try:
            response = await self._llm.deep_analysis(system, user)
            parsed = parse_json_response(response.content)

            decision = TradeDecision(
                action=parsed.get("action", "NO_TRADE"),
                confidence=parsed.get("confidence", 0.0),
                bullish_score=parsed.get("bullish_case", {}).get("score", 0.0),
                bearish_score=parsed.get("bearish_case", {}).get("score", 0.0),
                entry_price=parsed.get("entry_price", 0.0),
                stop_loss=parsed.get("stop_loss", 0.0),
                take_profit_1=parsed.get("take_profit_1", 0.0),
                take_profit_2=parsed.get("take_profit_2"),
                leverage_suggestion=parsed.get("leverage_suggestion", 3),
                position_size_pct=parsed.get("position_size_pct", 5.0),
                risk_reward_ratio=parsed.get("risk_reward_ratio", 0.0),
                reasoning=parsed.get("reasoning", ""),
                key_risk=parsed.get("key_risk", ""),
                tags=parsed.get("tags", []),
                raw_response=response,
            )

            logger.info(
                "ANALYSIS: %s %s conf=%.2f bull=%.2f bear=%.2f RR=%.1f entry=$%.2f sl=$%.2f tp=$%.2f",
                data.pair, decision.action, decision.confidence,
                decision.bullish_score, decision.bearish_score,
                decision.risk_reward_ratio, decision.entry_price,
                decision.stop_loss, decision.take_profit_1,
            )

            if response.thinking:
                logger.debug("Thinking: %s...", response.thinking[:200])

            return decision

        except (json.JSONDecodeError, KeyError) as e:
            logger.error("Failed to parse deep analysis: %s", e)
            return TradeDecision(
                action="NO_TRADE", confidence=0.0,
                bullish_score=0.0, bearish_score=0.0,
                entry_price=0.0, stop_loss=0.0,
                take_profit_1=0.0, take_profit_2=None,
                leverage_suggestion=1, position_size_pct=0.0,
                risk_reward_ratio=0.0,
                reasoning=f"Analysis parse error: {e}",
                key_risk="System error",
            )
