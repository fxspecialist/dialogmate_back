# File: bot_engine/menu_compiler.py
from typing import Any

from bot_engine.lexicon import LexiconResolver
from bot_engine.models import Contact
from catalog.booking import AvailableDay, TimeSlot
from catalog.formatters import (
    format_active_filters_banner,
    format_card_description,
    format_filter_value,
    format_offering_details,
)
from catalog.models import MenuNode, Offering
from catalog.query import (
    PageResult,
    category_has_active_offerings,
    get_distinct_filter_options,
)
from channels.adapters.base import ActionItem, CanonicalResponse


MAX_CATALOG_ROWS = 5
MAX_LIST_OPTIONS = 9

CHANNEL_DISPLAY_ORDER = ("whatsapp", "telegram", "instagram")
CHANNEL_DISPLAY_LABELS = {
    "whatsapp": "واتسپ",
    "telegram": "تلگرام",
    "instagram": "اینستاگرام",
}


def has_capability(
    tenant_config: dict[str, Any] | None,
    required_capability: str,
) -> bool:
    if not required_capability:
        return True
    enabled = (tenant_config or {}).get("capabilities") or []
    return required_capability in enabled


def is_node_visible(
    node: MenuNode,
    tenant_config: dict[str, Any] | None,
) -> bool:
    if not node.is_active:
        return False
    if not has_capability(tenant_config, node.required_capability):
        return False

    node_config = node.config or {}
    if node_config.get("hide_if_empty") and node.category_slug:
        preset_filters = node_config.get("preset_filters")
        if not category_has_active_offerings(node.category_slug, preset_filters):
            return False

    return True


def get_visible_children(
    parent_node: MenuNode,
    tenant_config: dict[str, Any] | None,
) -> list[MenuNode]:
    children = (
        parent_node.children.filter(is_active=True)
        .select_related("parent")
        .order_by("sort_order", "id")
    )
    return [child for child in children if is_node_visible(child, tenant_config)]


def get_visible_filters(node: MenuNode) -> list[dict[str, Any]]:
    raw_filters = (node.config or {}).get("filters") or []
    visible: list[dict[str, Any]] = []

    for flt in raw_filters:
        if not isinstance(flt, dict) or not flt.get("key"):
            continue
        if flt.get("input_type") == "dynamic_enum":
            # Hide dynamic enum filters when fewer than 2 distinct choices exist.
            options = get_distinct_filter_options(node, flt, limit=2)
            if len(options) < 2:
                continue
        visible.append(flt)

    return visible


def compile_menu_response(
    *,
    recipient_id: str,
    node: MenuNode,
    tenant_config: dict[str, Any] | None,
    show_back: bool = False,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    visible_children = get_visible_children(node, tenant_config)

    actions: list[ActionItem] = []
    for child in visible_children:
        child_config = child.config or {}
        actions.append(
            ActionItem(
                id=f"m:{child.code}",
                title=child.title,
                description=str(child_config.get("list_description") or ""),
            )
        )

    if show_back:
        actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    node_config = node.config or {}
    list_btn_label = str(
        node_config.get("list_button_label") or lexicon.get("list_button_label")
    )
    body_text = node.body or node.title

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=body_text,
        actions=actions,
        list_button_label=list_btn_label,
    )


def compile_help_response(
    *,
    recipient_id: str,
    node: MenuNode,
    tenant_config: dict[str, Any] | None,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    actions: list[ActionItem] = []

    search_code = str((node.config or {}).get("search_node_code") or "").strip()
    if search_code:
        search_node = MenuNode.objects.filter(code=search_code).first()
        if search_node is not None and is_node_visible(search_node, tenant_config):
            actions.append(
                ActionItem(
                    id=f"m:{search_node.code}",
                    title=lexicon.get("search_btn"),
                )
            )

    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=node.body or node.title,
        actions=actions,
    )


def compile_catalog_response(
    *,
    recipient_id: str,
    node: MenuNode,
    page: PageResult,
    active_filters: dict[str, Any] | None,
    tenant_config: dict[str, Any] | None,
    page_number: int = 1,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    node_config = node.config or {}
    card_template = str(node_config.get("card_template") or "")
    visible_filters = get_visible_filters(node)

    header_lines: list[str] = []
    banner = format_active_filters_banner(node, active_filters)
    if banner:
        header_lines.append(banner)

    if page.items:
        base_body = node.body or node.title
        header_lines.append(f"{base_body} (صفحه {page_number})")
    else:
        header_lines.append(lexicon.get("empty_results"))

    results_section = lexicon.get("results_section_title")
    controls_section = lexicon.get("controls_section_title")

    actions: list[ActionItem] = []
    for offering in page.items[:MAX_CATALOG_ROWS]:
        actions.append(
            ActionItem(
                id=f"v:{offering.id}",
                title=offering.title,
                description=format_card_description(offering, card_template),
                section=results_section,
            )
        )

    if page.has_more:
        actions.append(
            ActionItem(
                id="p:next",
                title=lexicon.get("more_items_btn"),
                description=lexicon.get("more_items_desc"),
                section=controls_section,
            )
        )

    if visible_filters:
        actions.append(
            ActionItem(
                id="flt:menu",
                title=lexicon.get("filters_btn"),
                description=lexicon.get("filters_desc"),
                section=controls_section,
            )
        )

    if active_filters:
        actions.append(
            ActionItem(
                id="flt:clear",
                title=lexicon.get("clear_filters_btn"),
                description=lexicon.get("clear_filters_desc"),
                section=controls_section,
            )
        )

    actions.append(
        ActionItem(
            id="nav:back",
            title=lexicon.get("back_btn"),
            section=controls_section,
        )
    )

    list_btn_label = str(
        node_config.get("list_button_label")
        or lexicon.get("search_list_button_label")
    )

    return CanonicalResponse(
        recipient_id=recipient_id,
        text="\n".join(header_lines),
        actions=actions,
        list_button_label=list_btn_label,
    )


def compile_offering_detail_response(
    *,
    recipient_id: str,
    offering: Offering,
    catalog_node: MenuNode | None,
    is_favorite: bool,
    tenant_config: dict[str, Any] | None,
    notice: str = "",
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
    attr_labels = (
        (catalog_node.config or {}).get("attribute_labels")
        if catalog_node is not None
        else None
    )

    body = format_offering_details(offering, attribute_labels=attr_labels)
    if notice:
        body = f"{notice}\n\n{body}"

    actions: list[ActionItem] = []

    if has_capability(tenant_config, "favorites"):
        fav_label = (
            lexicon.get("remove_favorite_btn")
            if is_favorite
            else lexicon.get("add_favorite_btn")
        )
        actions.append(ActionItem(id=f"fav:{offering.id}", title=fav_label))

    if (
        offering.fulfillment_mode == Offering.FulfillmentMode.LEAD
        and has_capability(tenant_config, "lead_capture")
    ):
        actions.append(
            ActionItem(
                id=f"cta:lead:{offering.id}",
                title=lexicon.get("primary_cta_btn"),
            )
        )

    allow_booking = (
        offering.fulfillment_mode == Offering.FulfillmentMode.BOOKING
        or bool((offering.attributes or {}).get("allow_booking"))
    )
    if allow_booking and has_capability(tenant_config, "appointment_booking"):
        actions.append(
            ActionItem(
                id=f"cta:book:{offering.id}",
                title=lexicon.get("book_cta_btn"),
            )
        )

    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    media = list(offering.media) if isinstance(offering.media, list) else []
    return CanonicalResponse(
        recipient_id=recipient_id,
        text=body,
        actions=actions,
        media=media,
    )


def compile_favorites_response(
    *,
    recipient_id: str,
    offerings: list[Offering],
    node: MenuNode,
    tenant_config: dict[str, Any] | None,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    actions: list[ActionItem] = []

    if not offerings:
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=lexicon.get("empty_favorites"),
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    for offering in offerings[:MAX_LIST_OPTIONS]:
        actions.append(
            ActionItem(
                id=f"v:{offering.id}",
                title=offering.title,
                description=format_card_description(offering),
            )
        )
    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=node.body or node.title,
        actions=actions,
        list_button_label=lexicon.get("list_button_label"),
    )


def compile_filter_menu_response(
    *,
    recipient_id: str,
    node: MenuNode,
    visible_filters: list[dict[str, Any]],
    active_filters: dict[str, Any] | None,
    tenant_config: dict[str, Any] | None,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    active = active_filters or {}
    actions: list[ActionItem] = []

    for flt in visible_filters:
        key = str(flt["key"])
        label = str(flt.get("label") or key)
        if key in active and active[key] not in (None, ""):
            desc = f"فعال: {format_filter_value(active[key], flt)}"
        else:
            desc = "تنظیم نشده"
        actions.append(
            ActionItem(
                id=f"flt:set:{key}",
                title=label,
                description=desc,
            )
        )

    if active:
        actions.append(
            ActionItem(
                id="flt:clear",
                title=lexicon.get("clear_filters_btn"),
                description=lexicon.get("clear_filters_desc"),
            )
        )

    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    banner = format_active_filters_banner(node, active)
    text = f"{banner}\nفیلتر مورد نظر را انتخاب کنید:" if banner else "فیلتر مورد نظر را انتخاب کنید:"

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=text,
        actions=actions,
        list_button_label=lexicon.get("filters_btn"),
    )


def compile_enum_filter_options_response(
    *,
    recipient_id: str,
    node: MenuNode,
    filter_def: dict[str, Any],
    options: list[str],
    tenant_config: dict[str, Any] | None,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    key = str(filter_def["key"])
    label = str(filter_def.get("label") or key)

    actions: list[ActionItem] = [
        ActionItem(id=f"flt:val:{key}:{opt}", title=opt)
        for opt in options[:MAX_LIST_OPTIONS]
    ]
    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=f"لطفاً گزینه مورد نظر برای «{label}» را انتخاب کنید:",
        actions=actions,
        list_button_label=label,
    )


def compile_booking_days_response(
    *,
    recipient_id: str,
    offering: Offering,
    days: list[AvailableDay],
    catalog_node: MenuNode | None,
    tenant_config: dict[str, Any] | None,
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
    if not days:
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=f"*{offering.title}*\n{lexicon.get('no_available_slots')}",
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    actions: list[ActionItem] = [
        ActionItem(
            id=f"bk:day:{offering.id}:{day.date_iso}",
            title=day.label,
            description=f"{day.slot_count} ساعت آزاد",
        )
        for day in days[:MAX_LIST_OPTIONS]
    ]
    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    return CanonicalResponse(
        recipient_id=recipient_id,
        text=f"*{offering.title}*\n{lexicon.get('select_day_prompt')}",
        actions=actions,
        list_button_label="انتخاب روز",
    )


def compile_booking_slots_response(
    *,
    recipient_id: str,
    offering: Offering,
    date_iso: str,
    slots: list[TimeSlot],
    catalog_node: MenuNode | None,
    tenant_config: dict[str, Any] | None,
    notice: str = "",
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, catalog_node)
    if not slots:
        body = f"*{offering.title}* ({date_iso})\n{lexicon.get('no_available_slots')}"
        if notice:
            body = f"{notice}\n\n{body}"
        return CanonicalResponse(
            recipient_id=recipient_id,
            text=body,
            actions=[ActionItem(id="nav:back", title=lexicon.get("back_btn"))],
        )

    actions: list[ActionItem] = [
        ActionItem(
            id=f"bk:slot:{offering.id}:{slot.epoch}",
            title=slot.label,
            description=date_iso,
        )
        for slot in slots[:MAX_LIST_OPTIONS]
    ]
    actions.append(ActionItem(id="nav:back", title=lexicon.get("back_btn")))

    lines = [f"*{offering.title}* ({date_iso})", lexicon.get("select_slot_prompt")]
    if notice:
        lines.insert(0, notice)

    return CanonicalResponse(
        recipient_id=recipient_id,
        text="\n".join(lines),
        actions=actions,
        list_button_label="انتخاب ساعت",
    )


def compile_auth_identifier_prompt(
    *,
    recipient_id: str,
    node: MenuNode | None,
    tenant_config: dict[str, Any] | None,
    error_message: str = "",
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    text = error_message or lexicon.get("auth_prompt_identifier")
    return CanonicalResponse(
        recipient_id=recipient_id,
        text=text,
        actions=[ActionItem(id="auth:cancel", title=lexicon.get("auth_cancel_btn"))],
    )


def compile_auth_otp_prompt(
    *,
    recipient_id: str,
    node: MenuNode | None,
    identifier: str,
    tenant_config: dict[str, Any] | None,
    notice: str = "",
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    text = notice or lexicon.get("auth_otp_sent").format(identifier=identifier)
    return CanonicalResponse(
        recipient_id=recipient_id,
        text=text,
        actions=[
            ActionItem(id="auth:resend", title=lexicon.get("auth_resend_btn")),
            ActionItem(id="auth:cancel", title=lexicon.get("auth_cancel_btn")),
        ],
    )


def compile_member_profile_response(
    *,
    recipient_id: str,
    node: MenuNode | None,
    contact: Contact,
    connected_channels: list[str],
    tenant_config: dict[str, Any] | None,
    notice: str = "",
) -> CanonicalResponse:
    lexicon = LexiconResolver.for_node(tenant_config, node)
    lines: list[str] = [notice or lexicon.get("auth_profile_header")]

    if contact.email:
        lines.append(f"ایمیل: {contact.email}")
    if contact.phone:
        lines.append(f"شماره تماس: {contact.phone}")

    ordered_channels = [ch for ch in CHANNEL_DISPLAY_ORDER if ch in connected_channels]
    ordered_channels.extend(
        sorted(ch for ch in connected_channels if ch not in CHANNEL_DISPLAY_ORDER)
    )
    if ordered_channels:
        labels = [CHANNEL_DISPLAY_LABELS.get(ch, ch) for ch in ordered_channels]
        lines.append("پیام‌رسان‌های متصل: " + "، ".join(labels))

    return CanonicalResponse(
        recipient_id=recipient_id,
        text="\n".join(lines),
        actions=[
            ActionItem(id="auth:logout", title=lexicon.get("auth_logout_btn")),
            ActionItem(id="nav:back", title=lexicon.get("back_btn")),
        ],
    )
