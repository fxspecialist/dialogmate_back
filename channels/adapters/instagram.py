# File: channels/adapters/instagram.py
from collections.abc import Mapping
import hashlib
import hmac
import re
from typing import Any

from django.conf import settings
import httpx

from channels.adapters.base import (
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)

MAX_TEXT_LEN = 1000
MAX_QUICK_REPLIES = 13
MAX_QUICK_REPLY_TITLE_LEN = 20
MAX_QUICK_REPLY_PAYLOAD_LEN = 1000
MAX_MEDIA_ITEMS = 10
SUPPORTED_ATTACHMENT_TYPES = frozenset({"image", "video"})

BOLD_MARKDOWN_RE = re.compile(r"\*([^*\n]+)\*")


def _truncate(value: str, limit: int) -> str:
    text = (value or "").strip()
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return f"{text[: limit - 1]}…"


def _strip_bold_markdown(text: str) -> str:
    return BOLD_MARKDOWN_RE.sub(r"\1", text or "")


class InstagramAdapter(BaseChannelAdapter):
    channel_name = "instagram"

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
            if not isinstance(entry, Mapping):
                continue

            ig_account_id = str(entry.get("id") or "").strip()
            messaging = entry.get("messaging")
            if not ig_account_id or not isinstance(messaging, list):
                continue

            for item in messaging:
                parsed = self._parse_messaging_item(ig_account_id, item)
                if parsed is not None:
                    events.append((ig_account_id, parsed))

        return events

    def _parse_messaging_item(
        self,
        ig_account_id: str,
        item: Any,
    ) -> CanonicalEvent | None:
        if not isinstance(item, Mapping):
            return None

        sender = item.get("sender")
        if not isinstance(sender, Mapping):
            return None

        sender_id = str(sender.get("id") or "").strip()
        # Prevent self-reply loops when Meta echoes outbound messages back.
        if not sender_id or sender_id == ig_account_id:
            return None

        raw_ts = item.get("timestamp")
        timestamp = str(raw_ts) if raw_ts is not None else None

        message = item.get("message")
        if isinstance(message, Mapping):
            if message.get("is_echo") or message.get("is_deleted"):
                return None

            mid = str(message.get("mid") or "").strip()
            if not mid:
                return None

            quick_reply = message.get("quick_reply")
            if isinstance(quick_reply, Mapping):
                qr_payload = str(quick_reply.get("payload") or "").strip()
                if qr_payload:
                    return CanonicalEvent(
                        channel=self.channel_name,
                        external_user_id=sender_id,
                        message_id=mid,
                        event_type="action",
                        text=str(message.get("text")) if message.get("text") is not None else None,
                        action_id=qr_payload,
                        timestamp=timestamp,
                    )

            text = message.get("text")
            if isinstance(text, str):
                return CanonicalEvent(
                    channel=self.channel_name,
                    external_user_id=sender_id,
                    message_id=mid,
                    event_type="text",
                    text=text,
                    timestamp=timestamp,
                )

            attachments = message.get("attachments")
            if isinstance(attachments, list) and attachments:
                return CanonicalEvent(
                    channel=self.channel_name,
                    external_user_id=sender_id,
                    message_id=mid,
                    event_type="unsupported",
                    timestamp=timestamp,
                )

            return None

        postback = item.get("postback")
        if isinstance(postback, Mapping):
            action_id = str(postback.get("payload") or "").strip()
            if not action_id:
                return None

            mid = str(postback.get("mid") or "").strip()
            if not mid:
                mid = f"ig_pb:{ig_account_id}:{sender_id}:{timestamp or ''}:{action_id}"

            title = postback.get("title")
            return CanonicalEvent(
                channel=self.channel_name,
                external_user_id=sender_id,
                message_id=mid,
                event_type="action",
                text=str(title) if title is not None else None,
                action_id=action_id,
                timestamp=timestamp,
            )

        return None

    def build_media_payloads(
        self,
        response: CanonicalResponse,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        attachment_payloads: list[dict[str, Any]] = []
        document_links: list[str] = []

        for item in (response.media or [])[:MAX_MEDIA_ITEMS]:
            if not isinstance(item, Mapping):
                continue

            media_type = str(item.get("type") or "image").strip().lower()
            media_url = str(item.get("url") or "").strip()
            caption = str(item.get("caption") or "").strip()

            if media_type == "document":
                # Instagram DM API does not support direct PDF/document attachments.
                if media_url:
                    line = f"{caption}: {media_url}" if caption else media_url
                    document_links.append(line)
                continue

            if media_type not in SUPPORTED_ATTACHMENT_TYPES:
                continue

            ig_attachment_id = str(item.get("ig_attachment_id") or "").strip()
            if not ig_attachment_id and not media_url:
                continue

            if ig_attachment_id:
                inner_payload: dict[str, Any] = {"attachment_id": ig_attachment_id}
            else:
                inner_payload = {"url": media_url, "is_reusable": True}

            attachment_payloads.append(
                {
                    "recipient": {"id": response.recipient_id},
                    "message": {
                        "attachment": {
                            "type": media_type,
                            "payload": inner_payload,
                        }
                    },
                }
            )

        return attachment_payloads, document_links

    def build_message_payload(
        self,
        response: CanonicalResponse,
        *,
        extra_links: list[str] | None = None,
    ) -> dict[str, Any]:
        body_parts: list[str] = []
        base_text = _strip_bold_markdown(response.text).strip()
        if base_text:
            body_parts.append(base_text)

        card_lines: list[str] = []
        quick_replies: list[dict[str, str]] = []

        for item in response.actions[:MAX_QUICK_REPLIES]:
            action_id = (item.id or "").strip()
            if not action_id:
                continue

            is_card_item = bool(item.description) and (
                action_id.startswith("v:")
                or (
                    bool(item.section)
                    and not action_id.startswith(("p:", "flt:", "nav:"))
                )
            )
            if is_card_item:
                card_lines.append(f"• {item.title}\n  {item.description}")

            quick_replies.append(
                {
                    "content_type": "text",
                    "title": _truncate(item.title, MAX_QUICK_REPLY_TITLE_LEN),
                    "payload": action_id[:MAX_QUICK_REPLY_PAYLOAD_LEN],
                }
            )

        if card_lines:
            body_parts.append("\n".join(card_lines))

        if extra_links:
            body_parts.append("\n".join(extra_links))

        full_text = _truncate("\n\n".join(body_parts), MAX_TEXT_LEN)
        message_body: dict[str, Any] = {"text": full_text or " "}
        if quick_replies:
            message_body["quick_replies"] = quick_replies

        return {
            "recipient": {"id": response.recipient_id},
            "message": message_body,
        }

    def _get_access_token(self, account) -> str:
        credentials = account.get_credentials()
        token = str(
            credentials.get("access_token")
            or credentials.get("page_access_token")
            or ""
        ).strip()
        if not token:
            raise ValueError(
                f"Instagram access_token is missing for channel account {account.id}."
            )
        return token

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
        access_token = self._get_access_token(account)
        api_version = getattr(settings, "INSTAGRAM_GRAPH_API_VERSION", "v21.0")
        url = f"https://graph.facebook.com/{api_version}/{account.external_account_id}/messages"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        media_payloads, document_links = self.build_media_payloads(response)
        main_payload = self.build_message_payload(response, extra_links=document_links)

        if self._http_client is not None:
            for media_payload in media_payloads:
                self._post_payload(self._http_client, url, headers, media_payload)
            return self._post_payload(self._http_client, url, headers, main_payload)

        with httpx.Client(timeout=15.0) as client:
            for media_payload in media_payloads:
                self._post_payload(client, url, headers, media_payload)
            return self._post_payload(client, url, headers, main_payload)
