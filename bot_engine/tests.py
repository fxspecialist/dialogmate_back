# File: bot_engine/tests.py
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
from django.conf import settings

from cryptography.fernet import Fernet
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from bot_engine.engine import handle_inbound_event
from bot_engine.lexicon import LexiconResolver
from bot_engine.models import ChatSession, Contact
from bot_engine.normalizers import normalize_command_text, parse_numeric_input
from catalog.models import Interaction, MenuNode, Offering
from channels.adapters.base import (
    ActionItem,
    BaseChannelAdapter,
    CanonicalEvent,
    CanonicalResponse,
)
from channels.adapters.instagram import InstagramAdapter
from channels.adapters.telegram import TelegramAdapter
from channels.adapters.whatsapp import WhatsAppAdapter
from channels.models import ChannelAccount, MessageQueue
from channels.worker import run_once
from tenancy.schema import tenant_schema_context
from tenancy.services import provision_tenant

from tenancy.blueprints import apply_blueprint


TEST_FERNET_KEY = Fernet.generate_key().decode("utf-8")


class NormalizerTests(SimpleTestCase):
    def test_parse_numeric_input_persian_units_and_suffixes(self):
        self.assertEqual(parse_numeric_input("۳۵۰,۰۰۰ €"), Decimal("350000"))
        self.assertEqual(parse_numeric_input("350k EUR"), Decimal("350000"))
        self.assertEqual(parse_numeric_input("1.5m"), Decimal("1500000"))
        self.assertEqual(parse_numeric_input("٢٫٥"), Decimal("2.5"))
        self.assertEqual(parse_numeric_input("۳"), Decimal("3"))
        self.assertIsNone(parse_numeric_input("نامعتبر"))
        self.assertIsNone(parse_numeric_input(""))

    def test_normalize_command_text(self):
        self.assertEqual(normalize_command_text("  منوي اصلي "), "منوی اصلی")
        self.assertEqual(normalize_command_text("START"), "start")


class LexiconResolverTests(SimpleTestCase):
    def test_cascading_priority_node_branch_tenant_system(self):
        resolver = LexiconResolver(
            tenant_config={"lexicon": {"more_items_btn": "املاک بیشتر", "back_btn": "برگشت شرکت"}},
            branch_lexicon={"more_items_btn": "سرویس‌های بیشتر"},
            node_lexicon={"more_items_btn": "نظافت‌های بیشتر"},
        )
        self.assertEqual(resolver.get("more_items_btn"), "نظافت‌های بیشتر")
        self.assertEqual(resolver.get("back_btn"), "برگشت شرکت")
        self.assertEqual(resolver.get("clear_filters_btn"), "پاک کردن فیلترها")


class _RecordingHttpResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _RecordingHttpClient:
    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return _RecordingHttpResponse({"messages": [{"id": f"wamid.OUT_{len(self.calls)}"}]})


class _DummyAccount:
    id = 99
    external_account_id = "100200300"

    def get_credentials(self) -> dict:
        return {"access_token": "tok_media_test"}


class WhatsAppMediaSendingTests(SimpleTestCase):
    def test_sends_media_attachments_before_interactive_message(self):
        recorder = _RecordingHttpClient()
        adapter = WhatsAppAdapter(http_client=recorder)
        response = CanonicalResponse(
            recipient_id="4917612345678",
            text="*آپارتمان بیلک*\nقیمت: 295,000€",
            actions=[
                ActionItem(id="fav:1", title="افزودن به علاقه‌مندی"),
                ActionItem(id="nav:back", title="بازگشت"),
            ],
            media=[
                {
                    "type": "image",
                    "wa_media_id": "media_id_1",
                    "url": "https://example.com/ignored-when-id-exists.jpg",
                    "caption": "نمای سالن",
                },
                {
                    "type": "image",
                    "url": "https://example.com/kitchen.jpg",
                    "caption": "آشپزخانه",
                },
                {
                    "type": "unsupported_type",
                    "url": "https://example.com/skip.bin",
                },
                {
                    "type": "image",
                },
            ],
        )

        result = adapter.send_response(_DummyAccount(), response)

        self.assertEqual(len(recorder.calls), 3)
        self.assertEqual(recorder.calls[0]["json"]["type"], "image")
        self.assertEqual(recorder.calls[0]["json"]["image"]["id"], "media_id_1")
        self.assertNotIn("link", recorder.calls[0]["json"]["image"])

        self.assertEqual(recorder.calls[1]["json"]["type"], "image")
        self.assertEqual(
            recorder.calls[1]["json"]["image"]["link"],
            "https://example.com/kitchen.jpg",
        )

        self.assertEqual(recorder.calls[2]["json"]["type"], "interactive")
        self.assertEqual(recorder.calls[2]["json"]["interactive"]["type"], "button")
        self.assertEqual(result["messages"][0]["id"], "wamid.OUT_3")


class _CaptureAdapter(BaseChannelAdapter):
    def __init__(self):
        self.sent: list[CanonicalResponse] = []

    def verify_signature(self, raw_body, headers, secret) -> bool:
        return True

    def parse_webhook_payload(self, payload):
        return []

    def send_response(self, account, response: CanonicalResponse) -> dict:
        self.sent.append(response)
        return {"messages": [{"id": "wamid.CAPTURED"}]}


@override_settings(CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY)
class BotEngineFlowTests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.tenant = self._provision_real_estate_tenant("be-demo")
        self.account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.WHATSAPP,
            external_account_id="900800700",
            display_name="Real Estate Bot",
        )
        self.account.set_credentials({"access_token": "tok_be"})
        self.account.save()
        self.user_id = "49176999888"

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision_real_estate_tenant(self, slug: str):
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name="BordBord Real Estate",
            schema_name=schema_name,
            blueprint="real_estate_de_v1",
            verbosity=0,
        )
        config = dict(tenant.config)
        config["privacy_policy_url"] = "https://example.de/datenschutz"
        config["lead_handoff_minutes"] = 60
        tenant.config = config
        tenant.save(update_fields=["config", "updated_at"])
        return tenant

    def _send_event(
        self,
        *,
        event_type: str = "text",
        text: str | None = None,
        action_id: str | None = None,
        msg_seq: int = 1,
    ) -> CanonicalResponse | None:
        event = CanonicalEvent(
            channel="whatsapp",
            external_user_id=self.user_id,
            message_id=f"wamid.BE_{msg_seq}",
            event_type=event_type,
            text=text,
            action_id=action_id,
        )
        with tenant_schema_context(self.tenant.schema_name):
            return handle_inbound_event(event, self.account)

    def _accept_consent(self) -> CanonicalResponse:
        first = self._send_event(event_type="text", text="سلام", msg_seq=1)
        self.assertIsNotNone(first)
        second = self._send_event(event_type="action", action_id="consent:accept", msg_seq=2)
        self.assertIsNotNone(second)
        return second

    def _seed_seven_invest_offerings(self) -> list[int]:
        specs = [
            ("آپارتمان ۱", "Düsseldorf", 280000, 2, 65),
            ("آپارتمان ۲", "Düsseldorf", 340000, 3, 88),
            ("آپارتمان ۳", "Düsseldorf", 460000, 4, 110),
            ("آپارتمان ۴", "Neuss", 210000, 2, 55),
            ("آپارتمان ۵", "Köln", 310000, 2, 62),
            ("آپارتمان ۶", "Köln", 390000, 3, 85),
            ("آپارتمان ۷", "Meerbusch", 520000, 4, 120),
        ]
        ids: list[int] = []
        base_time = timezone.now()
        with tenant_schema_context(self.tenant.schema_name):
            for idx, (title, city, price, rooms, area) in enumerate(specs):
                offering = Offering.objects.create(
                    category_slug="re_invest_apt",
                    title=title,
                    summary=f"خلاصه {title}",
                    description=f"توضیحات کامل {title}",
                    base_price=Decimal(str(price)),
                    attributes={"city": city, "rooms": rooms, "area_sqm": area},
                    media=[
                        {
                            "type": "image",
                            "url": f"https://example.com/img-{idx + 1}.jpg",
                            "caption": title,
                        }
                    ],
                    published_at=base_time - timedelta(minutes=idx),
                )
                ids.append(offering.id)
        return ids

    def test_dsgvo_consent_gate_and_menu_visibility(self):
        self._seed_seven_invest_offerings()

        consent_resp = self._send_event(event_type="text", text="سلام", msg_seq=1)
        self.assertIsNotNone(consent_resp)
        self.assertIn("https://example.de/datenschutz", consent_resp.text)
        self.assertEqual([a.id for a in consent_resp.actions], ["consent:accept"])

        root_resp = self._send_event(event_type="action", action_id="consent:accept", msg_seq=2)
        self.assertIsNotNone(root_resp)
        action_ids = [a.id for a in root_resp.actions]

        # invest_apt has offerings -> visible; invest_multi has none -> hidden; membership disabled -> hidden.
        self.assertIn("m:invest_apt", action_ids)
        self.assertIn("m:root_favorites", action_ids)
        self.assertNotIn("m:invest_multi", action_ids)
        self.assertNotIn("m:member_login", action_ids)

        with tenant_schema_context(self.tenant.schema_name):
            contact = Contact.objects.get()
            self.assertIsNotNone(contact.consent_at)

    def test_five_item_pagination_and_cursor_without_duplicates(self):
        self._seed_seven_invest_offerings()
        self._accept_consent()

        branch_resp = self._send_event(event_type="action", action_id="m:invest_apt", msg_seq=3)
        self.assertIn("m:invest_apt_help", [a.id for a in branch_resp.actions])
        self.assertIn("m:invest_apt_search", [a.id for a in branch_resp.actions])

        help_resp = self._send_event(event_type="action", action_id="m:invest_apt_help", msg_seq=4)
        self.assertEqual(
            [a.id for a in help_resp.actions],
            ["m:invest_apt_search", "nav:back"],
        )

        page1 = self._send_event(event_type="action", action_id="m:invest_apt_search", msg_seq=5)
        page1_ids = [a.id for a in page1.actions]
        page1_items = [aid for aid in page1_ids if aid.startswith("v:")]
        self.assertEqual(len(page1_items), 5)
        self.assertIn("p:next", page1_ids)
        self.assertIn("flt:menu", page1_ids)
        self.assertNotIn("flt:clear", page1_ids)

        page2 = self._send_event(event_type="action", action_id="p:next", msg_seq=6)
        page2_ids = [a.id for a in page2.actions]
        page2_items = [aid for aid in page2_ids if aid.startswith("v:")]
        self.assertEqual(len(page2_items), 2)
        self.assertNotIn("p:next", page2_ids)
        self.assertEqual(set(page1_items).intersection(set(page2_items)), set())

    def test_dynamic_filters_city_price_rooms_and_clear(self):
        seeded_ids = self._seed_seven_invest_offerings()
        self._accept_consent()
        self._send_event(event_type="action", action_id="m:invest_apt_search", msg_seq=3)

        flt_menu = self._send_event(event_type="action", action_id="flt:menu", msg_seq=4)
        self.assertEqual(
            [a.id for a in flt_menu.actions],
            ["flt:set:city", "flt:set:max_price", "flt:set:min_rooms", "nav:back"],
        )

        city_opts = self._send_event(event_type="action", action_id="flt:set:city", msg_seq=5)
        self.assertIn("flt:val:city:Düsseldorf", [a.id for a in city_opts.actions])

        after_city = self._send_event(
            event_type="action",
            action_id="flt:val:city:Düsseldorf",
            msg_seq=6,
        )
        self.assertIn("فیلترهای فعال", after_city.text)
        self.assertIn("Düsseldorf", after_city.text)
        self.assertIn("flt:clear", [a.id for a in after_city.actions])
        self.assertEqual(
            len([a for a in after_city.actions if a.id.startswith("v:")]),
            3,
        )

        self._send_event(event_type="action", action_id="flt:set:max_price", msg_seq=7)
        bad_input = self._send_event(event_type="text", text="قیمت ارزان", msg_seq=8)
        self.assertIn("عدد معتبر", bad_input.text)

        after_price = self._send_event(event_type="text", text="۳۵۰,۰۰۰ €", msg_seq=9)
        self.assertEqual(
            len([a for a in after_price.actions if a.id.startswith("v:")]),
            2,
        )

        self._send_event(event_type="action", action_id="flt:set:min_rooms", msg_seq=10)
        after_rooms = self._send_event(event_type="text", text="۳", msg_seq=11)
        matched_items = [a.id for a in after_rooms.actions if a.id.startswith("v:")]
        # Only "آپارتمان ۲" (Düsseldorf, 340k, 3 rooms) matches all three filters.
        self.assertEqual(matched_items, [f"v:{seeded_ids[1]}"])

        cleared = self._send_event(event_type="action", action_id="flt:clear", msg_seq=12)
        self.assertNotIn("فیلترهای فعال", cleared.text)
        self.assertNotIn("flt:clear", [a.id for a in cleared.actions])
        self.assertEqual(len([a for a in cleared.actions if a.id.startswith("v:")]), 5)

    def test_dynamic_enum_filter_hidden_when_single_city(self):
        with tenant_schema_context(self.tenant.schema_name):
            Offering.objects.create(
                category_slug="re_invest_apt",
                title="تک ملک",
                base_price=Decimal("250000"),
                attributes={"city": "Düsseldorf", "rooms": 2},
            )

        self._accept_consent()
        self._send_event(event_type="action", action_id="m:invest_apt_search", msg_seq=3)
        flt_menu = self._send_event(event_type="action", action_id="flt:menu", msg_seq=4)
        self.assertNotIn("flt:set:city", [a.id for a in flt_menu.actions])
        self.assertIn("flt:set:max_price", [a.id for a in flt_menu.actions])

    def test_offering_detail_favorites_lead_handoff_and_back(self):
        seeded_ids = self._seed_seven_invest_offerings()
        target_id = seeded_ids[0]
        self._accept_consent()
        self._send_event(event_type="action", action_id="m:invest_apt_search", msg_seq=3)
        self._send_event(event_type="action", action_id="flt:val:city:Düsseldorf", msg_seq=4)

        detail = self._send_event(event_type="action", action_id=f"v:{target_id}", msg_seq=5)
        self.assertEqual(len(detail.media), 1)
        self.assertIn(f"fav:{target_id}", [a.id for a in detail.actions])
        self.assertIn(f"cta:lead:{target_id}", [a.id for a in detail.actions])

        fav_added = self._send_event(event_type="action", action_id=f"fav:{target_id}", msg_seq=6)
        fav_btn = next(a for a in fav_added.actions if a.id == f"fav:{target_id}")
        self.assertIn("حذف", fav_btn.title)

        fav_list = self._send_event(event_type="action", action_id="m:root_favorites", msg_seq=7)
        self.assertIn(f"v:{target_id}", [a.id for a in fav_list.actions])

        back_to_detail = self._send_event(event_type="action", action_id="nav:back", msg_seq=8)
        self.assertIn(f"cta:lead:{target_id}", [a.id for a in back_to_detail.actions])

        fav_removed = self._send_event(event_type="action", action_id=f"fav:{target_id}", msg_seq=9)
        fav_btn_after = next(a for a in fav_removed.actions if a.id == f"fav:{target_id}")
        self.assertIn("افزودن", fav_btn_after.title)

        lead_resp = self._send_event(event_type="action", action_id=f"cta:lead:{target_id}", msg_seq=10)
        self.assertIn("ثبت شد", lead_resp.text)

        with tenant_schema_context(self.tenant.schema_name):
            lead = Interaction.objects.get(kind=Interaction.Kind.LEAD)
            self.assertEqual(lead.offering_id, target_id)
            self.assertEqual(lead.payload["active_filters"], {"city": "Düsseldorf"})

        # Bot must stay silent while bot_paused_until is active (Human Handoff).
        silenced = self._send_event(event_type="text", text="سلام مجدد", msg_seq=11)
        self.assertIsNone(silenced)

    def test_worker_uses_bot_engine_by_default_end_to_end(self):
        MessageQueue.objects.create(
            direction=MessageQueue.Direction.INBOUND,
            tenant_schema=self.tenant.schema_name,
            channel_account=self.account,
            payload={
                "channel": "whatsapp",
                "external_user_id": "49176000999",
                "message_id": "wamid.E2E_1",
                "event_type": "text",
                "text": "سلام",
            },
        )
        capture = _CaptureAdapter()
        in_count, out_count = run_once(adapter_resolver=lambda _ch: capture)

        self.assertEqual((in_count, out_count), (1, 1))
        self.assertEqual(len(capture.sent), 1)
        self.assertEqual([a.id for a in capture.sent[0].actions], ["consent:accept"])

        with tenant_schema_context(self.tenant.schema_name):
            self.assertEqual(ChatSession.objects.count(), 1)
            self.assertEqual(MenuNode.objects.filter(code="root").count(), 1)

    def test_hybrid_real_estate_and_services_blueprint_with_booking_conflict(self):
        apply_blueprint(self.tenant, "services_de_v1")
        self.tenant.refresh_from_db()
        self._seed_seven_invest_offerings()

        with tenant_schema_context(self.tenant.schema_name):
            service_offering = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت کامل آپارتمان",
                summary="تیم حرفه‌ای نظافت در دوسلدورف",
                base_price=Decimal("85.00"),
                pricing_model=Offering.PricingModel.HOURLY,
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={
                    "city": "Düsseldorf",
                    "duration_min": 60,
                    "resource_key": "clean_1",
                    "booking": {
                        "working_weekdays": [0, 1, 2, 3, 4, 5, 6],
                        "workday_start": "08:00",
                        "workday_end": "20:00",
                        "days_ahead": 7,
                        "min_lead_minutes": 15,
                    },
                },
            )
            service_id = service_offering.id

        root_resp = self._accept_consent()
        root_ids = [a.id for a in root_resp.actions]
        self.assertIn("m:invest_apt", root_ids)
        self.assertIn("m:services_root", root_ids)

        # Real estate branch uses real-estate lexicon.
        re_page = self._send_event(event_type="action", action_id="m:invest_apt_search", msg_seq=3)
        re_more = next(a for a in re_page.actions if a.id == "p:next")
        self.assertEqual(re_more.title, "املاک بیشتر")

        # Services branch uses branch-scoped service lexicon.
        svc_menu = self._send_event(event_type="action", action_id="m:services_root", msg_seq=4)
        svc_menu_ids = [a.id for a in svc_menu.actions]
        self.assertIn("m:services_cleaning", svc_menu_ids)
        self.assertNotIn("m:services_viewing", svc_menu_ids)

        svc_list = self._send_event(event_type="action", action_id="m:services_cleaning", msg_seq=5)
        self.assertIn(f"v:{service_id}", [a.id for a in svc_list.actions])

        svc_detail = self._send_event(event_type="action", action_id=f"v:{service_id}", msg_seq=6)
        book_btn = next(a for a in svc_detail.actions if a.id == f"cta:book:{service_id}")
        self.assertEqual(book_btn.title, "رزرو نوبت")

        days_resp = self._send_event(
            event_type="action",
            action_id=f"cta:book:{service_id}",
            msg_seq=7,
        )
        first_day_action = next(a for a in days_resp.actions if a.id.startswith("bk:day:"))

        slots_resp = self._send_event(
            event_type="action",
            action_id=first_day_action.id,
            msg_seq=8,
        )
        first_slot_action = next(a for a in slots_resp.actions if a.id.startswith("bk:slot:"))

        confirmed = self._send_event(
            event_type="action",
            action_id=first_slot_action.id,
            msg_seq=9,
        )
        self.assertIn("ثبت شد", confirmed.text)

        # A second user attempting the exact same slot must receive a conflict notice and fresh slots.
        second_user_event = CanonicalEvent(
            channel="whatsapp",
            external_user_id="49176111222",
            message_id="wamid.CONFLICT_1",
            event_type="action",
            action_id=first_slot_action.id,
        )
        with tenant_schema_context(self.tenant.schema_name):
            second_contact = Contact.objects.create(consent_at=timezone.now())
            ChatSession.objects.create(
                contact=second_contact,
                channel="whatsapp",
                external_user_id="49176111222",
                context={"current_node": "services_cleaning", "nav_stack": ["root"]},
            )
            conflict_resp = handle_inbound_event(second_user_event, self.account)

        self.assertIsNotNone(conflict_resp)
        self.assertIn("رزرو شد", conflict_resp.text)
        self.assertNotIn(first_slot_action.id, [a.id for a in conflict_resp.actions])

    def test_whatsapp_filter_flow_submission_clearing_and_non_whatsapp_fallback(self):
        seeded_ids = self._seed_seven_invest_offerings()

        config = dict(self.tenant.config)
        config["whatsapp_flows"] = {
            "catalog_filter": {
                "flow_id": "9988776655",
                "screen": "FILTER_SCREEN",
                "cta": "تنظیم فیلترها",
            }
        }
        self.tenant.config = config
        self.tenant.save(update_fields=["config", "updated_at"])

        self._accept_consent()
        self._send_event(event_type="action", action_id="m:invest_apt_search", msg_seq=3)

        # On WhatsApp with flow_id configured, flt:menu returns a WhatsApp Flow payload.
        flow_prompt = self._send_event(event_type="action", action_id="flt:menu", msg_seq=4)
        self.assertIsNotNone(flow_prompt.flow)
        self.assertEqual(flow_prompt.flow["flow_id"], "9988776655")
        self.assertEqual(flow_prompt.flow["flow_token"], "flt:invest_apt_search")
        init_data = flow_prompt.flow["action_payload"]["data"]
        self.assertTrue(init_data["show_city"])
        self.assertEqual(init_data["city_options"][0]["id"], "__all__")

        wa_payload = WhatsAppAdapter().build_api_payload(flow_prompt)
        self.assertEqual(wa_payload["interactive"]["type"], "flow")

        # Submitting all three filters at once via nfm_reply updates results immediately.
        flow_submit_event = CanonicalEvent(
            channel="whatsapp",
            external_user_id=self.user_id,
            message_id="wamid.FLOW_SUB_1",
            event_type="flow",
            form_data={
                "flow_token": "flt:invest_apt_search",
                "city": "Düsseldorf",
                "max_price": "۳۵۰,۰۰۰",
                "min_rooms": "۳",
            },
        )
        with tenant_schema_context(self.tenant.schema_name):
            filtered = handle_inbound_event(flow_submit_event, self.account)

        matched_ids = [a.id for a in filtered.actions if a.id.startswith("v:")]
        self.assertEqual(matched_ids, [f"v:{seeded_ids[1]}"])
        self.assertIn("Düsseldorf", filtered.text)

        # Invalid numeric field returns validation error without wiping valid state.
        bad_flow_event = CanonicalEvent(
            channel="whatsapp",
            external_user_id=self.user_id,
            message_id="wamid.FLOW_SUB_BAD",
            event_type="flow",
            form_data={
                "flow_token": "flt:invest_apt_search",
                "max_price": "ارزان",
            },
        )
        with tenant_schema_context(self.tenant.schema_name):
            bad_resp = handle_inbound_event(bad_flow_event, self.account)
        self.assertIn("نامعتبر", bad_resp.text)

        # Submitting __all__ and empty strings clears filters.
        clear_flow_event = CanonicalEvent(
            channel="whatsapp",
            external_user_id=self.user_id,
            message_id="wamid.FLOW_SUB_CLEAR",
            event_type="flow",
            form_data={
                "flow_token": "flt:invest_apt_search",
                "city": "__all__",
                "max_price": "",
                "min_rooms": "",
            },
        )
        with tenant_schema_context(self.tenant.schema_name):
            cleared = handle_inbound_event(clear_flow_event, self.account)
        self.assertNotIn("فیلترهای فعال", cleared.text)
        self.assertEqual(len([a for a in cleared.actions if a.id.startswith("v:")]), 5)

        # Non-WhatsApp channels always fall back to the step-by-step filter menu.
        tg_event = CanonicalEvent(
            channel="telegram",
            external_user_id="tg_user_1",
            message_id="tg_msg_1",
            event_type="action",
            action_id="flt:menu",
        )
        with tenant_schema_context(self.tenant.schema_name):
            tg_contact = Contact.objects.create(consent_at=timezone.now())
            ChatSession.objects.create(
                contact=tg_contact,
                channel="telegram",
                external_user_id="tg_user_1",
                context={
                    "current_node": "invest_apt_search",
                    "catalog_node": "invest_apt_search",
                    "nav_stack": ["root", "invest_apt_search"],
                    "active_filters": {},
                },
            )
            tg_resp = handle_inbound_event(tg_event, self.account)

        self.assertIsNone(tg_resp.flow)
        self.assertIn("flt:set:city", [a.id for a in tg_resp.actions])

    def test_sample_real_estate_filter_flow_json_is_valid(self):
        flow_path = (
            Path(settings.BASE_DIR)
            / "blueprints"
            / "whatsapp_flows"
            / "real_estate_filter_flow_v3.json"
        )
        with flow_path.open("r", encoding="utf-8") as fh:
            flow_json = json.load(fh)

        self.assertEqual(flow_json["version"], "3.1")
        self.assertEqual(flow_json["screens"][0]["id"], "FILTER_SCREEN")
        self.assertTrue(flow_json["screens"][0]["terminal"])

    def test_session_isolation_for_same_external_user_id_across_three_channels(self):
        self._seed_seven_invest_offerings()
        shared_user_id = "shared_user_123"
        seq = 100

        def send_on(channel: str, *, event_type: str = "text", text=None, action_id=None):
            nonlocal seq
            seq += 1
            event = CanonicalEvent(
                channel=channel,
                external_user_id=shared_user_id,
                message_id=f"wamid.ISO_{channel}_{seq}",
                event_type=event_type,
                text=text,
                action_id=action_id,
            )
            with tenant_schema_context(self.tenant.schema_name):
                return handle_inbound_event(event, self.account)

        for ch in ("whatsapp", "telegram", "instagram"):
            consent = send_on(ch, event_type="text", text="سلام")
            self.assertEqual([a.id for a in consent.actions], ["consent:accept"])
            send_on(ch, event_type="action", action_id="consent:accept")

        # Put each channel in a different node and filter state using the exact same user ID.
        send_on("whatsapp", event_type="action", action_id="m:invest_apt_search")
        send_on("whatsapp", event_type="action", action_id="flt:val:city:Düsseldorf")

        send_on("telegram", event_type="action", action_id="m:invest_apt_search")
        send_on("telegram", event_type="action", action_id="flt:val:city:Köln")

        send_on("instagram", event_type="action", action_id="m:invest_apt")

        with tenant_schema_context(self.tenant.schema_name):
            sessions = {
                s.channel: s
                for s in ChatSession.objects.filter(external_user_id=shared_user_id)
            }
            self.assertEqual(set(sessions.keys()), {"whatsapp", "telegram", "instagram"})

            self.assertEqual(sessions["whatsapp"].context["current_node"], "invest_apt_search")
            self.assertEqual(
                sessions["whatsapp"].context["active_filters"],
                {"city": "Düsseldorf"},
            )

            self.assertEqual(sessions["telegram"].context["current_node"], "invest_apt_search")
            self.assertEqual(
                sessions["telegram"].context["active_filters"],
                {"city": "Köln"},
            )

            self.assertEqual(sessions["instagram"].context["current_node"], "invest_apt")
            self.assertEqual(sessions["instagram"].context["active_filters"], {})
            self.assertEqual(
                sessions["instagram"].context["nav_stack"],
                ["root", "invest_apt"],
            )

    def test_instagram_filter_flow_fallback_and_start_command_resets_conversation(self):
        self._seed_seven_invest_offerings()

        config = dict(self.tenant.config)
        config["whatsapp_flows"] = {
            "catalog_filter": {
                "flow_id": "9988776655",
                "screen": "FILTER_SCREEN",
                "cta": "تنظیم فیلترها",
            }
        }
        self.tenant.config = config
        self.tenant.save(update_fields=["config", "updated_at"])

        ig_user_id = "ig_fallback_user_1"
        seq = 200

        def send_ig(*, event_type: str = "text", text=None, action_id=None):
            nonlocal seq
            seq += 1
            event = CanonicalEvent(
                channel="instagram",
                external_user_id=ig_user_id,
                message_id=f"ig_msg_{seq}",
                event_type=event_type,
                text=text,
                action_id=action_id,
            )
            with tenant_schema_context(self.tenant.schema_name):
                return handle_inbound_event(event, self.account)

        send_ig(event_type="text", text="سلام")
        send_ig(event_type="action", action_id="consent:accept")
        send_ig(event_type="action", action_id="m:invest_apt_search")
        send_ig(event_type="action", action_id="flt:val:city:Düsseldorf")

        # Even with whatsapp_flows enabled on the tenant, Instagram must fall back to step-by-step filters.
        flt_resp = send_ig(event_type="action", action_id="flt:menu")
        self.assertIsNone(flt_resp.flow)
        flt_action_ids = [a.id for a in flt_resp.actions]
        self.assertIn("flt:set:city", flt_action_ids)
        self.assertIn("flt:set:max_price", flt_action_ids)
        self.assertIn("flt:clear", flt_action_ids)

        # Sending /start mid-conversation must reset state and return to the root menu.
        reset_resp = send_ig(event_type="text", text="/start")
        reset_action_ids = [a.id for a in reset_resp.actions]
        self.assertIn("m:invest_apt", reset_action_ids)
        self.assertNotIn("nav:back", reset_action_ids)

        with tenant_schema_context(self.tenant.schema_name):
            session = ChatSession.objects.get(
                channel="instagram",
                external_user_id=ig_user_id,
            )
            self.assertEqual(session.context["current_node"], "root")
            self.assertEqual(session.context["nav_stack"], ["root"])
            self.assertEqual(session.context["active_filters"], {})
            self.assertIsNone(session.context["awaiting_input"])
