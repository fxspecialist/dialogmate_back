# File: bot_engine/lexicon.py
from typing import Any

from catalog.models import MenuNode

SYSTEM_DEFAULT_LEXICON: dict[str, str] = {
    "item_singular": "مورد",
    "item_plural": "موارد",
    "more_items_btn": "موارد بیشتر",
    "more_items_desc": "نمایش ۵ مورد بعدی",
    "primary_cta_btn": "ثبت درخواست",
    "empty_results": "موردی با این فیلترها پیدا نشد.",
    "list_button_label": "مشاهده گزینه‌ها",
    "search_list_button_label": "مشاهده و فیلتر",
    "results_section_title": "نتایج",
    "controls_section_title": "مدیریت جستجو",
    "filters_btn": "تنظیم فیلترها",
    "filters_desc": "انتخاب یا تغییر فیلترها",
    "clear_filters_btn": "پاک کردن فیلترها",
    "clear_filters_desc": "حذف تمام فیلترهای فعال",
    "back_btn": "بازگشت",
    "main_menu_btn": "منوی اصلی",
    "search_btn": "جستجو",
    "add_favorite_btn": "افزودن به علاقه‌مندی",
    "remove_favorite_btn": "حذف از علاقه‌مندی",
    "favorite_added_msg": "به علاقه‌مندی‌های شما اضافه شد.",
    "favorite_removed_msg": "از علاقه‌مندی‌های شما حذف شد.",
    "empty_favorites": "هنوز موردی به علاقه‌مندی‌ها اضافه نکرده‌اید.",
    "lead_confirmed": "درخواست شما با موفقیت ثبت شد. همکاران ما به‌زودی با شما تماس می‌گیرند.",
    "consent_prompt": "پیش از شروع، لطفاً قوانین حریم خصوصی را مطالعه و تأیید کنید.",
    "consent_accept_btn": "شروع و پذیرش قوانین",
    "unknown_input": "پیام شما قابل تشخیص نبود. لطفاً از دکمه‌های زیر استفاده کنید.",
    "invalid_number": "لطفاً فقط یک عدد معتبر وارد کنید (مثلاً 350000).",
    "offering_not_found": "این مورد دیگر در دسترس نیست.",
    "book_cta_btn": "رزرو نوبت",
    "select_day_prompt": "لطفاً روز مورد نظر برای رزرو را انتخاب کنید:",
    "select_slot_prompt": "لطفاً ساعت آزاد مورد نظر را انتخاب کنید:",
    "no_available_slots": "در روزهای آینده زمان خالی برای این سرویس وجود ندارد.",
    "slot_taken_msg": "متأسفانه این ساعت لحظاتی پیش رزرو شد. لطفاً ساعت دیگری انتخاب کنید:",
    "booking_confirmed": "نوبت شما با موفقیت ثبت شد.",
    "auth_prompt_identifier": "برای ورود به حساب کاربری و همگام‌سازی اطلاعات بین پیام‌رسان‌ها، لطفاً ایمیل خود را وارد کنید:",
    "auth_invalid_identifier": "فرمت ایمیل واردشده معتبر نیست. لطفاً یک ایمیل صحیح وارد کنید (مثلاً name@example.com):",
    "auth_unsupported_identifier": "در حال حاضر ورود فقط از طریق ایمیل فعال است. لطفاً ایمیل خود را وارد کنید:",
    "auth_otp_sent": "کد تایید ۶ رقمی به «{identifier}» ارسال شد. لطفاً کد را وارد کنید:",
    "auth_otp_invalid_format": "لطفاً یک کد عددی ۶ رقمی معتبر وارد کنید:",
    "auth_otp_invalid_code": "کد واردشده نادرست است. تعداد تلاش باقی‌مانده: {remaining}",
    "auth_otp_expired": "مهلت کد تایید به پایان رسید. لطفاً دوباره وارد بخش ورود اعضا شوید.",
    "auth_otp_locked": "تعداد تلاش‌های ناموفق به سقف مجاز رسید. لطفاً کمی بعد دوباره تلاش کنید.",
    "auth_resend_btn": "ارسال مجدد کد",
    "auth_resend_cooldown": "لطفاً {wait_seconds} ثانیه صبر کنید و دوباره درخواست ارسال کد بدهید.",
    "auth_resend_limit": "به سقف مجاز ارسال مجدد کد رسیدید. لطفاً کمی بعد دوباره تلاش کنید.",
    "auth_cancel_btn": "انصراف",
    "auth_logout_btn": "خروج از حساب",
    "auth_login_success": "ورود شما با موفقیت انجام شد.",
    "auth_login_merged": "ورود شما با موفقیت انجام شد و اطلاعات این پیام‌رسان با حساب کاربری شما همگام‌سازی شد.",
    "auth_logout_success": "خروج از حساب در این پیام‌رسان انجام شد. اطلاعات حساب کاربری شما همچنان محفوظ است.",
    "auth_profile_header": "حساب کاربری شما فعال است.",
}


class LexiconResolver:
    def __init__(
        self,
        tenant_config: dict[str, Any] | None = None,
        branch_lexicon: dict[str, Any] | None = None,
        node_lexicon: dict[str, Any] | None = None,
    ):
        tenant_lexicon = (tenant_config or {}).get("lexicon") or {}
        # Priority: node -> branch -> tenant -> system defaults.
        self._layers: tuple[dict[str, Any], ...] = (
            node_lexicon if isinstance(node_lexicon, dict) else {},
            branch_lexicon if isinstance(branch_lexicon, dict) else {},
            tenant_lexicon if isinstance(tenant_lexicon, dict) else {},
            SYSTEM_DEFAULT_LEXICON,
        )

    def get(self, key: str, default: str = "") -> str:
        for layer in self._layers:
            value = layer.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return default

    @classmethod
    def for_node(
        cls,
        tenant_config: dict[str, Any] | None,
        node: MenuNode | None,
    ) -> "LexiconResolver":
        node_lexicon = (node.config or {}).get("lexicon") if node is not None else None
        branch_lexicon = None
        if node is not None and node.parent_id is not None:
            parent = node.parent
            if parent is not None:
                branch_lexicon = (parent.config or {}).get("lexicon")
        return cls(
            tenant_config=tenant_config,
            branch_lexicon=branch_lexicon,
            node_lexicon=node_lexicon,
        )
