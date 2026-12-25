# File: bot_engine/engine.py
from datetime import date, datetime, timedelta, timezone as dt_timezone
from typing import Any

from django.utils import timezone

from bot_engine.lexicon import LexiconResolver
from bot_engine.flows import (
    build_filter_flow_response,
    extract_catalog_node_from_flow_token,
    parse_filter_flow_submission,
)
from bot_engine.menu_compiler import (
    compile_booking_days_response,
    compile_booking_slots_response,
    compile_catalog_response,
    compile_enum_filter_options_response,
    compile_favorites_response,
    compile_filter_menu_response,
    compile_help_response,
    compile_menu_response,
    compile_offering_detail_response,
    get_visible_filters,
    has_capability,
    is_node_visible,
)
from catalog.booking import (
    SlotUnavailableError,
    create_booking,
    format_booking_slot_local,
    get_available_days,
    get_available_slots_for_day,
    resolve_schedule_config,
)
from bot_engine.models import ChatSession, Contact
from bot_engine.normalizers import (
    decimal_to_json_number,
    normalize_command_text,
    parse_numeric_input,
)
from catalog.models import Interaction, MenuNode, Offering
from catalog.query import get_distinct_filter_options, query_offerings_page
from channels.adapters.base import ActionItem, CanonicalEvent, CanonicalResponse
from channels.models import ChannelAccount

SESSION_TTL_HOURS = 24
MAX_NAV_STACK_DEPTH = 10

MAIN_MENU_COMMANDS = frozenset({"منو", "شروع", "منوی اصلی", "menu", "start", "/start"})
BACK_COMMANDS = frozenset({"بازگشت", "برگشت", "back"})


def _default_context() -> dict[str, Any]:
    return {
        "current_node": "root",
        "catalog_node": "",
        "nav_stack": ["root"],
        "active_filters": {},
        "cursor": None,
        "page_number": 1,
        "awaiting_input": None,
        "active_workflow": None,
    }


def _hydrate_and_lock_session(event: CanonicalEvent) -> tuple[ChatSession, bool]:
    now = timezone.now()
    session = (
        ChatSession.objects.select_for_update()
        .select_related("contact")
        .filter(
            channel=event.channel,
            external_user_id=event.external_user_id,
        )
        .first()
    )

    is_fresh = False
    if session is None:
        contact = Contact.objects.create()
        session = ChatSession.objects.create(
            contact=contact,
            channel=event.channel,
            external_user_id=event.external_user_id,
            context=_default_context(),
            last_inbound_at=now,
            expires_at=now + timedelta(hours=SESSION_TTL_HOURS),
        )
        is_fresh = True
    else:
        if session.expires_at and session.expires_at < now:
            session.context = _default_context()
            is_fresh = True
        elif not isinstance(session.context, dict) or not session.context:
            session.context = _default_context()
        session.last_inbound_at = now
        session.expires_at = now + timedelta(hours=SESSION_TTL_HOURS)

    return session, is_fresh


def _push_stack(context: dict[str, Any], token: str) -> None:
    stack = list(context.get("nav_stack") or ["root"])
    if token == "root":
        context["nav_stack"] = ["root"]
        return
    if not stack or stack[-1] != token:
        stack.append(token)
    if len(stack) > MAX_NAV_STACK_DEPTH:
        stack = ["root"] + stack[-(MAX_NAV_STACK_DEPTH - 1) :]
    context["nav_stack"] = stack


def _unwind_filter_stack(context: dict[str, Any]) -> None:
    stack = list(context.get("nav_stack") or ["root"])
    while len(stack) > 1 and str(stack[-1]).startswith("flt:"):
        stack.pop()
    context["nav_stack"] = stack


def _unwind_booking_stack(context: dict[str, Any]) -> None:
    stack = list(context.get("nav_stack") or ["root"])
    while len(stack) > 1 and str(stack[-1]).startswith("bk:"):
        stack.pop()
    context["nav_stack"] = stack


def _get_root_node() -> MenuNode | None:
    return MenuNode.objects.filter(code="root", is_active=True).first()


def _resolve_catalog_node(
    context: dict[str, Any],
    fallback_category_slug: str = "",
) -> MenuNode | None:
    code = str(context.get("catalog_node") or "").strip()
    if code:
        node = MenuNode.objects.select_related("parent").filter(
            code=code,
            node_type=MenuNode.NodeType.CATALOG,
            is_active=True,
        ).first()
        if node is not None:
            return node

    if fallback_category_slug:
        return (
            MenuNode.objects.select_related("parent")
            .filter(
                category_slug=fallback_category_slug,
                node_type=MenuNode.NodeType.CATALOG,
                is_active=True,
            )
            .first()
        )
    return None


def _build_consent_response(
    recipient_id: str,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    lexicon = LexiconResolver(tenant_config=tenant_config)
    prompt = lexicon.get("consent_prompt")
    privacy_url = str(tenant_config.get("privacy_policy_url") or "").strip()
    if privacy_url:
        prompt = f"{prompt}\n{privacy_url}"

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=prompt,
        actions=[
            ActionItem(
                id="consent:accept",
                title=lexicon.get("consent_accept_btn"),
            )
        ],
    )


def _render_menu_node(
    *,
    recipient_id: str,
    node: MenuNode,
    session: ChatSession,
    tenant_config: dict[str, Any],
    push: bool = True,
    reset_catalog_state: bool = False,
) -> CanonicalResponse:
    context = session.context
    context["awaiting_input"] = None

    if push:
        _push_stack(context, node.code)
    context["current_node"] = node.code

    if node.node_type == MenuNode.NodeType.MENU:
        show_back = node.code != "root" and len(context.get("nav_stack") or []) > 1
        return compile_menu_response(
            recipient_id=recipient_id,
            node=node,
            tenant_config=tenant_config,
            show_back=show_back,
        )

    if node.node_type == MenuNode.NodeType.HELP:
        return compile_help_response(
            recipient_id=recipient_id,
            node=node,
            tenant_config=tenant_config,
        )

    if node.node_type == MenuNode.NodeType.CATALOG:
        switching_catalog = context.get("catalog_node") != node.code
        if switching_catalog or reset_catalog_state:
            context["catalog_node"] = node.code
            context["active_filters"] = {}
        context["cursor"] = None
        context["page_number"] = 1

        page = query_offerings_page(
            node,
            active_filters=context.get("active_filters"),
            cursor=None,
        )
        context["cursor"] = page.next_cursor
        return compile_catalog_response(
            recipient_id=recipient_id,
            node=node,
            page=page,
            active_filters=context.get("active_filters"),
            tenant_config=tenant_config,
            page_number=1,
        )

    if node.node_type == MenuNode.NodeType.FAVORITES:
        fav_offerings = list(
            Offering.objects.filter(
                status=Offering.Status.ACTIVE,
                interactions__contact=session.contact,
                interactions__kind=Interaction.Kind.FAVORITE,
            )
            .order_by("-interactions__created_at")
            .distinct()[:9]
        )
        return compile_favorites_response(
            recipient_id=recipient_id,
            offerings=fav_offerings,
            node=node,
            tenant_config=tenant_config,
        )

    lexicon = LexiconResolver.for_node(tenant_config, node)
    return CanonicalResponse(
        recipient_id=recipient_id,
        text=node.body or node.title,
        actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
    )


def _render_root(
    recipient_id: str,
    session: ChatSession,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    session.context = _default_context()
    root = _get_root_node()
    if root is None:
        return CanonicalResponse(
            recipient_id=recipient_id,
            text="منوی اصلی هنوز پیکربندی نشده است.",
        )
    return _render_menu_node(
        recipient_id=recipient_id,
        node=root,
        session=session,
        tenant_config=tenant_config,
        push=True,
    )


def _render_offering_detail(
    *,
    recipient_id: str,
    offering_id: int,
    session: ChatSession,
    tenant_config: dict[str, Any],
    push: bool = True,
    notice: str = "",
) -> CanonicalResponse:
    offering = Offering.objects.filter(
        pk=offering_id,
        status=Offering.Status.ACTIVE,
    ).first()
    if offering is None:
        lexicon = LexiconResolver(tenant_config=tenant_config)
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=lexicon.get("offering_not_found"),
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    if push:
        _push_stack(session.context, f"v:{offering.id}")

    is_favorite = Interaction.objects.filter(
        contact=session.contact,
        offering=offering,
        kind=Interaction.Kind.FAVORITE,
    ).exists()

    catalog_node = _resolve_catalog_node(
        session.context,
        fallback_category_slug=offering.category_slug,
    )
    return compile_offering_detail_response(
        recipient_id=recipient_id,
        offering=offering,
        catalog_node=catalog_node,
        is_favorite=is_favorite,
        tenant_config=tenant_config,
        notice=notice,
    )


def _render_booking_days(
    *,
    recipient_id: str,
    offering_id: int,
    session: ChatSession,
    tenant_config: dict[str, Any],
    push: bool = True,
) -> CanonicalResponse:
    offering = Offering.objects.filter(
        pk=offering_id,
        status=Offering.Status.ACTIVE,
    ).first()
    if offering is None:
        lexicon = LexiconResolver(tenant_config=tenant_config)
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=lexicon.get("offering_not_found"),
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    if push:
        _push_stack(session.context, f"bk:days:{offering.id}")

    catalog_node = _resolve_catalog_node(
        session.context,
        fallback_category_slug=offering.category_slug,
    )
    days = get_available_days(offering, catalog_node=catalog_node)
    return compile_booking_days_response(
        recipient_id=recipient_id,
        offering=offering,
        days=days,
        catalog_node=catalog_node,
        tenant_config=tenant_config,
    )


def _render_booking_slots(
    *,
    recipient_id: str,
    offering_id: int,
    date_iso: str,
    session: ChatSession,
    tenant_config: dict[str, Any],
    push: bool = True,
    notice: str = "",
) -> CanonicalResponse:
    try:
        target_date = date.fromisoformat(date_iso)
    except ValueError:
        return _render_root(recipient_id, session, tenant_config)

    offering = Offering.objects.filter(
        pk=offering_id,
        status=Offering.Status.ACTIVE,
    ).first()
    if offering is None:
        lexicon = LexiconResolver(tenant_config=tenant_config)
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=lexicon.get("offering_not_found"),
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    if push:
        _push_stack(session.context, f"bk:day:{offering.id}:{date_iso}")

    catalog_node = _resolve_catalog_node(
        session.context,
        fallback_category_slug=offering.category_slug,
    )
    slots = get_available_slots_for_day(offering, target_date, catalog_node=catalog_node)
    return compile_booking_slots_response(
        recipient_id=recipient_id,
        offering=offering,
        date_iso=date_iso,
        slots=slots,
        catalog_node=catalog_node,
        tenant_config=tenant_config,
        notice=notice,
    )


def _render_stack_token(
    *,
    recipient_id: str,
    token: str,
    session: ChatSession,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    if token.startswith("v:"):
        try:
            offering_id = int(token.split(":", 1)[1])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)
        return _render_offering_detail(
            recipient_id=recipient_id,
            offering_id=offering_id,
            session=session,
            tenant_config=tenant_config,
            push=False,
        )

    if token.startswith("bk:days:"):
        try:
            offering_id = int(token.split(":", 2)[2])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)
        return _render_booking_days(
            recipient_id=recipient_id,
            offering_id=offering_id,
            session=session,
            tenant_config=tenant_config,
            push=False,
        )

    if token.startswith("bk:day:"):
        parts = token.split(":", 3)
        if len(parts) < 4:
            return _render_root(recipient_id, session, tenant_config)
        try:
            offering_id = int(parts[2])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)
        return _render_booking_slots(
            recipient_id=recipient_id,
            offering_id=offering_id,
            date_iso=parts[3],
            session=session,
            tenant_config=tenant_config,
            push=False,
        )

    if token == "flt:menu":
        catalog_node = _resolve_catalog_node(session.context)
        if catalog_node is None:
            return _render_root(recipient_id, session, tenant_config)
        return compile_filter_menu_response(
            recipient_id=recipient_id,
            node=catalog_node,
            visible_filters=get_visible_filters(catalog_node),
            active_filters=session.context.get("active_filters"),
            tenant_config=tenant_config,
        )

    node = (
        MenuNode.objects.select_related("parent")
        .filter(code=token)
        .first()
    )
    if node is None or not is_node_visible(node, tenant_config):
        return _render_root(recipient_id, session, tenant_config)

    return _render_menu_node(
        recipient_id=recipient_id,
        node=node,
        session=session,
        tenant_config=tenant_config,
        push=False,
    )


def _handle_back(
    recipient_id: str,
    session: ChatSession,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    context = session.context
    context["awaiting_input"] = None
    stack = list(context.get("nav_stack") or ["root"])
    if len(stack) > 1:
        stack.pop()
    if not stack:
        stack = ["root"]
    context["nav_stack"] = stack

    target_token = str(stack[-1])
    if target_token.startswith("flt:set:"):
        stack.pop()
        target_token = str(stack[-1]) if stack else "root"
        context["nav_stack"] = stack or ["root"]

    return _render_stack_token(
        recipient_id=recipient_id,
        token=target_token,
        session=session,
        tenant_config=tenant_config,
    )


def _handle_action(
    *,
    recipient_id: str,
    action_id: str,
    session: ChatSession,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    context = session.context
    context["awaiting_input"] = None

    if action_id == "nav:back":
        return _handle_back(recipient_id, session, tenant_config)

    if action_id == "m:root":
        return _render_root(recipient_id, session, tenant_config)

    if action_id.startswith("m:"):
        node_code = action_id[2:]
        node = MenuNode.objects.select_related("parent").filter(code=node_code).first()
        if node is None or not is_node_visible(node, tenant_config):
            return _render_root(recipient_id, session, tenant_config)
        return _render_menu_node(
            recipient_id=recipient_id,
            node=node,
            session=session,
            tenant_config=tenant_config,
            push=True,
        )

    if action_id == "p:next":
        catalog_node = _resolve_catalog_node(context)
        if catalog_node is None:
            return _render_root(recipient_id, session, tenant_config)

        cursor = context.get("cursor")
        if not cursor:
            return _render_menu_node(
                recipient_id=recipient_id,
                node=catalog_node,
                session=session,
                tenant_config=tenant_config,
                push=False,
            )

        page_number = int(context.get("page_number") or 1) + 1
        page = query_offerings_page(
            catalog_node,
            active_filters=context.get("active_filters"),
            cursor=cursor,
        )
        if not page.items:
            return _render_menu_node(
                recipient_id=recipient_id,
                node=catalog_node,
                session=session,
                tenant_config=tenant_config,
                push=False,
            )

        context["page_number"] = page_number
        context["cursor"] = page.next_cursor
        return compile_catalog_response(
            recipient_id=recipient_id,
            node=catalog_node,
            page=page,
            active_filters=context.get("active_filters"),
            tenant_config=tenant_config,
            page_number=page_number,
        )

    if action_id.startswith("v:"):
        try:
            offering_id = int(action_id[2:])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)
        return _render_offering_detail(
            recipient_id=recipient_id,
            offering_id=offering_id,
            session=session,
            tenant_config=tenant_config,
            push=True,
        )

    if action_id.startswith("fav:"):
        if not has_capability(tenant_config, "favorites"):
            return _render_root(recipient_id, session, tenant_config)
        try:
            offering_id = int(action_id[4:])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)

        offering = Offering.objects.filter(
            pk=offering_id,
            status=Offering.Status.ACTIVE,
        ).first()
        if offering is None:
            return _render_offering_detail(
                recipient_id=recipient_id,
                offering_id=offering_id,
                session=session,
                tenant_config=tenant_config,
                push=False,
            )

        catalog_node = _resolve_catalog_node(
            context,
            fallback_category_slug=offering.category_slug,
        )
        lexicon = LexiconResolver.for_node(tenant_config, catalog_node)

        existing = Interaction.objects.filter(
            contact=session.contact,
            offering=offering,
            kind=Interaction.Kind.FAVORITE,
        ).first()
        if existing is not None:
            existing.delete()
            notice = lexicon.get("favorite_removed_msg")
        else:
            Interaction.objects.create(
                contact=session.contact,
                offering=offering,
                kind=Interaction.Kind.FAVORITE,
                status=Interaction.Status.ACTIVE,
            )
            notice = lexicon.get("favorite_added_msg")

        return _render_offering_detail(
            recipient_id=recipient_id,
            offering_id=offering.id,
            session=session,
            tenant_config=tenant_config,
            push=False,
            notice=notice,
        )

    if action_id.startswith("cta:lead:"):
        if not has_capability(tenant_config, "lead_capture"):
            return _render_root(recipient_id, session, tenant_config)
        try:
            offering_id = int(action_id.split(":", 2)[2])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)

        offering = Offering.objects.filter(
            pk=offering_id,
            status=Offering.Status.ACTIVE,
        ).first()
        catalog_node = _resolve_catalog_node(
            context,
            fallback_category_slug=offering.category_slug if offering else "",
        )
        lexicon = LexiconResolver.for_node(tenant_config, catalog_node)

        if offering is None:
            return CanonicalResponse(
                recipient_id=recipient_id,
                text=lexicon.get("offering_not_found"),
                actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
            )

        Interaction.objects.create(
            contact=session.contact,
            offering=offering,
            kind=Interaction.Kind.LEAD,
            status=Interaction.Status.PENDING,
            payload={
                "active_filters": dict(context.get("active_filters") or {}),
                "catalog_node": context.get("catalog_node") or "",
                "offering_title": offering.title,
            },
        )

        handoff_minutes = int(tenant_config.get("lead_handoff_minutes") or 0)
        if handoff_minutes > 0:
            session.contact.bot_paused_until = timezone.now() + timedelta(
                minutes=handoff_minutes
            )
            session.contact.save(update_fields=["bot_paused_until", "updated_at"])

        return CanonicalResponse(
            recipient_id=recipient_id,
            text=f"{lexicon.get('lead_confirmed')}\n({offering.title})",
            actions=[
                ActionItem(id="nav:back", title=lexicon.get("back_btn")),
                ActionItem(id="m:root", title=lexicon.get("main_menu_btn")),
            ],
        )

    if action_id.startswith("cta:book:"):
        if not has_capability(tenant_config, "appointment_booking"):
            return _render_root(recipient_id, session, tenant_config)
        try:
            offering_id = int(action_id.split(":", 2)[2])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)
        return _render_booking_days(
            recipient_id=recipient_id,
            offering_id=offering_id,
            session=session,
            tenant_config=tenant_config,
            push=True,
        )

    if action_id.startswith("bk:day:"):
        if not has_capability(tenant_config, "appointment_booking"):
            return _render_root(recipient_id, session, tenant_config)
        parts = action_id.split(":", 3)
        if len(parts) < 4:
            return _render_root(recipient_id, session, tenant_config)
        try:
            offering_id = int(parts[2])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)
        return _render_booking_slots(
            recipient_id=recipient_id,
            offering_id=offering_id,
            date_iso=parts[3],
            session=session,
            tenant_config=tenant_config,
            push=True,
        )

    if action_id.startswith("bk:slot:"):
        if not has_capability(tenant_config, "appointment_booking"):
            return _render_root(recipient_id, session, tenant_config)
        parts = action_id.split(":", 3)
        if len(parts) < 4:
            return _render_root(recipient_id, session, tenant_config)
        try:
            offering_id = int(parts[2])
            slot_epoch = int(parts[3])
        except ValueError:
            return _render_root(recipient_id, session, tenant_config)

        offering = Offering.objects.filter(
            pk=offering_id,
            status=Offering.Status.ACTIVE,
        ).first()
        if offering is None:
            lexicon = LexiconResolver(tenant_config=tenant_config)
            return CanonicalResponse(
                recipient_id=recipient_id,
                text=lexicon.get("offering_not_found"),
                actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
            )

        catalog_node = _resolve_catalog_node(
            context,
            fallback_category_slug=offering.category_slug,
        )
        lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
        cfg = resolve_schedule_config(offering, catalog_node)
        start_utc = datetime.fromtimestamp(slot_epoch, tz=dt_timezone.utc)

        try:
            booking = create_booking(
                contact=session.contact,
                offering=offering,
                start_dt=start_utc,
                catalog_node=catalog_node,
                active_filters=context.get("active_filters"),
            )
        except SlotUnavailableError:
            local_date_iso = start_utc.astimezone(
                timezone.get_default_timezone()
            ).date().isoformat()
            return _render_booking_slots(
                recipient_id=recipient_id,
                offering_id=offering.id,
                date_iso=local_date_iso,
                session=session,
                tenant_config=tenant_config,
                push=False,
                notice=lexicon.get("slot_taken_msg"),
            )

        _unwind_booking_stack(context)
        formatted_time = format_booking_slot_local(
            booking.slot_range.lower,
            booking.slot_range.upper,
            tz_name=cfg.tz_name,
        )
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=(
                f"{lexicon.get('booking_confirmed')}\n"
                f"*{offering.title}*\n"
                f"{formatted_time}"
            ),
            actions=[
                ActionItem(id="nav:back", title=lexicon.get("back_btn")),
                ActionItem(id="m:root", title=lexicon.get("main_menu_btn")),
            ],
        )

    if action_id == "flt:menu":
        catalog_node = _resolve_catalog_node(context)
        if catalog_node is None:
            return _render_root(recipient_id, session, tenant_config)

        visible_filters = get_visible_filters(catalog_node)
        if not visible_filters:
            return _render_menu_node(
                recipient_id=recipient_id,
                node=catalog_node,
                session=session,
                tenant_config=tenant_config,
                push=False,
            )

        if session.channel == "whatsapp":
            flow_response = build_filter_flow_response(
                recipient_id=recipient_id,
                node=catalog_node,
                active_filters=context.get("active_filters"),
                tenant_config=tenant_config,
            )
            if flow_response is not None:
                return flow_response

        _push_stack(context, "flt:menu")
        return compile_filter_menu_response(
            recipient_id=recipient_id,
            node=catalog_node,
            visible_filters=visible_filters,
            active_filters=context.get("active_filters"),
            tenant_config=tenant_config,
        )

    if action_id == "flt:clear":
        catalog_node = _resolve_catalog_node(context)
        if catalog_node is None:
            return _render_root(recipient_id, session, tenant_config)

        context["active_filters"] = {}
        context["cursor"] = None
        context["page_number"] = 1
        _unwind_filter_stack(context)
        return _render_menu_node(
            recipient_id=recipient_id,
            node=catalog_node,
            session=session,
            tenant_config=tenant_config,
            push=False,
        )

    if action_id.startswith("flt:set:"):
        filter_key = action_id.split(":", 2)[2]
        catalog_node = _resolve_catalog_node(context)
        if catalog_node is None:
            return _render_root(recipient_id, session, tenant_config)

        filter_def = next(
            (
                flt
                for flt in (catalog_node.config or {}).get("filters") or []
                if isinstance(flt, dict) and flt.get("key") == filter_key
            ),
            None,
        )
        if filter_def is None:
            return _render_menu_node(
                recipient_id=recipient_id,
                node=catalog_node,
                session=session,
                tenant_config=tenant_config,
                push=False,
            )

        _push_stack(context, f"flt:set:{filter_key}")
        input_type = str(filter_def.get("input_type") or "text")
        if input_type == "dynamic_enum":
            options = get_distinct_filter_options(catalog_node, filter_def)
            if not options:
                return _handle_back(recipient_id, session, tenant_config)
            return compile_enum_filter_options_response(
                recipient_id=recipient_id,
                node=catalog_node,
                filter_def=filter_def,
                options=options,
                tenant_config=tenant_config,
            )

        context["awaiting_input"] = {
            "type": "filter",
            "key": filter_key,
            "node_code": catalog_node.code,
            "prompt_attempts": 0,
        }
        lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
        label = str(filter_def.get("label") or filter_key)
        unit = str(filter_def.get("unit") or "").strip()
        unit_hint = f" ({unit})" if unit else ""
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=f"لطفاً مقدار «{label}»{unit_hint} را به عدد وارد کنید:",
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    if action_id.startswith("flt:val:"):
        parts = action_id.split(":", 3)
        if len(parts) < 4:
            return _render_root(recipient_id, session, tenant_config)
        filter_key, selected_value = parts[2], parts[3]

        catalog_node = _resolve_catalog_node(context)
        if catalog_node is None:
            return _render_root(recipient_id, session, tenant_config)

        valid_keys = {
            flt.get("key")
            for flt in (catalog_node.config or {}).get("filters") or []
            if isinstance(flt, dict)
        }
        if filter_key not in valid_keys:
            return _render_root(recipient_id, session, tenant_config)

        active = dict(context.get("active_filters") or {})
        active[filter_key] = selected_value
        context["active_filters"] = active
        context["cursor"] = None
        context["page_number"] = 1
        _unwind_filter_stack(context)

        return _render_menu_node(
            recipient_id=recipient_id,
            node=catalog_node,
            session=session,
            tenant_config=tenant_config,
            push=False,
        )

    return _render_root(recipient_id, session, tenant_config)


def _handle_awaiting_input(
    *,
    recipient_id: str,
    raw_text: str,
    session: ChatSession,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    context = session.context
    awaiting = dict(context.get("awaiting_input") or {})
    if awaiting.get("type") != "filter":
        context["awaiting_input"] = None
        return _render_root(recipient_id, session, tenant_config)

    filter_key = str(awaiting.get("key") or "")
    catalog_node = _resolve_catalog_node(context)
    if catalog_node is None:
        context["awaiting_input"] = None
        return _render_root(recipient_id, session, tenant_config)

    lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
    parsed_number = parse_numeric_input(raw_text)
    if parsed_number is None:
        awaiting["prompt_attempts"] = int(awaiting.get("prompt_attempts") or 0) + 1
        context["awaiting_input"] = awaiting
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=lexicon.get("invalid_number"),
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    active = dict(context.get("active_filters") or {})
    active[filter_key] = decimal_to_json_number(parsed_number)
    context["active_filters"] = active
    context["cursor"] = None
    context["page_number"] = 1
    context["awaiting_input"] = None
    _unwind_filter_stack(context)

    return _render_menu_node(
        recipient_id=recipient_id,
        node=catalog_node,
        session=session,
        tenant_config=tenant_config,
        push=False,
    )


def _handle_flow_submission(
    *,
    recipient_id: str,
    form_data: dict[str, Any],
    session: ChatSession,
    tenant_config: dict[str, Any],
) -> CanonicalResponse:
    context = session.context
    context["awaiting_input"] = None

    token_node_code = extract_catalog_node_from_flow_token(form_data)
    catalog_node: MenuNode | None = None
    if token_node_code:
        candidate = (
            MenuNode.objects.select_related("parent")
            .filter(
                code=token_node_code,
                node_type=MenuNode.NodeType.CATALOG,
                is_active=True,
            )
            .first()
        )
        if candidate is not None and is_node_visible(candidate, tenant_config):
            catalog_node = candidate

    if catalog_node is None:
        catalog_node = _resolve_catalog_node(context)
    if catalog_node is None:
        return _render_root(recipient_id, session, tenant_config)

    switching_catalog = context.get("catalog_node") != catalog_node.code
    base_filters = {} if switching_catalog else (context.get("active_filters") or {})

    parsed_filters, invalid_labels = parse_filter_flow_submission(
        catalog_node,
        form_data,
        existing_filters=base_filters,
    )
    if invalid_labels:
        lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
        fields_text = "، ".join(invalid_labels)
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=f"مقدار عددی نامعتبر برای: {fields_text}\n{lexicon.get('invalid_number')}",
            actions=[
                ActionItem(id="flt:menu", title=lexicon.get("filters_btn")),
                ActionItem(id="nav:back", title=lexicon.get("back_btn")),
            ],
        )

    context["catalog_node"] = catalog_node.code
    context["active_filters"] = parsed_filters
    context["cursor"] = None
    context["page_number"] = 1
    _unwind_filter_stack(context)
    if switching_catalog:
        _push_stack(context, catalog_node.code)

    return _render_menu_node(
        recipient_id=recipient_id,
        node=catalog_node,
        session=session,
        tenant_config=tenant_config,
        push=False,
    )


def handle_inbound_event(
    event: CanonicalEvent,
    account: ChannelAccount,
) -> CanonicalResponse | None:
    tenant_config = dict(account.tenant.config or {})
    recipient_id = event.external_user_id

    session, is_fresh = _hydrate_and_lock_session(event)

    if session.contact.is_bot_paused:
        session.save(update_fields=["last_inbound_at", "expires_at", "updated_at"])
        return None

    if session.contact.consent_at is None:
        if event.event_type == "action" and event.action_id == "consent:accept":
            session.contact.consent_at = timezone.now()
            session.contact.save(update_fields=["consent_at", "updated_at"])
            response = _render_root(recipient_id, session, tenant_config)
        else:
            response = _build_consent_response(recipient_id, tenant_config)

        session.save(
            update_fields=["context", "last_inbound_at", "expires_at", "updated_at"]
        )
        return response

    response: CanonicalResponse
    if event.event_type == "action" and event.action_id:
        response = _handle_action(
            recipient_id=recipient_id,
            action_id=event.action_id,
            session=session,
            tenant_config=tenant_config,
        )
    elif event.event_type == "flow":
        response = _handle_flow_submission(
            recipient_id=recipient_id,
            form_data=event.form_data or {},
            session=session,
            tenant_config=tenant_config,
        )
    elif event.event_type == "text":
        normalized = normalize_command_text(event.text or "")
        if normalized in MAIN_MENU_COMMANDS:
            response = _render_root(recipient_id, session, tenant_config)
        elif normalized in BACK_COMMANDS:
            response = _handle_back(recipient_id, session, tenant_config)
        elif session.context.get("awaiting_input"):
            response = _handle_awaiting_input(
                recipient_id=recipient_id,
                raw_text=event.text or "",
                session=session,
                tenant_config=tenant_config,
            )
        elif is_fresh:
            response = _render_root(recipient_id, session, tenant_config)
        else:
            lexicon = LexiconResolver(tenant_config=tenant_config)
            actions = [ActionItem(id="m:root", title=lexicon.get("main_menu_btn"))]
            if len(session.context.get("nav_stack") or []) > 1:
                actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))
            response = CanonicalResponse(
                recipient_id=recipient_id,
                text=lexicon.get("unknown_input"),
                actions=actions,
            )
    else:
        lexicon = LexiconResolver(tenant_config=tenant_config)
        response = CanonicalResponse(
            recipient_id=recipient_id,
            text=lexicon.get("unknown_input"),
            actions=[ActionItem(id="m:root", title=lexicon.get("main_menu_btn"))],
        )

    session.save(
        update_fields=["context", "last_inbound_at", "expires_at", "updated_at"]
    )
    return response
