# File: channels/adapters/__init__.py
from channels.adapters.base import (
    ActionItem,
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)
from channels.adapters.whatsapp import WhatsAppAdapter

__all__ = [
    "ActionItem",
    "BaseChannelAdapter",
    "CanonicalEvent",
    "CanonicalResponse",
    "WhatsAppAdapter",
]
