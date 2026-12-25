# File: catalog/booking.py
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError, transaction
from django.db.backends.postgresql.psycopg_any import DateTimeTZRange
from django.utils import timezone

from bot_engine.models import Contact
from catalog.models import Interaction, MenuNode, Offering

PERSIAN_WEEKDAYS = {
    0: "دوشنبه",
    1: "سه‌شنبه",
    2: "چهارشنبه",
    3: "پنج‌شنبه",
    4: "جمعه",
    5: "شنبه",
    6: "یکشنبه",
}

ACTIVE_BOOKING_STATUSES = (
    Interaction.Status.PENDING,
    Interaction.Status.CONFIRMED,
)


class SlotUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class BookingScheduleConfig:
    resource_key: str
    slot_duration_min: int
    workday_start: time
    workday_end: time
    working_weekdays: tuple[int, ...]
    days_ahead: int
    tz_name: str
    min_lead_minutes: int


@dataclass(frozen=True)
class TimeSlot:
    start: datetime
    end: datetime
    label: str
    epoch: int


@dataclass(frozen=True)
class AvailableDay:
    date_iso: str
    label: str
    slot_count: int


def _resolve_timezone(tz_name: str):
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone.get_default_timezone()


def _parse_hhmm(raw: str, fallback: time) -> time:
    try:
        hour_str, min_str = str(raw).strip().split(":", 1)
        return time(int(hour_str), int(min_str))
    except (TypeError, ValueError):
        return fallback


def resolve_schedule_config(
    offering: Offering,
    catalog_node: MenuNode | None = None,
) -> BookingScheduleConfig:
    node_booking = (
        (catalog_node.config or {}).get("booking")
        if catalog_node is not None and isinstance(catalog_node.config, dict)
        else None
    )
    attrs = offering.attributes if isinstance(offering.attributes, dict) else {}
    offering_booking = attrs.get("booking") if isinstance(attrs.get("booking"), dict) else {}

    merged: dict[str, Any] = {
        "resource_key": "default",
        "slot_duration_min": 60,
        "workday_start": "09:00",
        "workday_end": "17:00",
        "working_weekdays": [0, 1, 2, 3, 4],
        "days_ahead": 7,
        "timezone": "Europe/Berlin",
        "min_lead_minutes": 60,
    }
    if isinstance(node_booking, dict):
        merged.update({k: v for k, v in node_booking.items() if v is not None})
    merged.update({k: v for k, v in offering_booking.items() if v is not None})

    if attrs.get("resource_key"):
        merged["resource_key"] = str(attrs["resource_key"]).strip()
    if attrs.get("duration_min"):
        try:
            merged["slot_duration_min"] = int(attrs["duration_min"])
        except (TypeError, ValueError):
            pass

    duration = max(15, int(merged["slot_duration_min"]))
    days_ahead = max(1, min(30, int(merged["days_ahead"])))
    min_lead = max(0, int(merged["min_lead_minutes"]))

    raw_weekdays = merged.get("working_weekdays") or [0, 1, 2, 3, 4]
    weekdays = tuple(
        int(day) for day in raw_weekdays if isinstance(day, int) and 0 <= day <= 6
    ) or (0, 1, 2, 3, 4)

    return BookingScheduleConfig(
        resource_key=str(merged["resource_key"] or "default")[:64],
        slot_duration_min=duration,
        workday_start=_parse_hhmm(merged["workday_start"], time(9, 0)),
        workday_end=_parse_hhmm(merged["workday_end"], time(17, 0)),
        working_weekdays=weekdays,
        days_ahead=days_ahead,
        tz_name=str(merged["timezone"] or "Europe/Berlin"),
        min_lead_minutes=min_lead,
    )


def get_busy_ranges(
    resource_key: str,
    window_start: datetime,
    window_end: datetime,
) -> list[tuple[datetime, datetime]]:
    rows = Interaction.objects.filter(
        kind=Interaction.Kind.BOOKING,
        status__in=ACTIVE_BOOKING_STATUSES,
        resource_key=resource_key,
        slot_range__isnull=False,
        slot_range__overlap=(window_start, window_end),
    ).values_list("slot_range", flat=True)

    busy: list[tuple[datetime, datetime]] = []
    for rng in rows:
        if rng is not None and rng.lower is not None and rng.upper is not None:
            busy.append((rng.lower, rng.upper))
    return busy


def _compute_slots_for_day(
    target_date: date,
    cfg: BookingScheduleConfig,
    busy_ranges: list[tuple[datetime, datetime]],
    min_start_utc: datetime,
) -> list[TimeSlot]:
    if target_date.weekday() not in cfg.working_weekdays:
        return []

    tz = _resolve_timezone(cfg.tz_name)
    day_start_local = datetime.combine(target_date, cfg.workday_start, tzinfo=tz)
    day_end_local = datetime.combine(target_date, cfg.workday_end, tzinfo=tz)
    step = timedelta(minutes=cfg.slot_duration_min)

    slots: list[TimeSlot] = []
    cursor = day_start_local
    while cursor + step <= day_end_local:
        slot_end_local = cursor + step
        slot_start_utc = cursor.astimezone(dt_timezone.utc)
        slot_end_utc = slot_end_local.astimezone(dt_timezone.utc)

        if slot_start_utc >= min_start_utc:
            overlaps = any(
                slot_start_utc < busy_end and slot_end_utc > busy_start
                for busy_start, busy_end in busy_ranges
            )
            if not overlaps:
                slots.append(
                    TimeSlot(
                        start=slot_start_utc,
                        end=slot_end_utc,
                        label=f"{cursor.strftime('%H:%M')} - {slot_end_local.strftime('%H:%M')}",
                        epoch=int(slot_start_utc.timestamp()),
                    )
                )
        cursor = slot_end_local

    return slots


def get_available_days(
    offering: Offering,
    catalog_node: MenuNode | None = None,
    *,
    now: datetime | None = None,
) -> list[AvailableDay]:
    cfg = resolve_schedule_config(offering, catalog_node)
    tz = _resolve_timezone(cfg.tz_name)
    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    min_start_utc = current_utc + timedelta(minutes=cfg.min_lead_minutes)
    today_local = current_utc.astimezone(tz).date()

    window_start = datetime.combine(today_local, time.min, tzinfo=tz).astimezone(
        dt_timezone.utc
    )
    window_end = datetime.combine(
        today_local + timedelta(days=cfg.days_ahead),
        time.max,
        tzinfo=tz,
    ).astimezone(dt_timezone.utc)
    busy_ranges = get_busy_ranges(cfg.resource_key, window_start, window_end)

    days: list[AvailableDay] = []
    for offset in range(cfg.days_ahead):
        candidate_date = today_local + timedelta(days=offset)
        slots = _compute_slots_for_day(candidate_date, cfg, busy_ranges, min_start_utc)
        if slots:
            weekday_label = PERSIAN_WEEKDAYS.get(candidate_date.weekday(), "")
            days.append(
                AvailableDay(
                    date_iso=candidate_date.isoformat(),
                    label=f"{candidate_date.isoformat()} ({weekday_label})",
                    slot_count=len(slots),
                )
            )
    return days


def get_available_slots_for_day(
    offering: Offering,
    target_date: date,
    catalog_node: MenuNode | None = None,
    *,
    now: datetime | None = None,
) -> list[TimeSlot]:
    cfg = resolve_schedule_config(offering, catalog_node)
    tz = _resolve_timezone(cfg.tz_name)
    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    min_start_utc = current_utc + timedelta(minutes=cfg.min_lead_minutes)

    window_start = datetime.combine(target_date, time.min, tzinfo=tz).astimezone(
        dt_timezone.utc
    )
    window_end = datetime.combine(target_date, time.max, tzinfo=tz).astimezone(
        dt_timezone.utc
    )
    busy_ranges = get_busy_ranges(cfg.resource_key, window_start, window_end)
    return _compute_slots_for_day(target_date, cfg, busy_ranges, min_start_utc)


def format_booking_slot_local(
    start_utc: datetime,
    end_utc: datetime,
    tz_name: str = "Europe/Berlin",
) -> str:
    tz = _resolve_timezone(tz_name)
    local_start = start_utc.astimezone(tz)
    local_end = end_utc.astimezone(tz)
    weekday_label = PERSIAN_WEEKDAYS.get(local_start.weekday(), "")
    return (
        f"{local_start.date().isoformat()} ({weekday_label}) | "
        f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}"
    )


def create_booking(
    *,
    contact: Contact,
    offering: Offering,
    start_dt: datetime,
    catalog_node: MenuNode | None = None,
    intake_answers: dict[str, Any] | None = None,
    active_filters: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> Interaction:
    cfg = resolve_schedule_config(offering, catalog_node)
    start_utc = start_dt.astimezone(dt_timezone.utc)
    end_utc = start_utc + timedelta(minutes=cfg.slot_duration_min)

    current_utc = (now or timezone.now()).astimezone(dt_timezone.utc)
    min_start_utc = current_utc + timedelta(minutes=cfg.min_lead_minutes)
    if start_utc < min_start_utc:
        raise SlotUnavailableError("Requested booking time is in the past.")

    tz = _resolve_timezone(cfg.tz_name)
    local_start = start_utc.astimezone(tz)
    local_end = end_utc.astimezone(tz)
    if local_start.weekday() not in cfg.working_weekdays:
        raise SlotUnavailableError("Requested booking day is outside working schedule.")
    if (
        local_start.date() != local_end.date()
        or local_start.time() < cfg.workday_start
        or local_end.time() > cfg.workday_end
    ):
        raise SlotUnavailableError("Requested booking time is outside working hours.")

    payload: dict[str, Any] = {
        "offering_title": offering.title,
        "timezone": cfg.tz_name,
        "slot_duration_min": cfg.slot_duration_min,
        "active_filters": dict(active_filters or {}),
    }
    if intake_answers:
        payload["intake_answers"] = dict(intake_answers)

    try:
        # Savepoint isolates IntegrityError from the PostgreSQL GIST exclusion constraint.
        with transaction.atomic():
            return Interaction.objects.create(
                contact=contact,
                offering=offering,
                kind=Interaction.Kind.BOOKING,
                status=Interaction.Status.CONFIRMED,
                resource_key=cfg.resource_key,
                slot_range=DateTimeTZRange(start_utc, end_utc, "[)"),
                payload=payload,
            )

    except IntegrityError as exc:
        raise SlotUnavailableError("Selected time slot is already booked.") from exc
