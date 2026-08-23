"""Quick Scan — fast market check every 1-5 minutes.

Uses cheap LLM call (low thinking) to answer: "Is there a setup?"
If YES → triggers deep analysis.
"""

import json
import logging
from dataclasses import dataclass

from core.llm_client import LLMClient, LLMResponse, parse_json_response
from core.data_collector import MarketData
from core.context_builder import ContextBuilder

logger = logging.getLogger(__name__)


@dataclass
class ScanResult:
    setup: bool
    direction: str | None  # LONG / SHORT / None
    confidence: float
    reasons: list[str]
    timeframe: str  # immediate / wait_15min / wait_1h
    raw_response: LLMResponse | None = None


class QuickScanner:
    """Runs periodic quick scans to detect trading setups."""

    def __init__(self, llm: LLMClient, context: ContextBuilder):
        self._llm = llm
        self._context = context

    async def scan(self, data: MarketData) -> ScanResult:
        """Scan market data for a trading setup."""
        system, user = self._context.build_quick_scan(data)

        try:
            response = await self._llm.quick_scan(system, user)
            parsed = parse_json_response(response.content)

            result = ScanResult(
                setup=parsed.get("setup", False),
                direction=parsed.get("direction"),
                confidence=parsed.get("confidence", 0.0),
                reasons=parsed.get("reasons", []),
                timeframe=parsed.get("timeframe", "immediate"),
                raw_response=response,
            )

            if result.setup:
                logger.info(
                    "SETUP DETECTED: %s %s conf=%.2f reasons=%s",
                    data.pair, result.direction, result.confidence, result.reasons,
                )
            else:
                logger.info("No setup for %s (conf=%.2f)", data.pair, result.confidence)

            return result

        except (json.JSONDecodeError, KeyError) as e:
            logger.error("Failed to parse quick scan response: %s", e)
            return ScanResult(
                setup=False, direction=None, confidence=0.0,
                reasons=[f"Parse error: {e}"], timeframe="immediate",
            )
