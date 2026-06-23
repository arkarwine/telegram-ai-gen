"""Response rendering helpers for generated bots."""

from __future__ import annotations

from typing import Any

from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)


async def send_response(
    client: Client,
    target: Message | int,
    response: dict[str, Any],
    dsl: dict[str, Any],
) -> None:
    """Send one DSL response to a message or chat id target."""
    response_type = str(response.get("type", "text"))
    text = str(response.get("text") or "")
    media_url = response.get("media_url")
    reply_markup = build_reply_markup(response.get("reply_markup"), dsl)
    parse_mode = _parse_mode(response.get("parse_mode"))

    if response_type == "text":
        await _send_text(client, target, text or " ", parse_mode, reply_markup)
    elif response_type in {"photo", "document", "audio", "video", "animation"}:
        if not media_url:
            await _send_text(client, target, text or "Media is not configured for this response.", parse_mode, reply_markup)
            return
        await _send_media(client, target, response_type, str(media_url), text, parse_mode, reply_markup)
    elif response_type == "sticker":
        if not media_url:
            await _send_text(client, target, text or "Sticker is not configured for this response.", parse_mode, reply_markup)
            return
        await _send_sticker(client, target, str(media_url), reply_markup)
    elif response_type in {"poll", "quiz"}:
        await _send_poll_response(client, target, response, response_type, reply_markup)
    elif response_type == "dice":
        await _send_dice(client, target, str(response.get("emoji") or ""))
    elif response_type == "venue":
        await _send_venue_or_fallback(client, target, response, text, parse_mode, reply_markup)
    elif response_type == "contact":
        await _send_contact_or_fallback(client, target, response, text, parse_mode, reply_markup)
    else:
        await _send_text(client, target, text or "Unsupported response type.", parse_mode, reply_markup)


def build_reply_markup(reply_markup: Any, dsl: dict[str, Any]) -> Any:
    """Convert DSL reply_markup into Pyrogram markup objects."""
    if reply_markup is None:
        return None
    keyboards = dsl.get("inline_keyboards", {})
    if isinstance(reply_markup, str):
        if reply_markup == "remove_keyboard":
            return ReplyKeyboardRemove()
        if reply_markup == "inline_keyboard" and len(keyboards) == 1:
            return _inline_keyboard_from_definition(next(iter(keyboards.values())))
        keyboard = keyboards.get(reply_markup)
        return _inline_keyboard_from_definition(keyboard) if keyboard else None
    if not isinstance(reply_markup, dict):
        return None

    markup_type = reply_markup.get("type")
    if markup_type == "remove_keyboard":
        return ReplyKeyboardRemove()
    if markup_type == "inline_keyboard":
        keyboard_id = reply_markup.get("keyboard_id")
        if keyboard_id:
            return _inline_keyboard_from_definition(keyboards.get(str(keyboard_id)))
        if "buttons" in reply_markup:
            return _inline_keyboard_from_definition(reply_markup)
    if markup_type == "reply_keyboard":
        return _reply_keyboard_from_definition(reply_markup)
    return None


async def _send_text(
    client: Client,
    target: Message | int,
    text: str,
    parse_mode: ParseMode | None,
    reply_markup: Any,
) -> None:
    """Send a text message to a message or chat id target."""
    if isinstance(target, Message):
        await target.reply_text(text, parse_mode=parse_mode, reply_markup=reply_markup)
    else:
        await client.send_message(target, text, parse_mode=parse_mode, reply_markup=reply_markup)


async def _send_media(
    client: Client,
    target: Message | int,
    response_type: str,
    media_url: str,
    caption: str,
    parse_mode: ParseMode | None,
    reply_markup: Any,
) -> None:
    """Send a supported media message."""
    method_name = {
        "photo": "send_photo",
        "document": "send_document",
        "audio": "send_audio",
        "video": "send_video",
        "animation": "send_animation",
    }[response_type]
    chat_id = target.chat.id if isinstance(target, Message) else target
    method = getattr(client, method_name)
    kwargs: dict[str, Any] = {
        "chat_id": chat_id,
        response_type if response_type != "animation" else "animation": media_url,
        "caption": caption or None,
        "parse_mode": parse_mode,
        "reply_markup": reply_markup,
    }
    await method(**kwargs)


async def _send_sticker(client: Client, target: Message | int, sticker: str, reply_markup: Any) -> None:
    """Send a sticker response."""
    chat_id = target.chat.id if isinstance(target, Message) else target
    await client.send_sticker(chat_id, sticker, reply_markup=reply_markup)


async def _send_poll_response(
    client: Client,
    target: Message | int,
    response: dict[str, Any],
    response_type: str,
    reply_markup: Any,
) -> None:
    """Send an ad hoc poll response when enough fields are present."""
    question = str(response.get("question") or response.get("text") or "")
    options = response.get("options")
    if not question or not isinstance(options, list) or len(options) < 2:
        await _send_text(client, target, question or "Poll is not configured for this response.", None, reply_markup)
        return
    chat_id = target.chat.id if isinstance(target, Message) else target
    await client.send_poll(
        chat_id=chat_id,
        question=question,
        options=[str(option) for option in options],
        is_anonymous=bool(response.get("is_anonymous", True)),
        allows_multiple_answers=bool(response.get("allows_multiple_answers", False)),
        type="quiz" if response_type == "quiz" else "regular",
        correct_option_id=response.get("correct_option_id") if response_type == "quiz" else None,
        explanation=response.get("explanation"),
        reply_markup=reply_markup,
    )


async def _send_dice(client: Client, target: Message | int, emoji: str) -> None:
    """Send a dice animation."""
    chat_id = target.chat.id if isinstance(target, Message) else target
    kwargs = {"chat_id": chat_id}
    if emoji:
        kwargs["emoji"] = emoji
    await client.send_dice(**kwargs)


async def _send_venue_or_fallback(
    client: Client,
    target: Message | int,
    response: dict[str, Any],
    text: str,
    parse_mode: ParseMode | None,
    reply_markup: Any,
) -> None:
    """Send a venue if latitude, longitude, title, and address are present."""
    try:
        latitude = float(response["latitude"])
        longitude = float(response["longitude"])
        title = str(response["title"])
        address = str(response["address"])
    except (KeyError, TypeError, ValueError):
        await _send_text(client, target, text or "Venue details are not configured.", parse_mode, reply_markup)
        return
    chat_id = target.chat.id if isinstance(target, Message) else target
    await client.send_venue(chat_id, latitude, longitude, title, address, reply_markup=reply_markup)


async def _send_contact_or_fallback(
    client: Client,
    target: Message | int,
    response: dict[str, Any],
    text: str,
    parse_mode: ParseMode | None,
    reply_markup: Any,
) -> None:
    """Send a contact if phone number and first name are present."""
    phone_number = response.get("phone_number")
    first_name = response.get("first_name")
    if not phone_number or not first_name:
        await _send_text(client, target, text or "Contact details are not configured.", parse_mode, reply_markup)
        return
    chat_id = target.chat.id if isinstance(target, Message) else target
    await client.send_contact(
        chat_id,
        str(phone_number),
        str(first_name),
        last_name=str(response.get("last_name") or ""),
        reply_markup=reply_markup,
    )


def _inline_keyboard_from_definition(definition: Any) -> InlineKeyboardMarkup | None:
    """Build an InlineKeyboardMarkup from a DSL keyboard definition."""
    if not isinstance(definition, dict) or not isinstance(definition.get("buttons"), list):
        return None
    rows: list[list[InlineKeyboardButton]] = []
    for row in definition.get("buttons", []):
        if not isinstance(row, list):
            continue
        button_row: list[InlineKeyboardButton] = []
        for button in row:
            if isinstance(button, dict):
                button_row.append(_inline_button_from_definition(button))
        if button_row:
            rows.append(button_row)
    return InlineKeyboardMarkup(rows) if rows else None


def _inline_button_from_definition(button: dict[str, Any]) -> InlineKeyboardButton:
    """Build one inline keyboard button from DSL."""
    text = str(button.get("text") or "Button")
    action = button.get("action") if isinstance(button.get("action"), dict) else {}
    action_type = action.get("type")
    data = str(action.get("data") or "")
    if action_type == "url":
        return InlineKeyboardButton(text, url=data)
    if action_type == "switch_inline":
        return InlineKeyboardButton(text, switch_inline_query=data)
    if action_type == "copy_text":
        return InlineKeyboardButton(text, callback_data=("copy:" + data)[:64])
    return InlineKeyboardButton(text, callback_data=data[:64] or "noop")


def _reply_keyboard_from_definition(definition: dict[str, Any]) -> ReplyKeyboardMarkup | None:
    """Build a ReplyKeyboardMarkup from DSL."""
    rows = definition.get("buttons")
    if not isinstance(rows, list):
        return None
    keyboard: list[list[str]] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        keyboard.append([str(button.get("text") if isinstance(button, dict) else button) for button in row])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True) if keyboard else None


def _parse_mode(raw: Any) -> ParseMode | None:
    """Map DSL parse_mode strings to Pyrogram enums."""
    if raw == "Markdown":
        return ParseMode.MARKDOWN
    if raw == "HTML":
        return ParseMode.HTML
    return None
