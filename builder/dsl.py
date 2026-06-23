"""DSL schema helpers and validation for generated bot behavior."""

from __future__ import annotations

import copy
import json
import re
from typing import Any


ALLOWED_RESPONSE_TYPES = {
    "text",
    "photo",
    "document",
    "audio",
    "video",
    "animation",
    "sticker",
    "poll",
    "quiz",
    "venue",
    "contact",
    "dice",
}
ALLOWED_PARSE_MODES = {"Markdown", "HTML", None}
ALLOWED_ACTION_TYPES = {"callback", "url", "switch_inline", "copy_text"}
ALLOWED_INPUT_TYPES = {
    "text",
    "number",
    "phone",
    "email",
    "location",
    "photo",
    "document",
    "any",
}
ALLOWED_INLINE_RESULT_TYPES = {
    "article",
    "photo",
    "gif",
    "video",
    "audio",
    "document",
    "sticker",
}
ALLOWED_POLL_TYPES = {"regular", "quiz"}
ALLOWED_CHAT_ID_SOURCES = {"owner", "all_users"}
COMMAND_RE = re.compile(r"^[a-z0-9_]{1,32}$")
CODELIKE_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"<\s*/?\s*script\b",
        r"\b(?:import|exec|eval|subprocess|os\.system|popen)\b",
        r"```",
        r"\$\(",
        r";\s*(?:rm|curl|wget|python|bash|sh|powershell)\b",
    )
]


DEFAULT_DSL: dict[str, Any] = {
    "meta": {"name": "New Bot", "description": "", "language": "en"},
    "commands": [],
    "inline_keyboards": {},
    "callback_handlers": [],
    "conversation_flows": [],
    "inline_query": {"enabled": False, "results": []},
    "polls": [],
    "scheduled_messages": [],
    "webhooks": {
        "enabled": False,
        "note": "Webhooks are not supported in this engine; polling only.",
    },
    "settings": {
        "allow_groups": False,
        "allow_channels": False,
        "allow_private": True,
        "rate_limit_per_user_per_minute": 20,
        "unknown_command_response": "Sorry, I do not recognize that command.",
    },
}


def empty_dsl() -> dict[str, Any]:
    """Return a new mutable DSL object with all top-level defaults."""
    return copy.deepcopy(DEFAULT_DSL)


def schema_prompt() -> str:
    """Return a compact JSON schema description for Gemini prompts."""
    return json.dumps(DEFAULT_DSL, indent=2, ensure_ascii=True)


def normalize_dsl(raw_dsl: dict[str, Any]) -> dict[str, Any]:
    """Merge a model-produced DSL with default top-level keys."""
    normalized = empty_dsl()
    for key, value in raw_dsl.items():
        if key == "settings" and isinstance(value, dict):
            normalized["settings"].update(value)
        elif key == "meta" and isinstance(value, dict):
            normalized["meta"].update(value)
        elif key == "inline_query" and isinstance(value, dict):
            normalized["inline_query"].update(value)
        elif key == "webhooks" and isinstance(value, dict):
            normalized["webhooks"].update(value)
        else:
            normalized[key] = value
    return normalized


def validate_dsl(raw_dsl: dict[str, Any]) -> list[str]:
    """Validate a DSL object and return human-readable error strings."""
    errors: list[str] = []
    if not isinstance(raw_dsl, dict):
        return ["DSL root must be a JSON object."]

    dsl = normalize_dsl(raw_dsl)
    errors.extend(_validate_meta(dsl.get("meta")))
    errors.extend(_validate_commands(dsl))
    errors.extend(_validate_keyboards(dsl.get("inline_keyboards")))
    errors.extend(_validate_callbacks(dsl))
    errors.extend(_validate_flows(dsl.get("conversation_flows")))
    errors.extend(_validate_inline_query(dsl.get("inline_query")))
    errors.extend(_validate_polls(dsl.get("polls")))
    errors.extend(_validate_scheduled_messages(dsl.get("scheduled_messages")))
    errors.extend(_validate_settings(dsl.get("settings")))
    errors.extend(_validate_webhooks(dsl.get("webhooks")))
    errors.extend(_scan_for_executable_content(dsl))
    return errors


def assert_valid_dsl(raw_dsl: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized DSL or raise ValueError with validation details."""
    errors = validate_dsl(raw_dsl)
    if errors:
        raise ValueError("; ".join(errors))
    return normalize_dsl(raw_dsl)


def _validate_meta(meta: Any) -> list[str]:
    """Validate the meta section."""
    errors: list[str] = []
    if not isinstance(meta, dict):
        return ["meta must be an object."]
    for field in ("name", "description", "language"):
        if not isinstance(meta.get(field), str):
            errors.append(f"meta.{field} must be a string.")
    language = meta.get("language", "")
    if isinstance(language, str) and not re.fullmatch(r"[a-z]{2,3}(?:-[A-Z]{2})?", language):
        errors.append("meta.language must be an ISO language code like en, ar, or fr.")
    return errors


def _validate_commands(dsl: dict[str, Any]) -> list[str]:
    """Validate command definitions and their responses."""
    errors: list[str] = []
    commands = dsl.get("commands")
    if not isinstance(commands, list):
        return ["commands must be an array."]
    seen: set[str] = set()
    keyboards = dsl.get("inline_keyboards", {})
    for index, command_obj in enumerate(commands):
        path = f"commands[{index}]"
        if not isinstance(command_obj, dict):
            errors.append(f"{path} must be an object.")
            continue
        command = str(command_obj.get("command", "")).lstrip("/")
        if not COMMAND_RE.fullmatch(command):
            errors.append(f"{path}.command must be lowercase alphanumeric or underscore, max 32 chars.")
        if command in seen:
            errors.append(f"{path}.command duplicates /{command}.")
        seen.add(command)
        if not isinstance(command_obj.get("description"), str):
            errors.append(f"{path}.description must be a string.")
        errors.extend(_validate_response(command_obj.get("response"), f"{path}.response", keyboards))
    return errors


def _validate_keyboards(keyboards: Any) -> list[str]:
    """Validate inline keyboard definitions."""
    errors: list[str] = []
    if not isinstance(keyboards, dict):
        return ["inline_keyboards must be an object."]
    for keyboard_id, keyboard in keyboards.items():
        path = f"inline_keyboards.{keyboard_id}"
        if not isinstance(keyboard_id, str) or not keyboard_id:
            errors.append("inline_keyboards keys must be non-empty strings.")
        if not isinstance(keyboard, dict):
            errors.append(f"{path} must be an object.")
            continue
        rows = keyboard.get("buttons")
        if not isinstance(rows, list):
            errors.append(f"{path}.buttons must be an array of rows.")
            continue
        for row_index, row in enumerate(rows):
            if not isinstance(row, list):
                errors.append(f"{path}.buttons[{row_index}] must be an array.")
                continue
            for button_index, button in enumerate(row):
                button_path = f"{path}.buttons[{row_index}][{button_index}]"
                if not isinstance(button, dict):
                    errors.append(f"{button_path} must be an object.")
                    continue
                if not isinstance(button.get("text"), str) or not button.get("text", "").strip():
                    errors.append(f"{button_path}.text must be a non-empty string.")
                action = button.get("action")
                if not isinstance(action, dict):
                    errors.append(f"{button_path}.action must be an object.")
                    continue
                if action.get("type") not in ALLOWED_ACTION_TYPES:
                    errors.append(f"{button_path}.action.type is not supported.")
                if not isinstance(action.get("data"), str):
                    errors.append(f"{button_path}.action.data must be a string.")
    return errors


def _validate_callbacks(dsl: dict[str, Any]) -> list[str]:
    """Validate callback handler definitions."""
    errors: list[str] = []
    callbacks = dsl.get("callback_handlers")
    keyboards = dsl.get("inline_keyboards", {})
    if not isinstance(callbacks, list):
        return ["callback_handlers must be an array."]
    for index, callback in enumerate(callbacks):
        path = f"callback_handlers[{index}]"
        if not isinstance(callback, dict):
            errors.append(f"{path} must be an object.")
            continue
        pattern = callback.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            errors.append(f"{path}.pattern must be a non-empty string.")
        else:
            try:
                re.compile(pattern)
            except re.error as exc:
                errors.append(f"{path}.pattern is not a valid regex: {exc}.")
        errors.extend(_validate_response(callback.get("response"), f"{path}.response", keyboards))
    return errors


def _validate_flows(flows: Any) -> list[str]:
    """Validate conversation flow definitions."""
    errors: list[str] = []
    if not isinstance(flows, list):
        return ["conversation_flows must be an array."]
    for flow_index, flow in enumerate(flows):
        path = f"conversation_flows[{flow_index}]"
        if not isinstance(flow, dict):
            errors.append(f"{path} must be an object.")
            continue
        trigger = str(flow.get("trigger_command", "")).lstrip("/")
        if not COMMAND_RE.fullmatch(trigger):
            errors.append(f"{path}.trigger_command must be a valid command name.")
        steps = flow.get("steps")
        if not isinstance(steps, list) or not steps:
            errors.append(f"{path}.steps must be a non-empty array.")
            continue
        seen_store_keys: set[str] = set()
        for step_index, step in enumerate(steps):
            step_path = f"{path}.steps[{step_index}]"
            if not isinstance(step, dict):
                errors.append(f"{step_path} must be an object.")
                continue
            if not isinstance(step.get("step_id"), str) or not step.get("step_id"):
                errors.append(f"{step_path}.step_id must be a non-empty string.")
            if not isinstance(step.get("prompt"), str):
                errors.append(f"{step_path}.prompt must be a string.")
            if step.get("input_type") not in ALLOWED_INPUT_TYPES:
                errors.append(f"{step_path}.input_type is not supported.")
            validation = step.get("validation", {})
            if not isinstance(validation, dict):
                errors.append(f"{step_path}.validation must be an object.")
            else:
                regex = validation.get("regex")
                if regex:
                    try:
                        re.compile(str(regex))
                    except re.error as exc:
                        errors.append(f"{step_path}.validation.regex is invalid: {exc}.")
            store_as = step.get("store_as")
            if not isinstance(store_as, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", store_as):
                errors.append(f"{step_path}.store_as must be a safe key name.")
            elif store_as in seen_store_keys:
                errors.append(f"{step_path}.store_as duplicates {store_as}.")
            else:
                seen_store_keys.add(store_as)
        if not isinstance(flow.get("completion_message"), str):
            errors.append(f"{path}.completion_message must be a string.")
        if flow.get("store_results", "db") not in {"db", "memory"}:
            errors.append(f"{path}.store_results must be db or memory.")
    return errors


def _validate_inline_query(inline_query: Any) -> list[str]:
    """Validate inline query configuration."""
    errors: list[str] = []
    if not isinstance(inline_query, dict):
        return ["inline_query must be an object."]
    if not isinstance(inline_query.get("enabled", False), bool):
        errors.append("inline_query.enabled must be a boolean.")
    results = inline_query.get("results", [])
    if not isinstance(results, list):
        return errors + ["inline_query.results must be an array."]
    for index, result in enumerate(results):
        path = f"inline_query.results[{index}]"
        if not isinstance(result, dict):
            errors.append(f"{path} must be an object.")
            continue
        if result.get("type") not in ALLOWED_INLINE_RESULT_TYPES:
            errors.append(f"{path}.type is not supported.")
        for field in ("title", "description", "content"):
            if not isinstance(result.get(field), str):
                errors.append(f"{path}.{field} must be a string.")
        keyword = result.get("trigger_keyword")
        if keyword is not None and not isinstance(keyword, str):
            errors.append(f"{path}.trigger_keyword must be a string or null.")
    return errors


def _validate_polls(polls: Any) -> list[str]:
    """Validate poll and quiz command definitions."""
    errors: list[str] = []
    if not isinstance(polls, list):
        return ["polls must be an array."]
    for index, poll in enumerate(polls):
        path = f"polls[{index}]"
        if not isinstance(poll, dict):
            errors.append(f"{path} must be an object.")
            continue
        trigger = str(poll.get("trigger_command", "")).lstrip("/")
        if not COMMAND_RE.fullmatch(trigger):
            errors.append(f"{path}.trigger_command must be a valid command.")
        if not isinstance(poll.get("question"), str) or not poll.get("question", "").strip():
            errors.append(f"{path}.question must be a non-empty string.")
        options = poll.get("options")
        if not isinstance(options, list) or len(options) < 2:
            errors.append(f"{path}.options must contain at least two options.")
        elif not all(isinstance(option, str) and option.strip() for option in options):
            errors.append(f"{path}.options must contain only non-empty strings.")
        poll_type = poll.get("type", "regular")
        if poll_type not in ALLOWED_POLL_TYPES:
            errors.append(f"{path}.type must be regular or quiz.")
        correct = poll.get("correct_option_id")
        if poll_type == "quiz":
            if not isinstance(correct, int) or not isinstance(options, list) or correct < 0 or correct >= len(options):
                errors.append(f"{path}.correct_option_id must point to a quiz option.")
        for field in ("is_anonymous", "allows_multiple_answers"):
            if not isinstance(poll.get(field, False), bool):
                errors.append(f"{path}.{field} must be a boolean.")
    return errors


def _validate_scheduled_messages(messages: Any) -> list[str]:
    """Validate scheduled message definitions."""
    errors: list[str] = []
    if not isinstance(messages, list):
        return ["scheduled_messages must be an array."]
    for index, item in enumerate(messages):
        path = f"scheduled_messages[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{path} must be an object.")
            continue
        if item.get("chat_id_source") not in ALLOWED_CHAT_ID_SOURCES:
            errors.append(f"{path}.chat_id_source must be owner or all_users.")
        if not _is_valid_cron(str(item.get("cron", ""))):
            errors.append(f"{path}.cron must be a valid 5-field cron expression.")
        errors.extend(_validate_response(item.get("message"), f"{path}.message", {}))
    return errors


def _validate_settings(settings: Any) -> list[str]:
    """Validate bot settings."""
    errors: list[str] = []
    if not isinstance(settings, dict):
        return ["settings must be an object."]
    for field in ("allow_groups", "allow_channels", "allow_private"):
        if not isinstance(settings.get(field, False), bool):
            errors.append(f"settings.{field} must be a boolean.")
    rate_limit = settings.get("rate_limit_per_user_per_minute", 20)
    if not isinstance(rate_limit, int) or rate_limit < 1 or rate_limit > 500:
        errors.append("settings.rate_limit_per_user_per_minute must be an integer from 1 to 500.")
    if not isinstance(settings.get("unknown_command_response"), str):
        errors.append("settings.unknown_command_response must be a string.")
    return errors


def _validate_webhooks(webhooks: Any) -> list[str]:
    """Ensure webhook settings are present but disabled."""
    if not isinstance(webhooks, dict):
        return ["webhooks must be an object."]
    if webhooks.get("enabled") is not False:
        return ["webhooks.enabled must be false; this engine uses polling only."]
    return []


def _validate_response(response: Any, path: str, keyboards: dict[str, Any]) -> list[str]:
    """Validate a response object used by commands, callbacks, and schedules."""
    errors: list[str] = []
    if not isinstance(response, dict):
        return [f"{path} must be an object."]
    response_type = response.get("type")
    if response_type not in ALLOWED_RESPONSE_TYPES:
        errors.append(f"{path}.type is not supported.")
    text = response.get("text", "")
    if text is not None and not isinstance(text, str):
        errors.append(f"{path}.text must be a string.")
    media_url = response.get("media_url")
    if media_url is not None and not isinstance(media_url, str):
        errors.append(f"{path}.media_url must be a string or null.")
    if response.get("parse_mode") not in ALLOWED_PARSE_MODES:
        errors.append(f"{path}.parse_mode must be Markdown, HTML, or null.")
    reply_markup = response.get("reply_markup")
    if reply_markup is not None:
        errors.extend(_validate_reply_markup(reply_markup, path, keyboards))
    return errors


def _validate_reply_markup(reply_markup: Any, path: str, keyboards: dict[str, Any]) -> list[str]:
    """Validate reply markup references and inline keyboard payloads."""
    errors: list[str] = []
    if isinstance(reply_markup, str):
        if reply_markup in {"remove_keyboard", "inline_keyboard", "reply_keyboard"}:
            return errors
        if reply_markup not in keyboards:
            errors.append(f"{path}.reply_markup references missing keyboard {reply_markup}.")
        return errors
    if not isinstance(reply_markup, dict):
        return [f"{path}.reply_markup must be null, a keyboard id, or an object."]
    markup_type = reply_markup.get("type")
    if markup_type not in {"inline_keyboard", "reply_keyboard", "remove_keyboard"}:
        errors.append(f"{path}.reply_markup.type is not supported.")
    keyboard_id = reply_markup.get("keyboard_id")
    if keyboard_id is not None and keyboard_id not in keyboards:
        errors.append(f"{path}.reply_markup.keyboard_id references missing keyboard {keyboard_id}.")
    return errors


def _scan_for_executable_content(value: Any, path: str = "dsl") -> list[str]:
    """Recursively reject obvious executable code and shell snippets."""
    errors: list[str] = []
    if isinstance(value, dict):
        for key, nested in value.items():
            errors.extend(_scan_for_executable_content(nested, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            errors.extend(_scan_for_executable_content(nested, f"{path}[{index}]"))
    elif isinstance(value, str):
        for pattern in CODELIKE_PATTERNS:
            if pattern.search(value):
                errors.append(f"{path} contains executable-looking content.")
                break
    return errors


def _is_valid_cron(expression: str) -> bool:
    """Validate common five-field cron syntax used by the scheduler."""
    fields = expression.split()
    if len(fields) != 5:
        return False
    ranges = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
    return all(_is_valid_cron_field(field, minimum, maximum) for field, (minimum, maximum) in zip(fields, ranges))


def _is_valid_cron_field(field: str, minimum: int, maximum: int) -> bool:
    """Validate one cron field with support for wildcards, ranges, lists, and steps."""
    if not field:
        return False
    for part in field.split(","):
        if "/" in part:
            base, step = part.split("/", 1)
            if not step.isdigit() or int(step) <= 0:
                return False
        else:
            base = part
        if base == "*":
            continue
        if "-" in base:
            start, end = base.split("-", 1)
            if not start.isdigit() or not end.isdigit():
                return False
            if not (minimum <= int(start) <= int(end) <= maximum):
                return False
            continue
        if not base.isdigit() or not (minimum <= int(base) <= maximum):
            return False
    return True
