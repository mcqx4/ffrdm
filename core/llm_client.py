"""LLM Client — unified interface for Claude and DeepSeek.

Switch provider with LLM_PROVIDER in .env ("claude" or "deepseek").
"""

import json
import time
import logging
from dataclasses import dataclass

import anthropic
import openai

import config

logger = logging.getLogger(__name__)


@dataclass
class LLMResponse:
    """Parsed LLM response with metadata."""
    content: str
    thinking: str | None
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_usd: float
    model: str


class LLMClient:
    """Единый интерфейс — переключение Claude ↔ DeepSeek одной строкой."""

    def __init__(self, provider: str | None = None):
        self.provider = provider or config.LLM_PROVIDER

        if self.provider == "claude":
            self._claude = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
        elif self.provider == "deepseek":
            self._openai = openai.OpenAI(
                api_key=config.DEEPSEEK_API_KEY,
                base_url="https://api.deepseek.com",
            )
        else:
            raise ValueError(f"Unknown LLM provider: {self.provider}")

    # --- Public API ---

    async def quick_scan(self, system_prompt: str, user_prompt: str) -> LLMResponse:
        """Fast scan — cheap, low-thinking call."""
        if self.provider == "claude":
            return self._call_claude(
                system_prompt, user_prompt,
                thinking_budget=config.CLAUDE_QUICK_BUDGET,
                max_tokens=2048,
            )
        else:
            return self._call_deepseek(
                system_prompt, user_prompt,
                model=config.DEEPSEEK_CHAT_MODEL,
                max_tokens=2048,
            )

    async def deep_analysis(self, system_prompt: str, user_prompt: str) -> LLMResponse:
        """Deep analysis — full thinking, detailed response."""
        if self.provider == "claude":
            return self._call_claude(
                system_prompt, user_prompt,
                thinking_budget=config.CLAUDE_DEEP_BUDGET,
                max_tokens=8192,
            )
        else:
            return self._call_deepseek(
                system_prompt, user_prompt,
                model=config.DEEPSEEK_REASONER_MODEL,
                max_tokens=8192,
            )

    async def reflection(self, system_prompt: str, user_prompt: str) -> LLMResponse:
        """Post-trade reflection — deep thinking for self-learning."""
        if self.provider == "claude":
            return self._call_claude(
                system_prompt, user_prompt,
                thinking_budget=config.CLAUDE_REFLECT_BUDGET,
                max_tokens=4096,
            )
        else:
            return self._call_deepseek(
                system_prompt, user_prompt,
                model=config.DEEPSEEK_REASONER_MODEL,
                max_tokens=4096,
            )

    # --- Claude ---

    def _call_claude(
        self,
        system_prompt: str,
        user_prompt: str,
        thinking_budget: int,
        max_tokens: int,
    ) -> LLMResponse:
        t0 = time.monotonic()

        response = self._claude.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=max_tokens,
            thinking={
                "type": "enabled",
                "budget_tokens": thinking_budget,
            },
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )

        latency = int((time.monotonic() - t0) * 1000)

        content = ""
        thinking = ""
        for block in response.content:
            if block.type == "thinking":
                thinking = block.thinking
            elif block.type == "text":
                content = block.text

        inp = response.usage.input_tokens
        out = response.usage.output_tokens
        # Claude Sonnet 4.6 pricing
        cost = (inp * 3.0 + out * 15.0) / 1_000_000

        result = LLMResponse(
            content=content,
            thinking=thinking or None,
            input_tokens=inp,
            output_tokens=out,
            latency_ms=latency,
            cost_usd=cost,
            model=config.CLAUDE_MODEL,
        )

        logger.info(
            "Claude call: %d in / %d out tokens, $%.4f, %dms",
            inp, out, cost, latency,
        )
        return result

    # --- DeepSeek ---

    def _call_deepseek(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
    ) -> LLMResponse:
        t0 = time.monotonic()

        response = self._openai.chat.completions.create(
            model=model,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )

        latency = int((time.monotonic() - t0) * 1000)

        choice = response.choices[0]
        content = choice.message.content or ""
        thinking = getattr(choice.message, "reasoning_content", None)

        inp = response.usage.prompt_tokens
        out = response.usage.completion_tokens
        # DeepSeek V3.2 pricing
        cost = (inp * 0.28 + out * 0.42) / 1_000_000

        result = LLMResponse(
            content=content,
            thinking=thinking,
            input_tokens=inp,
            output_tokens=out,
            latency_ms=latency,
            cost_usd=cost,
            model=model,
        )

        logger.info(
            "DeepSeek call (%s): %d in / %d out tokens, $%.5f, %dms",
            model, inp, out, cost, latency,
        )
        return result


def parse_json_response(text: str) -> dict:
    """Extract JSON from LLM response (handles markdown blocks, extra text)."""
    text = text.strip()

    # Try 1: extract from ```json ... ``` block
    import re
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?\s*```", text, re.DOTALL)
    if m:
        return json.loads(m.group(1).strip())

    # Try 2: find first { ... last } (outermost JSON object)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(text[start:end + 1])

    # Try 3: raw parse as last resort
    return json.loads(text)
