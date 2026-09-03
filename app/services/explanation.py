"""LLM abstraction layer + human-readable summary generation.

STRICT BOUNDARY (unchanged from the original design, now with a real
LLM-backed option):
The LLM (or its rule-based stand-in) is only allowed to:
  - decide which investigation step to try next (decide_next_step)
  - summarize already-verified evidence (summarize_verified_case)

It receives ONLY aggregated, already-computed numbers (remaining gap,
per-type candidate counts and total available amounts) -- never individual
record ids or amounts. It cannot invent transactions, amounts, evidence
IDs, or financial conclusions, and it cannot force any explanation to be
accepted: `evidence_verifier.EvidenceVerifier` remains the sole,
deterministic authority on VERIFIED/PARTIALLY_VERIFIED/REJECTED. Any LLM
failure, timeout, or malformed response transparently falls back to the
deterministic RuleBasedProvider ordering -- `used_fallback=True` is always
reported so the audit trail never hides a fallback as if it were a real
AI decision.
"""
from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.models.schemas import ExplanationType


@dataclass
class NextStepDecision:
    chosen_step: Optional[ExplanationType]
    reasoning: str
    confidence: float
    provider_name: str
    used_fallback: bool = False


class LLMProvider(ABC):
    """Abstraction so any provider (rule-based or external) can be plugged in
    without touching financial logic."""

    name: str = "base"

    @abstractmethod
    def decide_next_step(self, context: Dict[str, Any]) -> NextStepDecision:
        ...

    def choose_next_investigation_step(self, context: Dict[str, Any]) -> Optional[ExplanationType]:
        """Backward-compatible helper returning just the chosen step."""
        return self.decide_next_step(context).chosen_step

    @abstractmethod
    def summarize_verified_case(self, case_data: Dict[str, Any]) -> str:
        ...


def _rule_based_order(context: Dict[str, Any]) -> Optional[ExplanationType]:
    """Deterministic fallback ordering: first untried step from the caller's
    own fixed order. investigation.py owns and passes `all_steps` so this
    module never needs to import investigation.py (avoids a circular
    import and keeps the two concerns decoupled)."""
    tried = set(context.get("tried_types", []))
    for step in context.get("all_steps", []):
        if step not in tried:
            return step
    return None


class RuleBasedProvider(LLMProvider):
    """Default provider. Works with zero API keys and zero network calls."""

    name = "rule_based"

    def decide_next_step(self, context: Dict[str, Any]) -> NextStepDecision:
        step = _rule_based_order(context)
        reasoning = (
            f"Following fixed investigation order; next untried step is {step.value}."
            if step else "All investigation steps have been tried; nothing left to try."
        )
        return NextStepDecision(
            chosen_step=step, reasoning=reasoning, confidence=1.0,
            provider_name=self.name, used_fallback=False,
        )

    def summarize_verified_case(self, case_data: Dict[str, Any]) -> str:
        gap = case_data["cash_gap"]
        explained = case_data["explained_amount"]
        unexplained = case_data["unexplained_amount"]
        explanations: List[Dict[str, Any]] = case_data.get("explanations", [])

        verified = [e for e in explanations if e["status"] in ("VERIFIED", "PARTIALLY_VERIFIED")]

        lines = [f"Total cash gap of {gap} was investigated."]
        if verified:
            parts = ", ".join(
                f"{e['type']} ({e['evidence'][0]['source_id']}) = {e['verified_amount']}"
                for e in verified
            )
            lines.append(f"Explained {explained} via: {parts}.")
        else:
            lines.append("No verified explanations were found.")

        if Decimal(unexplained) > 0:
            lines.append(f"{unexplained} remains unexplained and requires human review.")
        else:
            lines.append("The full gap was explained with verified evidence.")

        return " ".join(lines)


class AnthropicLLMProvider(LLMProvider):
    """Real LLM-backed provider using the Anthropic Messages API to pick the
    most promising UNTRIED investigation step, given only aggregate counts
    and total available amounts per step (never individual records). The
    model can only re-order/skip steps -- it cannot approve, invent, or
    alter any evidence. Any failure (no API key, network error, malformed
    JSON, invalid/out-of-range step) transparently falls back to
    RuleBasedProvider's fixed ordering.
    """

    name = "anthropic"

    def __init__(self, model: str = "claude-3-5-haiku-20241022", timeout: float = 8.0):
        self.model = model
        self.timeout = timeout
        self._client = None
        try:
            import anthropic  # optional dependency; only imported if installed
            api_key = os.environ.get("ANTHROPIC_API_KEY")
            if api_key:
                self._client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
        except Exception:
            self._client = None

    def _fallback(self, context: Dict[str, Any], reason: str) -> NextStepDecision:
        decision = RuleBasedProvider().decide_next_step(context)
        decision.used_fallback = True
        decision.provider_name = self.name
        decision.reasoning = f"{reason} Falling back to rule-based order: {decision.reasoning}"
        return decision

    def decide_next_step(self, context: Dict[str, Any]) -> NextStepDecision:
        if self._client is None:
            return self._fallback(context, "Anthropic client not configured (no API key).")

        all_steps = context.get("all_steps", [])
        tried = context.get("tried_types", [])
        tried_values = {s.value if hasattr(s, "value") else s for s in tried}
        untried_values = [s.value for s in all_steps if s.value not in tried_values]
        candidate_summary = context.get("candidate_summary", {})

        if not untried_values:
            return NextStepDecision(
                chosen_step=None, reasoning="No untried steps remain.",
                confidence=1.0, provider_name=self.name, used_fallback=False,
            )

        prompt = (
            "You are the step-selection module inside a financial reconciliation "
            "system called CASHGUARD. You do NOT verify or approve any evidence -- "
            "a separate deterministic verifier does that; you only choose which "
            "investigation step to try next, to make the investigation efficient.\n\n"
            f"Remaining gap to explain: {context.get('remaining_gap')}\n"
            f"Untried steps you may choose from: {untried_values}\n"
            f"Per-step candidate summary (already computed deterministically -- "
            f"counts and total available amount only, no individual records): "
            f"{json.dumps(candidate_summary)}\n\n"
            "Pick the untried step most likely to explain the remaining gap "
            "(prefer a step whose total_available is close to or covers the "
            "remaining gap, and avoid steps with zero candidates). "
            "Respond with ONLY a JSON object, no other text, no markdown fences: "
            '{"next_step": "<one of the untried step names exactly, or null if '
            'none are worth trying>", "reasoning": "<one short sentence>", '
            '"confidence": <number between 0.0 and 1.0>}'
        )

        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=200,
                temperature=0,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(
                block.text for block in response.content if getattr(block, "type", "") == "text"
            ).strip()
            if text.startswith("```"):
                text = text.strip("`")
                if "\n" in text:
                    text = text.split("\n", 1)[1]
                if text.lower().startswith("json"):
                    text = text[4:]
            parsed = json.loads(text)

            step_name = parsed.get("next_step")
            reasoning = str(parsed.get("reasoning", "") or "No reasoning provided.")[:300]
            confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.5))))

            if step_name is None:
                return NextStepDecision(
                    chosen_step=None, reasoning=reasoning, confidence=confidence,
                    provider_name=self.name, used_fallback=False,
                )

            if step_name not in untried_values:
                return self._fallback(
                    context, f"Anthropic suggested an invalid/repeated step '{step_name}'."
                )

            return NextStepDecision(
                chosen_step=ExplanationType(step_name), reasoning=reasoning,
                confidence=confidence, provider_name=self.name, used_fallback=False,
            )
        except Exception as exc:
            return self._fallback(context, f"Anthropic call failed ({exc.__class__.__name__}: {exc}).")

    def summarize_verified_case(self, case_data: Dict[str, Any]) -> str:
        fallback_text = RuleBasedProvider().summarize_verified_case(case_data)
        if self._client is None:
            return fallback_text
        try:
            prompt = (
                "Write ONE short, plain-English paragraph (max 3 sentences) summarizing "
                "this already-verified reconciliation case for a finance analyst. Use "
                "ONLY the numbers given below -- do not invent any amount, id, or "
                "explanation not present here.\n\n" + json.dumps(case_data)
            )
            response = self._client.messages.create(
                model=self.model, max_tokens=200, temperature=0,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(
                block.text for block in response.content if getattr(block, "type", "") == "text"
            ).strip()
            return text or fallback_text
        except Exception:
            return fallback_text


class ExternalLLMProvider(AnthropicLLMProvider):
    """Backward-compatible alias for earlier MVP code that referenced
    ExternalLLMProvider by name."""


def get_default_provider() -> LLMProvider:
    """Factory used by the API layer.

    Set CASHGUARD_LLM_PROVIDER=anthropic and ANTHROPIC_API_KEY to enable the
    real LLM-backed provider. Any other value, or a missing key, uses
    RuleBasedProvider -- the system always works with zero API keys.
    """
    provider_name = os.environ.get("CASHGUARD_LLM_PROVIDER", "rule_based").lower()
    if provider_name == "anthropic":
        provider = AnthropicLLMProvider()
        if provider._client is not None:
            return provider
    return RuleBasedProvider()
