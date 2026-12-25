# File: channels/adapters/whatsapp.py
from collections import OrderedDict
from collections.abc import Mapping
import hashlib
import hmac
import json
from typing import Any

from django.conf import settings
import httpx

from channels.adapters.base import (
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)

MAX_REPLY_BUTTONS = 3
MAX_BUTTON_TITLE_LEN = 20
MAX_LIST_ROWS = 10
MAX_LIST_ROW_TITLE_LEN = 24
MAX_LIST_ROW_DESC_LEN = 72
MAX_SECTION_TITLE_LEN = 24
MAX_MEDIA_ITEMS = 10
MAX_MEDIA_CAPTION_LEN = 1024
SUPPORTED_MEDIA_TYPES = frozenset({"image", "document", "video"})


def _truncate(value: str, limit: int) -> str:
    text = (value or "").strip()
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return f"{text[: limit - 1]}…"


class WhatsAppAdapter(BaseChannelAdapter):
    channel_name = "whatsapp"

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

        signature_header = (
            headers.get("X-Hub-Signature-256")
            or headers.get("x-hub-signature-256")
            or ""
        )
        if not signature_header.startswith("sha256="):
            return False

        provided_digest = signature_header.split("=", 1)[1].strip()
        expected_digest = hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(provided_digest, expected_digest)

    def parse_webhook_payload(
        self,
        payload: dict[str, Any],
    ) -> list[tuple[str, CanonicalEvent]]:
        events: list[tuple[str, CanonicalEvent]] = []
        entries = payload.get("entry")
        if not isinstance(entries, list):
            return events

        for entry in entries:
            changes = entry.get("changes") if isinstance(entry, dict) else None
            if not isinstance(changes, list):
                continue

            for change in changes:
                if not isinstance(change, dict):
                    continue
                value = change.get("value")
                if not isinstance(value, dict):
                    continue

                metadata = value.get("metadata") or {}
                phone_number_id = str(metadata.get("phone_number_id") or "").strip()
                messages = value.get("messages")
                if not phone_number_id or not isinstance(messages, list):
                    continue

                for msg in messages:
                    parsed = self._parse_single_message(msg)
                    if parsed is not None:
                        events.append((phone_number_id, parsed))

        return events

    def _parse_single_message(self, msg: Any) -> CanonicalEvent | None:
        if not isinstance(msg, dict):
            return None

        message_id = str(msg.get("id") or "").strip()
        sender_id = str(msg.get("from") or "").strip()
        if not message_id or not sender_id:
            return None

        timestamp = str(msg.get("timestamp")) if msg.get("timestamp") is not None else None
        msg_type = str(msg.get("type") or "")

        if msg_type == "text":
            body = (msg.get("text") or {}).get("body")
            return CanonicalEvent(
                channel=self.channel_name,
                external_user_id=sender_id,
                message_id=message_id,
                event_type="text",
                text=str(body) if body is not None else "",
                timestamp=timestamp,
            )

        if msg_type == "interactive":
            interactive = msg.get("interactive") or {}
            interactive_type = interactive.get("type")

            if interactive_type in ("button_reply", "list_reply"):
                reply = interactive.get(interactive_type) or {}
                return CanonicalEvent(
                    channel=self.channel_name,
                    external_user_id=sender_id,
                    message_id=message_id,
                    event_type="action",
                    text=reply.get("title"),
                    action_id=str(reply.get("id") or ""),
                    timestamp=timestamp,
                )

            if interactive_type == "nfm_reply":
                nfm = interactive.get("nfm_reply") or {}
                raw_json = nfm.get("response_json")
                form_data: dict[str, Any] = {}
                if isinstance(raw_json, str) and raw_json.strip():
                    try:
                        decoded = json.loads(raw_json)
                        if isinstance(decoded, dict):
                            form_data = decoded
                    except json.JSONDecodeError:
                        form_data = {}
                return CanonicalEvent(
                    channel=self.channel_name,
                    external_user_id=sender_id,
                    message_id=message_id,
                    event_type="flow",
                    form_data=form_data,
                    timestamp=timestamp,
                )

        if msg_type == "button":
            button = msg.get("button") or {}
            return CanonicalEvent(
                channel=self.channel_name,
                external_user_id=sender_id,
                message_id=message_id,
                event_type="action",
                text=button.get("text"),
                action_id=str(button.get("payload") or ""),
                timestamp=timestamp,
            )

        return CanonicalEvent(
            channel=self.channel_name,
            external_user_id=sender_id,
            message_id=message_id,
            event_type="unsupported",
            timestamp=timestamp,
        )

    def build_api_payload(self, response: CanonicalResponse) -> dict[str, Any]:
        base = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": response.recipient_id,
        }

        if isinstance(response.template, Mapping) and response.template.get("name"):
            raw_lang = response.template.get("language_code")
            if not raw_lang:
                lang_field = response.template.get("language")
                if isinstance(lang_field, Mapping):
                    raw_lang = lang_field.get("code")
                else:
                    raw_lang = lang_field
            language_code = str(raw_lang or "fa").strip()

            template_body: dict[str, Any] = {
                "name": str(response.template["name"]).strip(),
                "language": {"code": language_code},
            }
            raw_components = response.template.get("components")
            if isinstance(raw_components, list) and raw_components:
                template_body["components"] = list(raw_components)

            return {
                **base,
                "type": "template",
                "template": template_body,
            }

        if isinstance(response.flow, Mapping) and response.flow.get("flow_id"):
            flow_params: dict[str, Any] = {
                "flow_message_version": str(response.flow.get("version") or "3"),
                "flow_token": str(response.flow.get("flow_token") or ""),
                "flow_id": str(response.flow["flow_id"]),
                "flow_cta": _truncate(
                    str(response.flow.get("cta") or "باز کردن فرم"),
                    MAX_BUTTON_TITLE_LEN,
                ),
                "flow_action": str(response.flow.get("action") or "navigate"),
            }
            if response.flow.get("mode"):
                flow_params["mode"] = str(response.flow["mode"])
            if isinstance(response.flow.get("action_payload"), Mapping):
                flow_params["flow_action_payload"] = dict(
                    response.flow["action_payload"]
                )

            interactive_body: dict[str, Any] = {
                "type": "flow",
                "body": {"text": response.text},
                "action": {
                    "name": "flow",
                    "parameters": flow_params,
                },
            }
            if response.flow.get("header"):
                interactive_body["header"] = {
                    "type": "text",
                    "text": str(response.flow["header"]),
                }
            if response.flow.get("footer"):
                interactive_body["footer"] = {
                    "text": str(response.flow["footer"]),
                }

            return {
                **base,
                "type": "interactive",
                "interactive": interactive_body,
            }

        actions = response.actions
        if not actions:
            return {
                **base,
                "type": "text",
                "text": {
                    "preview_url": False,
                    "body": response.text,
                },
            }

        has_sections = any(bool(item.section) for item in actions)
        if len(actions) <= MAX_REPLY_BUTTONS and not has_sections:
            return {
                **base,
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "body": {"text": response.text},
                    "action": {
                        "buttons": [
                            {
                                "type": "reply",
                                "reply": {
                                    "id": item.id,
                                    "title": _truncate(item.title, MAX_BUTTON_TITLE_LEN),
                                },
                            }
                            for item in actions
                        ]
                    },
                },
            }

        grouped: OrderedDict[str, list[dict[str, str]]] = OrderedDict()
        for item in actions[:MAX_LIST_ROWS]:
            section_title = _truncate(item.section or "گزینه‌ها", MAX_SECTION_TITLE_LEN)
            row: dict[str, str] = {
                "id": item.id,
                "title": _truncate(item.title, MAX_LIST_ROW_TITLE_LEN),
            }
            if item.description:
                row["description"] = _truncate(item.description, MAX_LIST_ROW_DESC_LEN)
            grouped.setdefault(section_title, []).append(row)

        return {
            **base,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": response.text},
                "action": {
                    "button": _truncate(response.list_button_label, MAX_BUTTON_TITLE_LEN),
                    "sections": [
                        {"title": title, "rows": rows}
                        for title, rows in grouped.items()
                    ],
                },
            },
        }

    def build_media_payloads(self, response: CanonicalResponse) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        for item in (response.media or [])[:MAX_MEDIA_ITEMS]:
            if not isinstance(item, Mapping):
                continue

            media_type = str(item.get("type") or "image").strip().lower()
            if media_type not in SUPPORTED_MEDIA_TYPES:
                continue

            wa_media_id = str(item.get("wa_media_id") or "").strip()
            media_url = str(item.get("url") or "").strip()
            if not wa_media_id and not media_url:
                continue

            media_body: dict[str, str] = {}
            if wa_media_id:
                media_body["id"] = wa_media_id
            else:
                media_body["link"] = media_url

            caption = str(item.get("caption") or "").strip()
            if caption:
                media_body["caption"] = _truncate(caption, MAX_MEDIA_CAPTION_LEN)

            filename = str(item.get("filename") or "").strip()
            if media_type == "document" and filename:
                media_body["filename"] = filename

            payloads.append(
                {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": response.recipient_id,
                    "type": media_type,
                    media_type: media_body,
                }
            )

        return payloads

    def _post_payload(
        self,
        client: httpx.Client,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        resp = client.post(url, json=payload, headers=headers, timeout=15.0)
        resp.raise_for_status()
        return resp.json()

    def send_response(self, account, response: CanonicalResponse) -> dict[str, Any]:
        credentials = account.get_credentials()
        access_token = credentials.get("access_token", "")
        if not access_token:
            raise ValueError(
                f"WhatsApp access_token is missing for channel account {account.id}."
            )

        api_version = getattr(settings, "WHATSAPP_GRAPH_API_VERSION", "v21.0")
        url = f"https://graph.facebook.com/{api_version}/{account.external_account_id}/messages"
        media_payloads = self.build_media_payloads(response)
        main_payload = self.build_api_payload(response)
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        # Send media attachments before the interactive detail message so action buttons stay last.
        if self._http_client is not None:
            for media_payload in media_payloads:
                self._post_payload(self._http_client, url, headers, media_payload)
            return self._post_payload(self._http_client, url, headers, main_payload)

        with httpx.Client(timeout=15.0) as client:
            for media_payload in media_payloads:
                self._post_payload(client, url, headers, media_payload)
            return self._post_payload(client, url, headers, main_payload)
