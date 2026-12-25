# File: channels/adapters/base.py
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class CanonicalEvent:
    channel: str
    external_user_id: str
    message_id: str
    event_type: str
    text: str | None = None
    action_id: str | None = None
    form_data: dict[str, Any] | None = None
    timestamp: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CanonicalEvent":
        return cls(
            channel=str(data["channel"]),
            external_user_id=str(data["external_user_id"]),
            message_id=str(data["message_id"]),
            event_type=str(data["event_type"]),
            text=data.get("text"),
            action_id=data.get("action_id"),
            form_data=data.get("form_data"),
            timestamp=data.get("timestamp"),
        )


@dataclass(frozen=True)
class ActionItem:
    id: str
    title: str
    description: str = ""
    section: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ActionItem":
        return cls(
            id=str(data["id"]),
            title=str(data["title"]),
            description=str(data.get("description", "")),
            section=str(data.get("section", "")),
        )


@dataclass(frozen=True)
class CanonicalResponse:
    recipient_id: str
    text: str = ""
    actions: list[ActionItem] = field(default_factory=list)
    list_button_label: str = "انتخاب"
    media: list[dict[str, Any]] = field(default_factory=list)
    flow: dict[str, Any] | None = None
    template: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipient_id": self.recipient_id,
            "text": self.text,
            "actions": [item.to_dict() for item in self.actions],
            "list_button_label": self.list_button_label,
            "media": list(self.media),
            "flow": self.flow,
            "template": self.template,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CanonicalResponse":
        raw_actions = data.get("actions") or []
        return cls(
            recipient_id=str(data["recipient_id"]),
            text=str(data.get("text") or ""),
            actions=[ActionItem.from_dict(item) for item in raw_actions],
            list_button_label=str(data.get("list_button_label", "انتخاب")),
            media=list(data.get("media") or []),
            flow=data.get("flow"),
            template=data.get("template"),
        )


class BaseChannelAdapter(ABC):
    @abstractmethod
    def verify_signature(
        self,
        raw_body: bytes,
        headers: Mapping[str, str],
        secret: str,
    ) -> bool:
        raise NotImplementedError

    @abstractmethod
    def parse_webhook_payload(
        self,
        payload: dict[str, Any],
    ) -> list[tuple[str, CanonicalEvent]]:
        raise NotImplementedError

    @abstractmethod
    def send_response(self, account, response: CanonicalResponse) -> dict[str, Any]:
        raise NotImplementedError
