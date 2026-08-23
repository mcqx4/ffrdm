"""Self-Reflection — post-trade analysis and rule generation.

After every closed trade, the system reflects on what happened
and potentially generates new trading rules for future use.
"""

import json
import logging
from dataclasses import dataclass

from core.llm_client import LLMClient, parse_json_response
from core.context_builder import ContextBuilder
from core.trade_journal import TradeJournal, Reflection
from core.data_collector import MarketData

logger = logging.getLogger(__name__)


@dataclass
class ReflectionResult:
    trade_quality: str
    what_worked: list[str]
    what_failed: list[str]
    entry_quality: str
    exit_quality: str
    sl_assessment: str
    new_rule: dict | None  # {condition, action, evidence}
    performance_note: str
    lesson: str


class SelfReflection:
    """Analyzes closed trades and generates learning rules."""

    def __init__(self, llm: LLMClient, context: ContextBuilder, journal: TradeJournal):
        self._llm = llm
        self._context = context
        self._journal = journal

    async def reflect(self, trade_id: str, market_data: MarketData | None = None) -> ReflectionResult | None:
        """Reflect on a closed trade and optionally generate a new rule."""
        trade = self._journal.get_trade(trade_id)
        if not trade:
            logger.error("Trade %s not found", trade_id)
            return None

        if trade["status"] != "closed":
            logger.warning("Trade %s is not closed yet", trade_id)
            return None

        system, user = self._context.build_reflection(trade, market_data)

        try:
            response = await self._llm.reflection(system, user)
            parsed = parse_json_response(response.content)

            result = ReflectionResult(
                trade_quality=parsed.get("trade_quality", "acceptable"),
                what_worked=parsed.get("what_worked", []),
                what_failed=parsed.get("what_failed", []),
                entry_quality=parsed.get("entry_quality", "acceptable"),
                exit_quality=parsed.get("exit_quality", "acceptable"),
                sl_assessment=parsed.get("sl_assessment", "appropriate"),
                new_rule=parsed.get("new_rule"),
                performance_note=parsed.get("performance_note", ""),
                lesson=parsed.get("lesson", ""),
            )

            # Save reflection to journal
            reflection = Reflection(
                analysis=json.dumps({
                    "trade_quality": result.trade_quality,
                    "what_worked": result.what_worked,
                    "what_failed": result.what_failed,
                    "entry_quality": result.entry_quality,
                    "exit_quality": result.exit_quality,
                    "sl_assessment": result.sl_assessment,
                    "lesson": result.lesson,
                }),
                new_rule=json.dumps(result.new_rule) if result.new_rule else None,
                performance_note=result.performance_note,
            )
            self._journal.save_reflection(trade_id, reflection)

            # Add new rule if generated
            if result.new_rule:
                rule_id = self._journal.add_rule(
                    condition=result.new_rule["condition"],
                    action=result.new_rule["action"],
                    evidence=result.new_rule["evidence"],
                    from_trade_id=trade_id,
                )
                logger.info("New rule from reflection: %s", rule_id)

            logger.info(
                "Reflection on %s: quality=%s, note=%s",
                trade_id, result.trade_quality, result.performance_note[:80],
            )

            return result

        except (json.JSONDecodeError, KeyError) as e:
            logger.error("Failed to parse reflection: %s", e)
            return None

    async def weekly_calibration(self) -> dict:
        """Weekly performance analysis across all trades."""
        stats = self._journal.get_stats()
        by_pair = self._journal.get_stats_by_pair()
        rules = self._journal.get_active_rules()

        # Deactivate poorly performing rules (hit > 5, success rate < 40%)
        deactivated = []
        for rule in rules:
            if rule["hit_count"] >= 5:
                success_rate = rule["success_count"] / rule["hit_count"]
                if success_rate < 0.4:
                    self._journal.deactivate_rule(rule["rule_id"])
                    deactivated.append(rule["rule_id"])
                    logger.info(
                        "Rule %s deactivated: %d/%d success rate",
                        rule["rule_id"], rule["success_count"], rule["hit_count"],
                    )

        report = {
            "overall": stats,
            "by_pair": by_pair,
            "active_rules": len(rules) - len(deactivated),
            "deactivated_rules": deactivated,
        }

        logger.info("Weekly calibration: %s", json.dumps(report, indent=2))
        return report
