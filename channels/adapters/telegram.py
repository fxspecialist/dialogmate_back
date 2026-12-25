# File: channels/adapters/telegram.py
from collections.abc import Mapping
import hmac
import html
import re
from typing import Any

from django.conf import settings
import httpx

from channels.adapters.base import (
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)

MAX_TEXT_LEN = 4096
MAX_CAPTION_LEN = 1024
MAX_BUTTON_LABEL_LEN = 60
MAX_CALLBACK_DATA_BYTES = 64
MAX_MEDIA_ITEMS = 10

BOLD_MARKDOWN_RE = re.compile(r"\*([^*\n]+)\*")

MEDIA_METHODS = {
    "image": ("sendPhoto", "photo"),
    "document": ("sendDocument", "document"),
    "video": ("sendVideo", "video"),
}

USER_NON_TEXT_KEYS = (
    "photo",
    "document",
    "video",
    "voice",
    "audio",
    "sticker",
    "location",
    "contact",
)


def _truncate(value: str, limit: int) -> str:
    text = (value or "").strip()
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return f"{text[: limit - 1]}…"


def _fit_callback_data(action_id: str) -> str:
    raw = (action_id or "").strip()
    encoded = raw.encode("utf-8")
    if len(encoded) <= MAX_CALLBACK_DATA_BYTES:
        return raw
    # Drop any partial trailing multi-byte UTF-8 sequence so Telegram accepts callback_data.
    return encoded[:MAX_CALLBACK_DATA_BYTES].decode("utf-8", errors="ignore")


def _format_telegram_html(text: str) -> str:
    escaped = html.escape(text or "", quote=False)
    return BOLD_MARKDOWN_RE.sub(r"<b>\1</b>", escaped)


class TelegramAdapter(BaseChannelAdapter):
    channel_name = "telegram"

    def __init__(self, http_client: httpx.Client | None = None):
        self._http_client = http_client

    def verify_signature(
        self,
        raw_body: bytes,
        headers: Mapping[str, str],
        secret: str,
    ) -> bool:
        if not secret:
            return False

        provided_token = (
            headers.get("X-Telegram-Bot-Api-Secret-Token")
            or headers.get("x-telegram-bot-api-secret-token")
            or ""
        )
        if not provided_token:
            return False

        return hmac.compare_digest(provided_token.strip(), secret)

    def extract_callback_query_id(self, payload: Mapping[str, Any]) -> str | None:
        callback_query = payload.get("callback_query")
        if not isinstance(callback_query, Mapping):
            return None
        cb_id = str(callback_query.get("id") or "").strip()
        return cb_id or None

    def parse_webhook_payload(
        self,
        payload: dict[str, Any],
    ) -> list[tuple[str, CanonicalEvent]]:
        update_id = payload.get("update_id")
        if update_id is None:
            return []

        message_id = f"tg:{update_id}"

        callback_query = payload.get("callback_query")
        if isinstance(callback_query, Mapping):
            cb_message = callback_query.get("message") or {}
            chat = cb_message.get("chat") if isinstance(cb_message, Mapping) else {}
            sender = callback_query.get("from") or {}
            chat_id = (
                chat.get("id")
                if isinstance(chat, Mapping) and chat.get("id") is not None
                else (sender.get("id") if isinstance(sender, Mapping) else None)
            )
            action_id = str(callback_query.get("data") or "").strip()
            if chat_id is None or not action_id:
                return []

            raw_date = cb_message.get("date") if isinstance(cb_message, Mapping) else None
            return [
                (
                    "",
                    CanonicalEvent(
                        channel=self.channel_name,
                        external_user_id=str(chat_id),
                        message_id=message_id,
                        event_type="action",
                        action_id=action_id,
                        timestamp=str(raw_date) if raw_date is not None else None,
                    ),
                )
            ]

        message = payload.get("message")
        if not isinstance(message, Mapping):
            return []

        chat = message.get("chat")
        if not isinstance(chat, Mapping) or chat.get("id") is None:
            return []

        chat_id = str(chat["id"])
        raw_date = message.get("date")
        timestamp = str(raw_date) if raw_date is not None else None

        text = message.get("text")
        if isinstance(text, str):
            return [
                (
                    "",
                    CanonicalEvent(
                        channel=self.channel_name,
                        external_user_id=chat_id,
                        message_id=message_id,
                        event_type="text",
                        text=text,
                        timestamp=timestamp,
                    ),
                )
            ]

        if any(key in message for key in USER_NON_TEXT_KEYS):
            return [
                (
                    "",
                    CanonicalEvent(
                        channel=self.channel_name,
                        external_user_id=chat_id,
                        message_id=message_id,
                        event_type="unsupported",
                        timestamp=timestamp,
                    ),
                )
            ]

        return []

    def build_media_requests(
        self,
        response: CanonicalResponse,
    ) -> list[tuple[str, dict[str, Any]]]:
        requests: list[tuple[str, dict[str, Any]]] = []
        for item in (response.media or [])[:MAX_MEDIA_ITEMS]:
            if not isinstance(item, Mapping):
                continue

            media_type = str(item.get("type") or "image").strip().lower()
            method_spec = MEDIA_METHODS.get(media_type)
            if method_spec is None:
                continue

            tg_file_id = str(item.get("tg_file_id") or "").strip()
            media_url = str(item.get("url") or "").strip()
            media_ref = tg_file_id or media_url
            if not media_ref:
                continue

            method_name, field_name = method_spec
            body: dict[str, Any] = {
                "chat_id": response.recipient_id,
                field_name: media_ref,
            }
            caption = str(item.get("caption") or "").strip()
            if caption:
                body["caption"] = _truncate(
                    _format_telegram_html(caption),
                    MAX_CAPTION_LEN,
                )
                body["parse_mode"] = "HTML"

            requests.append((method_name, body))

        return requests

    def build_send_message_payload(
        self,
        response: CanonicalResponse,
    ) -> dict[str, Any]:
        body_parts = [_format_telegram_html(response.text)]
        card_lines: list[str] = []
        keyboard_rows: list[list[dict[str, str]]] = []

        for item in response.actions:
            callback_data = _fit_callback_data(item.id)
            if not callback_data:
                continue

            is_card_item = bool(item.description) and (
                item.id.startswith("v:")
                or (
                    bool(item.section)
                    and not item.id.startswith(("p:", "flt:", "nav:"))
                )
            )
            if is_card_item:
                escaped_title = html.escape(item.title, quote=False)
                escaped_desc = html.escape(item.description, quote=False)
                card_lines.append(f"• <b>{escaped_title}</b>\n  {escaped_desc}")
                button_text = _truncate(item.title, MAX_BUTTON_LABEL_LEN)
            elif item.description and item.id.startswith(("flt:", "bk:")):
                button_text = _truncate(
                    f"{item.title} ({item.description})",
                    MAX_BUTTON_LABEL_LEN,
                )
            else:
                button_text = _truncate(item.title, MAX_BUTTON_LABEL_LEN)

            keyboard_rows.append(
                [
                    {
                        "text": button_text,
                        "callback_data": callback_data,
                    }
                ]
            )

        if card_lines:
            body_parts.append("\n".join(card_lines))

        full_text = _truncate("\n\n".join(part for part in body_parts if part), MAX_TEXT_LEN)
        payload: dict[str, Any] = {
            "chat_id": response.recipient_id,
            "text": full_text or " ",
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if keyboard_rows:
            payload["reply_markup"] = {"inline_keyboard": keyboard_rows}

        return payload

    def _get_bot_token(self, account) -> str:
        credentials = account.get_credentials()
        bot_token = str(
            credentials.get("bot_token") or credentials.get("access_token") or ""
        ).strip()
        if not bot_token:
            raise ValueError(
                f"Telegram bot_token is missing for channel account {account.id}."
            )
        return bot_token

    def _build_api_url(self, bot_token: str, method: str) -> str:
        base_url = getattr(
            settings,
            "TELEGRAM_API_BASE_URL",
            "https://api.telegram.org",
        ).rstrip("/")
        return f"{base_url}/bot{bot_token}/{method}"

    def _post_method(
        self,
        client: httpx.Client,
        bot_token: str,
        method: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        url = self._build_api_url(bot_token, method)
        resp = client.post(url, json=payload, timeout=15.0)
        resp.raise_for_status()
        return resp.json()

    def send_response(self, account, response: CanonicalResponse) -> dict[str, Any]:
        bot_token = self._get_bot_token(account)
        media_requests = self.build_media_requests(response)
        message_payload = self.build_send_message_payload(response)

        if self._http_client is not None:
            for method_name, media_payload in media_requests:
                self._post_method(self._http_client, bot_token, method_name, media_payload)
            return self._post_method(
                self._http_client,
                bot_token,
                "sendMessage",
                message_payload,
            )

        with httpx.Client(timeout=15.0) as client:
            for method_name, media_payload in media_requests:
                self._post_method(client, bot_token, method_name, media_payload)
            return self._post_method(client, bot_token, "sendMessage", message_payload)

    def answer_callback_query(
        self,
        account,
        callback_query_id: str,
    ) -> dict[str, Any]:
        bot_token = self._get_bot_token(account)
        payload = {"callback_query_id": callback_query_id}

        if self._http_client is not None:
            return self._post_method(
                self._http_client,
                bot_token,
                "answerCallbackQuery",
                payload,
            )

        with httpx.Client(timeout=10.0) as client:
            return self._post_method(client, bot_token, "answerCallbackQuery", payload)
