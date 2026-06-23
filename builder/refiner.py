"""Gemini-backed DSL generation and refinement."""

from __future__ import annotations

import json
from typing import Any

from google import genai
from google.genai import types

from builder.config import Settings
from builder.dsl import assert_valid_dsl, schema_prompt, validate_dsl


SYSTEM_PROMPT = (
    "You are a Telegram bot configuration engine. Your ONLY output is a single "
    "valid JSON object matching the DSL schema provided. Do not write any "
    "explanation, markdown fences, or code. Fill every relevant field based on "
    "the user's description. Leave unused optional arrays empty []. Never invent "
    "Telegram features outside the schema. If a feature is not in the schema, "
    "omit it silently."
)


class DSLGenerationError(Exception):
    """Raised when Gemini cannot produce a valid DSL after retries."""

    def __init__(self, errors: list[str]) -> None:
        """Store validation errors for user-facing reporting."""
        self.errors = errors
        super().__init__("; ".join(errors))


class GeminiDSLService:
    """Generate and refine DSL JSON using Google Gemini."""

    def __init__(self, settings: Settings) -> None:
        """Configure the Gemini SDK for the selected model."""
        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is required for DSL generation.")
        self.model_name = settings.gemini_model
        self.client = genai.Client(api_key=settings.gemini_api_key)

    async def generate_from_wizard(self, answers: dict[str, Any]) -> dict[str, Any]:
        """Convert wizard answers into a validated DSL object."""
        safe_answers = {
            key: value
            for key, value in answers.items()
            if key not in {"bot_token"}
        }
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"DSL schema defaults:\n{schema_prompt()}\n\n"
            "Wizard answers as JSON:\n"
            f"{json.dumps(safe_answers, ensure_ascii=True, indent=2)}\n\n"
            "Return the final DSL JSON object."
        )
        return await self._generate_valid_dsl(prompt)

    async def refine_dsl(self, current_dsl: dict[str, Any], instruction: str) -> dict[str, Any]:
        """Apply a natural-language instruction to an existing DSL."""
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"DSL schema defaults:\n{schema_prompt()}\n\n"
            "Current DSL JSON:\n"
            f"{json.dumps(current_dsl, ensure_ascii=True, indent=2)}\n\n"
            "User requested change:\n"
            f"{instruction}\n\n"
            "Return the complete updated DSL JSON object."
        )
        return await self._generate_valid_dsl(prompt)

    async def _generate_valid_dsl(self, base_prompt: str) -> dict[str, Any]:
        """Call Gemini up to three times until DSL validation passes."""
        prompt = base_prompt
        last_errors: list[str] = []
        for attempt in range(1, 4):
            text = await self._generate_text(prompt)
            try:
                candidate = _parse_json_object(text)
            except ValueError as exc:
                last_errors = [str(exc)]
            else:
                last_errors = validate_dsl(candidate)
                if not last_errors:
                    return assert_valid_dsl(candidate)

            prompt = (
                f"{base_prompt}\n\n"
                f"Previous attempt {attempt} failed validation with these errors:\n"
                f"{json.dumps(last_errors, ensure_ascii=True, indent=2)}\n"
                "Return only corrected JSON."
            )
        raise DSLGenerationError(last_errors)

    async def _generate_text(self, prompt: str) -> str:
        """Run an async Gemini SDK call and return response text."""
        response = await self.client.aio.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.2,
                response_mime_type="application/json",
            ),
        )
        text = getattr(response, "text", None)
        if text:
            return str(text)
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            parts = getattr(candidates[0].content, "parts", []) or []
            return "".join(str(getattr(part, "text", "")) for part in parts)
        raise ValueError(f"{self.model_name} returned an empty response.")


def _parse_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from raw model text."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").strip()
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()
    decoder = json.JSONDecoder()
    for index, character in enumerate(stripped):
        if character != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Gemini did not return a valid JSON object.")
