# File: catalog/management/commands/seed_demo_offerings.py
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from catalog.models import Offering
from tenancy.models import Tenant
from tenancy.schema import tenant_schema_context

DEMO_OFFERINGS = [
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۲ خوابه بیلک",
        "summary": "مستاجر فعال با بازدهی پایدار در مرکز دوسلدورف",
        "description": "آپارتمان بازسازی‌شده در منطقه بیلک با دسترسی عالی به مترو و دانشگاه.",
        "base_price": Decimal("295000.00"),
        "attributes": {
            "city": "Düsseldorf",
            "rooms": 2,
            "area_sqm": 68,
            "year_built": 1998,
            "yield_pct": 4.4,
        },
        "media": [
            {
                "type": "image",
                "url": "https://example.com/demo/bilk-living.jpg",
                "caption": "نمای سالن پذیرایی",
            },
            {
                "type": "image",
                "url": "https://example.com/demo/bilk-kitchen.jpg",
                "caption": "آشپزخانه مجهز",
            },
        ],
    },
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۳ خوابه پمپل‌فورت",
        "summary": "موقعیت ممتاز سرمایه‌گذاری با پارکینگ اختصاصی",
        "description": "واحد نورگیر با بالکن رو به حیاط و قرارداد اجاره بلندمدت.",
        "base_price": Decimal("445000.00"),
        "attributes": {
            "city": "Düsseldorf",
            "rooms": 3,
            "area_sqm": 92,
            "year_built": 2012,
            "yield_pct": 4.1,
        },
        "media": [
            {
                "type": "image",
                "url": "https://example.com/demo/pempelfort-1.jpg",
                "caption": "نمای داخلی واحد",
            }
        ],
    },
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۱ خوابه مرکز نویس",
        "summary": "ورود اقتصادی به بازار سرمایه‌گذاری املاک آلمان",
        "description": "گزینه مناسب با هزینه نگهداری پایین در نزدیکی ایستگاه اصلی نویس.",
        "base_price": Decimal("185000.00"),
        "attributes": {
            "city": "Neuss",
            "rooms": 1,
            "area_sqm": 42,
            "year_built": 1995,
            "yield_pct": 4.8,
        },
        "media": [],
    },
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۳ خوابه ارنفلد",
        "summary": "تقاضای اجاره بالا در کلن ارنفلد",
        "description": "واحد خوش‌نقشه با انباری و دسترسی سریع به خطوط قطار شهری.",
        "base_price": Decimal("390000.00"),
        "attributes": {
            "city": "Köln",
            "rooms": 3,
            "area_sqm": 84,
            "year_built": 2006,
            "yield_pct": 4.3,
        },
        "media": [],
    },
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۲ خوابه درندورف",
        "summary": "واحد نوسازی‌شده نزدیک مراکز تجاری",
        "description": "سیستم گرمایش مدرن و کلاس انرژی مناسب برای سرمایه‌گذاری کم‌ریسک.",
        "base_price": Decimal("320000.00"),
        "attributes": {
            "city": "Düsseldorf",
            "rooms": 2,
            "area_sqm": 64,
            "year_built": 2004,
            "yield_pct": 4.5,
        },
        "media": [],
    },
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۴ خوابه میربوش",
        "summary": "واحد خانوادگی در محله آرام و پرتقاضا",
        "description": "دارای تراس بزرگ، دو پارکینگ و قرارداد اجاره معتبر.",
        "base_price": Decimal("510000.00"),
        "attributes": {
            "city": "Meerbusch",
            "rooms": 4,
            "area_sqm": 115,
            "year_built": 2016,
            "yield_pct": 3.9,
        },
        "media": [],
    },
    {
        "category_slug": "re_invest_apt",
        "title": "آپارتمان ۲ خوابه لیندنتال",
        "summary": "منطقه پرطرفدار دانشگاهی در کلن",
        "description": "مناسب اجاره به دانشجویان و متخصصان با ریسک خالی ماندن بسیار پایین.",
        "base_price": Decimal("335000.00"),
        "attributes": {
            "city": "Köln",
            "rooms": 2,
            "area_sqm": 61,
            "year_built": 2001,
            "yield_pct": 4.6,
        },
        "media": [],
    },
    {
        "category_slug": "re_residence_buy",
        "title": "خانه ویلایی ۴ خوابه اوبرکاسل",
        "summary": "مناسب سکونت خانواده با حیاط اختصاصی",
        "description": "دسترسی عالی به مدارس و پارک‌های حاشیه راین.",
        "base_price": Decimal("780000.00"),
        "attributes": {
            "city": "Düsseldorf",
            "rooms": 4,
            "area_sqm": 148,
            "year_built": 2018,
        },
        "media": [],
    },
    {
        "category_slug": "re_rent_home",
        "title": "آپارتمان ۲ خوابه اجاره‌ای نویس",
        "summary": "آماده تحویل با آشپزخانه نصب‌شده",
        "description": "طبقه دوم با آسانسور و بالکن آفتاب‌گیر.",
        "base_price": Decimal("1150.00"),
        "attributes": {
            "city": "Neuss",
            "rooms": 2,
            "area_sqm": 66,
            "year_built": 2010,
        },
        "media": [],
    },
]


class Command(BaseCommand):
    help = "Seed sample real-estate offerings into a tenant schema for testing pagination and filters."

    def add_arguments(self, parser):
        target_group = parser.add_mutually_exclusive_group()
        target_group.add_argument("--slug", help="Target tenant slug.")
        target_group.add_argument(
            "--schema",
            help="Target tenant PostgreSQL schema name (defaults to tenant_demo).",
        )
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Delete existing offerings in the target schema before seeding.",
        )

    def handle(self, *args, **options):
        slug = options.get("slug")
        schema = options.get("schema")

        if slug:
            tenant = Tenant.objects.filter(slug=slug).first()
        else:
            resolved_schema = schema or "tenant_demo"
            tenant = Tenant.objects.filter(schema_name=resolved_schema).first()

        if tenant is None:
            raise CommandError("Target tenant not found.")

        created_count = 0
        updated_count = 0
        base_time = timezone.now()

        with tenant_schema_context(tenant.schema_name):
            if options["clear"]:
                Offering.objects.all().delete()

            for offset, spec in enumerate(DEMO_OFFERINGS):
                # Stagger published_at so keyset pagination order is deterministic.
                published_at = base_time - timedelta(hours=offset)
                _, created = Offering.objects.update_or_create(
                    category_slug=spec["category_slug"],
                    title=spec["title"],
                    defaults={
                        "summary": spec["summary"],
                        "description": spec["description"],
                        "base_price": spec["base_price"],
                        "pricing_model": Offering.PricingModel.FIXED,
                        "currency": "EUR",
                        "fulfillment_mode": Offering.FulfillmentMode.LEAD,
                        "status": Offering.Status.ACTIVE,
                        "attributes": spec["attributes"],
                        "media": spec["media"],
                        "published_at": published_at,
                    },
                )
                if created:
                    created_count += 1
                else:
                    updated_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded demo offerings in '{tenant.schema_name}' "
                f"(created={created_count}, updated={updated_count})."
            )
        )
