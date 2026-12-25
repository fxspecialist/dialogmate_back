# File: channels/adapters/__init__.py
from channels.adapters.base import (
    ActionItem,
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)
from channels.adapters.instagram import InstagramAdapter
from channels.adapters.telegram import TelegramAdapter
from channels.adapters.whatsapp import WhatsAppAdapter

__all__ = [
    "ActionItem",
    "BaseChannelAdapter",
    "CanonicalEvent",
    "CanonicalResponse",
    "InstagramAdapter",
    "TelegramAdapter",
    "WhatsAppAdapter",
]
