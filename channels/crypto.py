# File: channels/crypto.py
import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _get_fernet() -> Fernet:
    key = getattr(settings, "CHANNEL_ENCRYPTION_KEY", "")
    if not key:
        raise ImproperlyConfigured(
            "CHANNEL_ENCRYPTION_KEY must be configured before encrypting or decrypting credentials."
        )
    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise ImproperlyConfigured("CHANNEL_ENCRYPTION_KEY is not a valid Fernet key.") from exc


def encrypt_text(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_text(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt stored credential.") from exc


def encrypt_json(data: dict) -> str:
    if not data:
        return ""
    serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return encrypt_text(serialized)


def decrypt_json(ciphertext: str) -> dict:
    if not ciphertext:
        return {}
    raw = decrypt_text(ciphertext)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Decrypted credentials payload must be a JSON object.")
    return parsed
