# File: bot_engine/auth.py
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
import hashlib
import hmac
import math
import secrets
from typing import Any

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from bot_engine.models import ChatSession, Contact
from bot_engine.normalizers import (
    normalize_email,
    normalize_phone_e164,
    parse_otp_code,
)
from catalog.models import Interaction

WORKFLOW_TYPE_MEMBERSHIP = "membership_auth"
STEP_AWAITING_IDENTIFIER = "awaiting_identifier"
STEP_AWAITING_OTP = "awaiting_otp"
OTP_CODE_LENGTH = 6


class UnsupportedOtpChannelError(Exception):
    pass


class OtpSender(ABC):
    @abstractmethod
    def supports(self, identifier_type: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def send_otp(
        self,
        *,
        identifier_type: str,
        identifier: str,
        code: str,
        tenant_name: str,
        ttl_seconds: int,
    ) -> None:
        raise NotImplementedError


class EmailOtpSender(OtpSender):
    def supports(self, identifier_type: str) -> bool:
        return identifier_type == "email"

    def send_otp(
        self,
        *,
        identifier_type: str,
        identifier: str,
        code: str,
        tenant_name: str,
        ttl_seconds: int,
    ) -> None:
        if not self.supports(identifier_type):
            raise UnsupportedOtpChannelError(
                f"EmailOtpSender does not support '{identifier_type}'."
            )

        ttl_minutes = max(1, ttl_seconds // 60)
        subject = f"کد تایید ورود به {tenant_name}"
        message = (
            f"کد یک‌بارمصرف شما برای ورود به حساب کاربری در {tenant_name}:\n\n"
            f"{code}\n\n"
            f"این کد تا {ttl_minutes} دقیقه معتبر است."
        )
        send_mail(
            subject=subject,
            message=message,
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@dialogmate.local"),
            recipient_list=[identifier],
            fail_silently=False,
        )


def default_otp_sender() -> OtpSender:
    return EmailOtpSender()


@dataclass(frozen=True)
class OtpResendResult:
    ok: bool
    status: str
    workflow: dict[str, Any] | None
    wait_seconds: int = 0


@dataclass(frozen=True)
class OtpVerifyResult:
    ok: bool
    status: str
    workflow: dict[str, Any] | None
    remaining_attempts: int = 0


def parse_member_identifier(
    raw_text: str,
    *,
    default_country_code: str | None = None,
) -> tuple[str, str] | None:
    email = normalize_email(raw_text)
    if email is not None:
        return "email", email

    country_code = default_country_code or getattr(
        settings,
        "OTP_DEFAULT_COUNTRY_CODE",
        "+49",
    )
    phone = normalize_phone_e164(raw_text, default_country_code=country_code)
    if phone is not None:
        return "phone", phone

    return None


def compute_otp_hash(
    *,
    code: str,
    salt: str,
    session_id: int,
    identifier: str,
) -> str:
    secret_key = str(settings.SECRET_KEY).encode("utf-8")
    message = f"{session_id}:{identifier}:{salt}:{code}".encode("utf-8")
    return hmac.new(secret_key, message, hashlib.sha256).hexdigest()


def build_awaiting_identifier_workflow() -> dict[str, Any]:
    return {
        "type": WORKFLOW_TYPE_MEMBERSHIP,
        "step": STEP_AWAITING_IDENTIFIER,
    }


def start_otp_challenge(
    *,
    session: ChatSession,
    identifier_type: str,
    identifier: str,
    tenant_name: str,
    otp_sender: OtpSender | None = None,
    resends: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    sender = otp_sender or default_otp_sender()
    if not sender.supports(identifier_type):
        raise UnsupportedOtpChannelError(
            f"OTP delivery is not configured for identifier type '{identifier_type}'."
        )

    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    ttl_seconds = max(30, int(getattr(settings, "OTP_TTL_SECONDS", 300)))
    cooldown_seconds = max(5, int(getattr(settings, "OTP_RESEND_COOLDOWN_SECONDS", 60)))
    max_attempts = max(1, int(getattr(settings, "OTP_MAX_ATTEMPTS", 5)))
    max_resends = max(0, int(getattr(settings, "OTP_MAX_RESENDS", 3)))

    raw_code = f"{secrets.randbelow(10 ** OTP_CODE_LENGTH):0{OTP_CODE_LENGTH}d}"
    salt = secrets.token_hex(16)
    code_hash = compute_otp_hash(
        code=raw_code,
        salt=salt,
        session_id=session.id,
        identifier=identifier,
    )

    sender.send_otp(
        identifier_type=identifier_type,
        identifier=identifier,
        code=raw_code,
        tenant_name=tenant_name,
        ttl_seconds=ttl_seconds,
    )

    return {
        "type": WORKFLOW_TYPE_MEMBERSHIP,
        "step": STEP_AWAITING_OTP,
        "identifier_type": identifier_type,
        "identifier": identifier,
        "code_hash": code_hash,
        "salt": salt,
        "expires_at": (current_utc + timedelta(seconds=ttl_seconds)).isoformat(),
        "resend_available_at": (
            current_utc + timedelta(seconds=cooldown_seconds)
        ).isoformat(),
        "attempts": 0,
        "max_attempts": max_attempts,
        "resends": resends,
        "max_resends": max_resends,
    }


def resend_otp_challenge(
    *,
    session: ChatSession,
    workflow: Mapping[str, Any],
    tenant_name: str,
    otp_sender: OtpSender | None = None,
    now: datetime | None = None,
) -> OtpResendResult:
    if (
        workflow.get("type") != WORKFLOW_TYPE_MEMBERSHIP
        or workflow.get("step") != STEP_AWAITING_OTP
    ):
        return OtpResendResult(ok=False, status="not_active", workflow=None)

    identifier_type = str(workflow.get("identifier_type") or "")
    identifier = str(workflow.get("identifier") or "")
    if not identifier_type or not identifier:
        return OtpResendResult(ok=False, status="not_active", workflow=None)

    resends = int(workflow.get("resends") or 0)
    max_resends = int(workflow.get("max_resends") or getattr(settings, "OTP_MAX_RESENDS", 3))
    if resends >= max_resends:
        return OtpResendResult(
            ok=False,
            status="max_resends",
            workflow=dict(workflow),
        )

    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    raw_available = workflow.get("resend_available_at")
    available_dt = parse_datetime(raw_available) if isinstance(raw_available, str) else None
    if available_dt is not None:
        available_utc = available_dt.astimezone(dt_timezone.utc)
        if current_utc < available_utc:
            wait_seconds = max(1, math.ceil((available_utc - current_utc).total_seconds()))
            return OtpResendResult(
                ok=False,
                status="cooldown",
                workflow=dict(workflow),
                wait_seconds=wait_seconds,
            )

    new_workflow = start_otp_challenge(
        session=session,
        identifier_type=identifier_type,
        identifier=identifier,
        tenant_name=tenant_name,
        otp_sender=otp_sender,
        resends=resends + 1,
        now=current_utc,
    )
    return OtpResendResult(ok=True, status="sent", workflow=new_workflow)


def verify_otp_submission(
    *,
    session: ChatSession,
    workflow: Mapping[str, Any],
    raw_code: str,
    now: datetime | None = None,
) -> OtpVerifyResult:
    if (
        workflow.get("type") != WORKFLOW_TYPE_MEMBERSHIP
        or workflow.get("step") != STEP_AWAITING_OTP
    ):
        return OtpVerifyResult(ok=False, status="not_active", workflow=None)

    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    raw_expires = workflow.get("expires_at")
    expires_dt = parse_datetime(raw_expires) if isinstance(raw_expires, str) else None
    if expires_dt is None or current_utc > expires_dt.astimezone(dt_timezone.utc):
        return OtpVerifyResult(ok=False, status="expired", workflow=None)

    attempts = int(workflow.get("attempts") or 0)
    max_attempts = int(
        workflow.get("max_attempts") or getattr(settings, "OTP_MAX_ATTEMPTS", 5)
    )
    if attempts >= max_attempts:
        return OtpVerifyResult(ok=False, status="locked", workflow=None)

    code = parse_otp_code(raw_code, length=OTP_CODE_LENGTH)
    if code is None:
        return OtpVerifyResult(
            ok=False,
            status="invalid_format",
            workflow=dict(workflow),
            remaining_attempts=max_attempts - attempts,
        )

    identifier = str(workflow.get("identifier") or "")
    salt = str(workflow.get("salt") or "")
    stored_hash = str(workflow.get("code_hash") or "")
    expected_hash = compute_otp_hash(
        code=code,
        salt=salt,
        session_id=session.id,
        identifier=identifier,
    )

    if hmac.compare_digest(stored_hash, expected_hash):
        return OtpVerifyResult(
            ok=True,
            status="verified",
            workflow=None,
            remaining_attempts=max_attempts - attempts,
        )

    updated = dict(workflow)
    updated["attempts"] = attempts + 1
    remaining = max(0, max_attempts - updated["attempts"])
    if remaining == 0:
        return OtpVerifyResult(
            ok=False,
            status="locked",
            workflow=None,
            remaining_attempts=0,
        )

    return OtpVerifyResult(
        ok=False,
        status="invalid_code",
        workflow=updated,
        remaining_attempts=remaining,
    )


def merge_contacts(source_contact_id: int, target_contact_id: int) -> Contact:
    with transaction.atomic():
        if source_contact_id == target_contact_id:
            target = Contact.objects.select_for_update().get(pk=target_contact_id)
            if not target.is_member:
                target.is_member = True
                target.save(update_fields=["is_member", "updated_at"])
            return target

        # Lock both contacts in deterministic ascending PK order to prevent deadlocks.
        locked = {
            contact.id: contact
            for contact in Contact.objects.select_for_update()
            .filter(id__in=[source_contact_id, target_contact_id])
            .order_by("id")
        }
        source = locked[source_contact_id]
        target = locked[target_contact_id]

        ChatSession.objects.filter(contact_id=source.id).update(contact_id=target.id)

        # Remove duplicate favorites on source before transferring to respect uq_interaction_contact_offering_favorite.
        target_fav_offering_ids = list(
            Interaction.objects.filter(
                contact_id=target.id,
                kind=Interaction.Kind.FAVORITE,
                offering_id__isnull=False,
            ).values_list("offering_id", flat=True)
        )
        if target_fav_offering_ids:
            Interaction.objects.filter(
                contact_id=source.id,
                kind=Interaction.Kind.FAVORITE,
                offering_id__in=target_fav_offering_ids,
            ).delete()

        Interaction.objects.filter(contact_id=source.id).update(contact_id=target.id)

        merged_full_name = target.full_name or source.full_name
        merged_phone = target.phone or source.phone
        merged_email = target.email or source.email

        consent_candidates = [dt for dt in (target.consent_at, source.consent_at) if dt is not None]
        merged_consent_at = min(consent_candidates) if consent_candidates else None

        pause_candidates = [
            dt for dt in (target.bot_paused_until, source.bot_paused_until) if dt is not None
        ]
        merged_paused_until = max(pause_candidates) if pause_candidates else None

        # Delete source before saving target so unique constraints on phone/email cannot collide.
        source.delete()

        target.full_name = merged_full_name
        target.phone = merged_phone
        target.email = merged_email
        target.consent_at = merged_consent_at
        target.bot_paused_until = merged_paused_until
        target.is_member = True
        target.save(
            update_fields=[
                "full_name",
                "phone",
                "email",
                "consent_at",
                "bot_paused_until",
                "is_member",
                "updated_at",
            ]
        )
        return target


def complete_membership_login(
    session: ChatSession,
    *,
    identifier_type: str,
    identifier: str,
) -> tuple[Contact, bool]:
    if identifier_type not in ("email", "phone"):
        raise ValueError(f"Unsupported identifier_type: {identifier_type!r}")

    with transaction.atomic():
        lookup = {identifier_type: identifier}
        existing = Contact.objects.select_for_update().filter(**lookup).first()

        if existing is not None and existing.id != session.contact_id:
            merged_contact = merge_contacts(session.contact_id, existing.id)
            session.contact = merged_contact
            return merged_contact, True

        contact = Contact.objects.select_for_update().get(pk=session.contact_id)
        setattr(contact, identifier_type, identifier)
        contact.is_member = True
        contact.save(update_fields=[identifier_type, "is_member", "updated_at"])
        session.contact = contact
        return contact, False


def logout_session(session: ChatSession) -> Contact:
    with transaction.atomic():
        preserved_consent = session.contact.consent_at
        guest_contact = Contact.objects.create(
            consent_at=preserved_consent,
            is_member=False,
        )
        session.contact = guest_contact
        session.save(update_fields=["contact", "updated_at"])
        return guest_contact
