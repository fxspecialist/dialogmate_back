# File: channels/tests.py
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import hashlib
import hmac
import json

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from bot_engine.models import ChatSession, Contact
from catalog.booking import create_booking
from catalog.models import Interaction, Offering
from channels.notifications import (
    CustomerServiceWindowExpiredError,
    build_template_spec,
    dispatch_booking_reminders_for_tenant,
    enqueue_proactive_message,
    is_within_24h_window,
)
from tenancy.services import provision_tenant


from channels.adapters.base import ActionItem, BaseChannelAdapter, CanonicalResponse
from channels.adapters.instagram import InstagramAdapter
from channels.adapters.telegram import TelegramAdapter
from channels.adapters.whatsapp import WhatsAppAdapter
from channels.crypto import decrypt_json, decrypt_text, encrypt_json, encrypt_text
from channels.models import ChannelAccount, MessageQueue, ProcessedEvent
from channels.worker import (
    claim_next_job,
    process_inbound_job,
    process_outbound_job,
    reclaim_stale_processing_jobs,
    run_once,
)
from tenancy.blueprints import apply_blueprint
from tenancy.models import Tenant
from tenancy.schema import get_current_schema, tenant_schema_context
from tenancy.services import create_postgres_schema

TEST_FERNET_KEY = Fernet.generate_key().decode("utf-8")


def _sign_body(raw_body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _sample_wa_text_payload(
    *,
    phone_number_id: str = "100200300",
    sender: str = "4917612345678",
    message_id: str = "wamid.TEST_001",
    body: str = "سلام",
) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba_1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "49211000000",
                                "phone_number_id": phone_number_id,
                            },
                            "messages": [
                                {
                                    "from": sender,
                                    "id": message_id,
                                    "timestamp": "1735120000",
                                    "type": "text",
                                    "text": {"body": body},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


@override_settings(CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY)
class CryptoTests(SimpleTestCase):
    def test_encrypt_and_decrypt_text_and_json(self):
        secret_token = "EAAG_super_secret"
        encrypted = encrypt_text(secret_token)
        self.assertNotEqual(encrypted, secret_token)
        self.assertEqual(decrypt_text(encrypted), secret_token)

        payload = {"access_token": "tok_123", "verify_token": "ver_456"}
        encrypted_json = encrypt_json(payload)
        self.assertEqual(decrypt_json(encrypted_json), payload)

    @override_settings(CHANNEL_ENCRYPTION_KEY="")
    def test_missing_key_raises_improperly_configured(self):
        with self.assertRaises(ImproperlyConfigured):
            encrypt_text("secret")

    def test_tampered_ciphertext_raises_value_error(self):
        encrypted = encrypt_text("hello")
        replacement = "A" if encrypted[10] != "A" else "B"
        tampered = f"{encrypted[:10]}{replacement}{encrypted[11:]}"
        with self.assertRaises(ValueError):
            decrypt_text(tampered)


class WhatsAppAdapterTests(SimpleTestCase):
    def setUp(self):
        self.adapter = WhatsAppAdapter()

    def test_verify_signature(self):
        body = b'{"hello":"world"}'
        secret = "my_app_secret"
        valid_sig = _sign_body(body, secret)

        self.assertTrue(
            self.adapter.verify_signature(body, {"X-Hub-Signature-256": valid_sig}, secret)
        )
        self.assertFalse(
            self.adapter.verify_signature(body, {"X-Hub-Signature-256": "sha256=bad"}, secret)
        )
        self.assertFalse(self.adapter.verify_signature(body, {}, secret))
        self.assertFalse(
            self.adapter.verify_signature(body, {"X-Hub-Signature-256": valid_sig}, "")
        )

    def test_parse_text_interactive_and_ignore_statuses(self):
        text_payload = _sample_wa_text_payload(body="خرید آپارتمان")
        parsed = self.adapter.parse_webhook_payload(text_payload)
        self.assertEqual(len(parsed), 1)
        account_id, event = parsed[0]
        self.assertEqual(account_id, "100200300")
        self.assertEqual(event.event_type, "text")
        self.assertEqual(event.text, "خرید آپارتمان")

        interactive_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "100200300"},
                                "messages": [
                                    {
                                        "from": "4917612345678",
                                        "id": "wamid.INT_1",
                                        "type": "interactive",
                                        "interactive": {
                                            "type": "list_reply",
                                            "list_reply": {
                                                "id": "v:452",
                                                "title": "آپارتمان بیلک",
                                            },
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        parsed_interactive = self.adapter.parse_webhook_payload(interactive_payload)
        self.assertEqual(parsed_interactive[0][1].event_type, "action")
        self.assertEqual(parsed_interactive[0][1].action_id, "v:452")

        status_only_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "100200300"},
                                "statuses": [{"id": "wamid.STAT_1", "status": "delivered"}],
                            }
                        }
                    ]
                }
            ]
        }
        self.assertEqual(self.adapter.parse_webhook_payload(status_only_payload), [])

    def test_build_api_payload_switches_between_text_buttons_and_list(self):
        text_resp = CanonicalResponse(recipient_id="49176", text="سلام")
        self.assertEqual(self.adapter.build_api_payload(text_resp)["type"], "text")

        btn_resp = CanonicalResponse(
            recipient_id="49176",
            text="انتخاب کنید:",
            actions=[
                ActionItem(id="m:help", title="راهنما"),
                ActionItem(id="nav:back", title="بازگشت"),
            ],
        )
        btn_payload = self.adapter.build_api_payload(btn_resp)
        self.assertEqual(btn_payload["interactive"]["type"], "button")
        self.assertEqual(len(btn_payload["interactive"]["action"]["buttons"]), 2)

        list_resp = CanonicalResponse(
            recipient_id="49176",
            text="نتایج:",
            list_button_label="مشاهده لیست",
            actions=[
                ActionItem(id="v:1", title="ملک ۱", description="دوسلدورف", section="املاک"),
                ActionItem(id="flt:menu", title="فیلترها", section="ابزار"),
            ],
        )
        list_payload = self.adapter.build_api_payload(list_resp)
        self.assertEqual(list_payload["interactive"]["type"], "list")
        self.assertEqual(len(list_payload["interactive"]["action"]["sections"]), 2)

    def test_parse_nfm_reply_and_build_flow_payload(self):
        nfm_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "100200300"},
                                "messages": [
                                    {
                                        "from": "4917612345678",
                                        "id": "wamid.FLOW_1",
                                        "type": "interactive",
                                        "interactive": {
                                            "type": "nfm_reply",
                                            "nfm_reply": {
                                                "name": "flow",
                                                "response_json": json.dumps(
                                                    {
                                                        "flow_token": "flt:invest_apt_search",
                                                        "city": "Düsseldorf",
                                                        "max_price": "350000",
                                                        "min_rooms": "3",
                                                    }
                                                ),
                                            },
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        parsed = self.adapter.parse_webhook_payload(nfm_payload)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0][1].event_type, "flow")
        self.assertEqual(parsed[0][1].form_data["city"], "Düsseldorf")

        flow_resp = CanonicalResponse(
            recipient_id="4917612345678",
            text="فیلترهای جستجو را انتخاب کنید:",
            flow={
                "version": "3",
                "flow_id": "1234567890",
                "flow_token": "flt:invest_apt_search",
                "cta": "تنظیم فیلترها",
                "mode": "draft",
                "action": "navigate",
                "action_payload": {
                    "screen": "FILTER_SCREEN",
                    "data": {"show_city": True},
                },
            },
        )
        api_payload = self.adapter.build_api_payload(flow_resp)
        self.assertEqual(api_payload["type"], "interactive")
        self.assertEqual(api_payload["interactive"]["type"], "flow")
        params = api_payload["interactive"]["action"]["parameters"]
        self.assertEqual(params["flow_message_version"], "3")
        self.assertEqual(params["flow_id"], "1234567890")
        self.assertEqual(params["flow_token"], "flt:invest_apt_search")
        self.assertEqual(params["mode"], "draft")
        self.assertEqual(params["flow_action_payload"]["screen"], "FILTER_SCREEN")

    def test_build_template_payload(self):
        template_spec = build_template_spec(
            "booking_reminder_v1",
            language_code="fa",
            body_params=["نظافت کامل", "2027-01-04 (دوشنبه) | 12:00 - 13:00"],
        )
        resp = CanonicalResponse(
            recipient_id="4917612345678",
            template=template_spec,
        )
        payload = self.adapter.build_api_payload(resp)
        self.assertEqual(payload["type"], "template")
        self.assertEqual(payload["template"]["name"], "booking_reminder_v1")
        self.assertEqual(payload["template"]["language"], {"code": "fa"})
        self.assertEqual(len(payload["template"]["components"]), 1)
        self.assertEqual(
            payload["template"]["components"][0]["parameters"][0]["text"],
            "نظافت کامل",
        )


@override_settings(
    CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY,
    WHATSAPP_APP_SECRET="shared_app_secret",
    WHATSAPP_WEBHOOK_VERIFY_TOKEN="shared_verify_token",
)
class WhatsAppWebhookTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tenant = Tenant.objects.create(
            name="BordBord",
            slug="bordbord",
            schema_name="tenant_bordbord",
        )
        self.account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.WHATSAPP,
            external_account_id="100200300",
            display_name="BordBord WA",
        )
        self.account.set_credentials(
            {
                "access_token": "tok_test",
                "verify_token": "acct_verify_token",
            }
        )
        self.account.set_webhook_secret("acct_app_secret")
        self.account.save()

    def test_get_verification_account_and_shared(self):
        account_url = reverse(
            "channels:whatsapp_webhook_account",
            kwargs={"external_account_id": "100200300"},
        )
        ok_resp = self.client.get(
            account_url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "acct_verify_token",
                "hub.challenge": "998877",
            },
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.content.decode("utf-8"), "998877")

        bad_resp = self.client.get(
            account_url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong",
                "hub.challenge": "998877",
            },
        )
        self.assertEqual(bad_resp.status_code, 403)

        shared_url = reverse("channels:whatsapp_webhook_shared")
        shared_ok = self.client.get(
            shared_url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "shared_verify_token",
                "hub.challenge": "112233",
            },
        )
        self.assertEqual(shared_ok.status_code, 200)
        self.assertEqual(shared_ok.content.decode("utf-8"), "112233")

    def test_post_rejects_invalid_hmac(self):
        url = reverse(
            "channels:whatsapp_webhook_account",
            kwargs={"external_account_id": "100200300"},
        )
        raw_body = json.dumps(_sample_wa_text_payload()).encode("utf-8")
        resp = self.client.post(
            url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256="sha256=invalid",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(MessageQueue.objects.count(), 0)

    def test_post_enqueues_once_and_deduplicates_retries(self):
        url = reverse(
            "channels:whatsapp_webhook_account",
            kwargs={"external_account_id": "100200300"},
        )
        raw_body = json.dumps(
            _sample_wa_text_payload(message_id="wamid.DUP_CHECK_1")
        ).encode("utf-8")
        sig = _sign_body(raw_body, "acct_app_secret")

        first = self.client.post(
            url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=sig,
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["enqueued"], 1)

        second = self.client.post(
            url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=sig,
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["enqueued"], 0)
        self.assertEqual(MessageQueue.objects.count(), 1)
        self.assertEqual(ProcessedEvent.objects.count(), 1)

        queued = MessageQueue.objects.get()
        self.assertEqual(queued.direction, MessageQueue.Direction.INBOUND)
        self.assertEqual(queued.tenant_schema, "tenant_bordbord")


class _FakeAdapter(BaseChannelAdapter):
    def __init__(self, should_fail: bool = False):
        self.should_fail = should_fail
        self.sent: list[tuple[int, CanonicalResponse]] = []

    def verify_signature(self, raw_body, headers, secret) -> bool:
        return True

    def parse_webhook_payload(self, payload):
        return []

    def send_response(self, account, response: CanonicalResponse) -> dict:
        if self.should_fail:
            raise RuntimeError("Upstream API error")
        self.sent.append((account.id, response))
        return {"messages": [{"id": "wamid.OUT_1"}]}


@override_settings(CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY)
class QueueWorkerTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name="Worker Tenant",
            slug="worker-co",
            schema_name="tenant_worker_co",
        )
        create_postgres_schema(self.tenant.schema_name)

        self.account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.WHATSAPP,
            external_account_id="555666777",
        )
        self.account.set_credentials({"access_token": "tok_worker"})
        self.account.save()

    def test_end_to_end_inbound_to_outbound_pipeline(self):
        observed_schemas: list[str] = []

        def custom_handler(event, account):
            observed_schemas.append(get_current_schema())
            return CanonicalResponse(
                recipient_id=event.external_user_id,
                text=f"Reply: {event.text}",
            )

        MessageQueue.objects.create(
            direction=MessageQueue.Direction.INBOUND,
            tenant_schema=self.tenant.schema_name,
            channel_account=self.account,
            payload={
                "channel": "whatsapp",
                "external_user_id": "49176000111",
                "message_id": "wamid.W1",
                "event_type": "text",
                "text": "تست",
            },
        )

        fake_adapter = _FakeAdapter()
        in_count, out_count = run_once(
            inbound_handler=custom_handler,
            adapter_resolver=lambda _ch: fake_adapter,
        )

        self.assertEqual((in_count, out_count), (1, 1))
        self.assertEqual(observed_schemas, ["tenant_worker_co"])
        self.assertEqual(get_current_schema(), "public")
        self.assertEqual(len(fake_adapter.sent), 1)
        self.assertEqual(fake_adapter.sent[0][1].text, "Reply: تست")

        statuses = list(
            MessageQueue.objects.order_by("id").values_list("direction", "status")
        )
        self.assertEqual(
            statuses,
            [
                (MessageQueue.Direction.INBOUND, MessageQueue.Status.DONE),
                (MessageQueue.Direction.OUTBOUND, MessageQueue.Status.DONE),
            ],
        )

    def test_outbound_failure_retries_then_marks_failed(self):
        job = MessageQueue.objects.create(
            direction=MessageQueue.Direction.OUTBOUND,
            tenant_schema=self.tenant.schema_name,
            channel_account=self.account,
            max_attempts=2,
            payload={
                "recipient_id": "49176000111",
                "text": "hello",
            },
        )
        failing_adapter = _FakeAdapter(should_fail=True)

        claimed_1 = claim_next_job(MessageQueue.Direction.OUTBOUND)
        self.assertIsNotNone(claimed_1)
        process_outbound_job(claimed_1, adapter_resolver=lambda _ch: failing_adapter)

        job.refresh_from_db()
        self.assertEqual(job.status, MessageQueue.Status.PENDING)
        self.assertEqual(job.attempts, 1)
        self.assertIn("RuntimeError", job.last_error)

        job.next_run_at = timezone.now() - timedelta(seconds=1)
        job.save(update_fields=["next_run_at"])

        claimed_2 = claim_next_job(MessageQueue.Direction.OUTBOUND)
        self.assertIsNotNone(claimed_2)
        process_outbound_job(claimed_2, adapter_resolver=lambda _ch: failing_adapter)

        job.refresh_from_db()
        self.assertEqual(job.status, MessageQueue.Status.FAILED)
        self.assertEqual(job.attempts, 2)

    def test_reclaim_stale_processing_jobs(self):
        stale_job = MessageQueue.objects.create(
            direction=MessageQueue.Direction.INBOUND,
            status=MessageQueue.Status.PROCESSING,
            locked_at=timezone.now() - timedelta(minutes=10),
            tenant_schema=self.tenant.schema_name,
            channel_account=self.account,
            payload={},
        )
        reclaimed = reclaim_stale_processing_jobs(stale_after_seconds=300)
        self.assertEqual(reclaimed, 1)
        stale_job.refresh_from_db()
        self.assertEqual(stale_job.status, MessageQueue.Status.PENDING)
        self.assertIsNone(stale_job.locked_at)


@override_settings(CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY)
class ProactiveNotificationsAndRemindersTests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.tenant = self._provision_services_tenant("p2-notif")
        self.account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.WHATSAPP,
            external_account_id="777888999",
            display_name="Notif WA",
        )
        self.account.set_credentials({"access_token": "tok_notif"})
        self.account.save()

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision_services_tenant(self, slug: str):
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name="Notif Co",
            schema_name=schema_name,
            blueprint="services_de_v1",
            verbosity=0,
        )
        config = dict(tenant.config)
        config["notifications"] = {
            "booking_reminder_template": {
                "name": "booking_reminder_v1",
                "language_code": "fa",
            }
        }
        tenant.config = config
        tenant.save(update_fields=["config", "updated_at"])
        return tenant

    def test_24h_window_guard_blocks_freeform_and_allows_template(self):
        now = datetime(2027, 1, 4, 12, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(self.tenant.schema_name):
            contact = Contact.objects.create(full_name="Customer")
            recent_session = ChatSession.objects.create(
                contact=contact,
                channel=ChannelAccount.ChannelType.WHATSAPP,
                external_user_id="49176100001",
                last_inbound_at=now - timedelta(hours=2),
            )
            expired_session = ChatSession.objects.create(
                contact=contact,
                channel=ChannelAccount.ChannelType.WHATSAPP,
                external_user_id="49176100002",
                last_inbound_at=now - timedelta(hours=26),
            )

            self.assertTrue(is_within_24h_window(recent_session, now=now))
            self.assertFalse(is_within_24h_window(expired_session, now=now))

            ok_job = enqueue_proactive_message(
                account=self.account,
                session=recent_session,
                text="پیام آزاد داخل پنجره ۲۴ ساعته",
                now=now,
            )
            self.assertEqual(ok_job.direction, MessageQueue.Direction.OUTBOUND)

            with self.assertRaises(CustomerServiceWindowExpiredError):
                enqueue_proactive_message(
                    account=self.account,
                    session=expired_session,
                    text="پیام آزاد خارج از پنجره ۲۴ ساعته",
                    now=now,
                )

            tpl_job = enqueue_proactive_message(
                account=self.account,
                session=expired_session,
                template=build_template_spec(
                    "new_property_alert",
                    language_code="fa",
                    body_params=["آپارتمان ۲ خوابه بیلک"],
                ),
                now=now,
            )

        reconstructed = CanonicalResponse.from_dict(tpl_job.payload)
        wa_payload = WhatsAppAdapter().build_api_payload(reconstructed)
        self.assertEqual(wa_payload["type"], "template")
        self.assertEqual(wa_payload["template"]["name"], "new_property_alert")

    def test_send_booking_reminders_is_idempotent_and_respects_24h_window(self):
        # Monday 2027-01-04 07:00 UTC (08:00 Europe/Berlin).
        now = datetime(2027, 1, 4, 7, 0, tzinfo=dt_timezone.utc)
        upcoming_slot_1 = datetime(2027, 1, 4, 10, 0, tzinfo=dt_timezone.utc)
        upcoming_slot_2 = datetime(2027, 1, 4, 11, 0, tzinfo=dt_timezone.utc)
        cancelled_slot = datetime(2027, 1, 4, 12, 0, tzinfo=dt_timezone.utc)
        far_slot = datetime(2027, 1, 7, 10, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(self.tenant.schema_name):
            offering = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت استاندارد",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "rem_team", "duration_min": 60},
            )

            c_expired = Contact.objects.create(full_name="Expired User")
            ChatSession.objects.create(
                contact=c_expired,
                channel=ChannelAccount.ChannelType.WHATSAPP,
                external_user_id="49176200001",
                last_inbound_at=now - timedelta(hours=30),
            )
            b_expired = create_booking(
                contact=c_expired,
                offering=offering,
                start_dt=upcoming_slot_1,
                now=now,
            )

            c_recent = Contact.objects.create(full_name="Recent User")
            ChatSession.objects.create(
                contact=c_recent,
                channel=ChannelAccount.ChannelType.WHATSAPP,
                external_user_id="49176200002",
                last_inbound_at=now - timedelta(hours=1),
            )
            b_recent = create_booking(
                contact=c_recent,
                offering=offering,
                start_dt=upcoming_slot_2,
                now=now,
            )

            b_cancelled = create_booking(
                contact=c_recent,
                offering=offering,
                start_dt=cancelled_slot,
                now=now,
            )
            b_cancelled.status = Interaction.Status.CANCELLED
            b_cancelled.save(update_fields=["status", "updated_at"])

            create_booking(
                contact=c_recent,
                offering=offering,
                start_dt=far_slot,
                now=now,
            )

        first_run = dispatch_booking_reminders_for_tenant(
            self.tenant,
            lookahead_hours=24,
            now=now,
        )
        self.assertEqual(first_run, {"checked": 2, "enqueued": 2, "skipped": 0})

        queued = list(
            MessageQueue.objects.filter(
                direction=MessageQueue.Direction.OUTBOUND
            ).order_by("id")
        )
        self.assertEqual(len(queued), 2)

        payload_by_recipient = {
            job.payload["recipient_id"]: job.payload for job in queued
        }
        self.assertIsNotNone(payload_by_recipient["49176200001"]["template"])
        self.assertEqual(
            payload_by_recipient["49176200001"]["template"]["name"],
            "booking_reminder_v1",
        )
        self.assertIsNone(payload_by_recipient["49176200002"]["template"])
        self.assertIn("یادآوری نوبت", payload_by_recipient["49176200002"]["text"])

        with tenant_schema_context(self.tenant.schema_name):
            b_expired.refresh_from_db()
            b_recent.refresh_from_db()
            self.assertEqual(b_expired.payload["reminder_mode"], "template")
            self.assertEqual(b_recent.payload["reminder_mode"], "text")

        # Second execution must be idempotent and enqueue nothing.
        second_run = dispatch_booking_reminders_for_tenant(
            self.tenant,
            lookahead_hours=24,
            now=now,
        )
        self.assertEqual(second_run, {"checked": 0, "enqueued": 0, "skipped": 0})
        self.assertEqual(MessageQueue.objects.count(), 2)

        # CLI management command runs cleanly against the target schema.
        call_command("send_booking_reminders", schema=self.tenant.schema_name)

    def test_expired_window_without_template_skips_without_marking_sent(self):
        config = dict(self.tenant.config)
        config.pop("notifications", None)
        self.tenant.config = config
        self.tenant.save(update_fields=["config", "updated_at"])

        now = datetime(2027, 1, 4, 7, 0, tzinfo=dt_timezone.utc)
        slot = datetime(2027, 1, 4, 10, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(self.tenant.schema_name):
            offering = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت فوری",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "skip_team", "duration_min": 60},
            )
            contact = Contact.objects.create(full_name="No Template User")
            ChatSession.objects.create(
                contact=contact,
                channel=ChannelAccount.ChannelType.WHATSAPP,
                external_user_id="49176300001",
                last_inbound_at=now - timedelta(hours=36),
            )
            booking = create_booking(
                contact=contact,
                offering=offering,
                start_dt=slot,
                now=now,
            )

        summary = dispatch_booking_reminders_for_tenant(
            self.tenant,
            lookahead_hours=24,
            now=now,
        )
        self.assertEqual(summary, {"checked": 1, "enqueued": 0, "skipped": 1})
        self.assertEqual(MessageQueue.objects.count(), 0)

        with tenant_schema_context(self.tenant.schema_name):
            booking.refresh_from_db()
            self.assertNotIn("reminder_sent_at", booking.payload)

    def test_three_channel_24h_window_guard_and_reminders(self):
        ig_account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.INSTAGRAM,
            external_account_id="ig_notif_acct",
            display_name="Notif IG",
        )
        ig_account.set_credentials({"access_token": "tok_ig_notif"})
        ig_account.save()

        tg_account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.TELEGRAM,
            external_account_id="tg_notif_acct",
            display_name="Notif TG",
        )
        tg_account.set_credentials({"bot_token": "999:TG_NOTIF"})
        tg_account.save()

        now = datetime(2027, 1, 4, 7, 0, tzinfo=dt_timezone.utc)
        slot_1 = datetime(2027, 1, 4, 9, 0, tzinfo=dt_timezone.utc)
        slot_2 = datetime(2027, 1, 4, 10, 0, tzinfo=dt_timezone.utc)
        slot_3 = datetime(2027, 1, 4, 11, 0, tzinfo=dt_timezone.utc)

        with tenant_schema_context(self.tenant.schema_name):
            offering = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت سه‌کاناله",
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={"resource_key": "multi_ch_team", "duration_min": 60},
            )

            c_ig_expired = Contact.objects.create(full_name="IG Expired")
            s_ig_expired = ChatSession.objects.create(
                contact=c_ig_expired,
                channel=ChannelAccount.ChannelType.INSTAGRAM,
                external_user_id="ig_user_expired",
                last_inbound_at=now - timedelta(hours=30),
            )
            b_ig_expired = create_booking(
                contact=c_ig_expired,
                offering=offering,
                start_dt=slot_1,
                now=now,
            )

            # Direct proactive message on Instagram outside 24h must be rejected.
            with self.assertRaises(CustomerServiceWindowExpiredError):
                enqueue_proactive_message(
                    account=ig_account,
                    session=s_ig_expired,
                    text="پیام خارج از ۲۴ ساعت",
                    now=now,
                )

            c_ig_recent = Contact.objects.create(full_name="IG Recent")
            ChatSession.objects.create(
                contact=c_ig_recent,
                channel=ChannelAccount.ChannelType.INSTAGRAM,
                external_user_id="ig_user_recent",
                last_inbound_at=now - timedelta(hours=2),
            )
            b_ig_recent = create_booking(
                contact=c_ig_recent,
                offering=offering,
                start_dt=slot_2,
                now=now,
            )

            c_tg_old = Contact.objects.create(full_name="TG Old")
            ChatSession.objects.create(
                contact=c_tg_old,
                channel=ChannelAccount.ChannelType.TELEGRAM,
                external_user_id="tg_user_old",
                last_inbound_at=now - timedelta(hours=72),
            )
            b_tg_old = create_booking(
                contact=c_tg_old,
                offering=offering,
                start_dt=slot_3,
                now=now,
            )

        summary = dispatch_booking_reminders_for_tenant(
            self.tenant,
            lookahead_hours=24,
            now=now,
        )
        self.assertEqual(summary, {"checked": 3, "enqueued": 2, "skipped": 1})

        queued = list(
            MessageQueue.objects.filter(
                direction=MessageQueue.Direction.OUTBOUND
            ).order_by("id")
        )
        self.assertEqual(len(queued), 2)
        recipients = {job.payload["recipient_id"] for job in queued}
        self.assertEqual(recipients, {"ig_user_recent", "tg_user_old"})

        with tenant_schema_context(self.tenant.schema_name):
            b_ig_expired.refresh_from_db()
            b_ig_recent.refresh_from_db()
            b_tg_old.refresh_from_db()
            self.assertNotIn("reminder_sent_at", b_ig_expired.payload)
            self.assertEqual(b_ig_recent.payload["reminder_mode"], "text")
            self.assertEqual(b_tg_old.payload["reminder_mode"], "text")


class _RecordingTelegramHttpResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _RecordingTelegramHttpClient:
    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json})
        return _RecordingTelegramHttpResponse({"ok": True, "result": {"message_id": len(self.calls)}})


class _DummyTelegramAccount:
    id = 77
    external_account_id = "tg_bot_demo"

    def get_credentials(self) -> dict:
        return {"bot_token": "123456:ABC_TEST_TOKEN"}


class TelegramAdapterTests(SimpleTestCase):
    def setUp(self):
        self.adapter = TelegramAdapter()

    def test_verify_secret_token_header(self):
        secret = "tg_webhook_secret_123"
        self.assertTrue(
            self.adapter.verify_signature(
                b"{}",
                {"X-Telegram-Bot-Api-Secret-Token": secret},
                secret,
            )
        )
        self.assertFalse(
            self.adapter.verify_signature(
                b"{}",
                {"X-Telegram-Bot-Api-Secret-Token": "wrong"},
                secret,
            )
        )
        self.assertFalse(self.adapter.verify_signature(b"{}", {}, secret))
        self.assertFalse(
            self.adapter.verify_signature(
                b"{}",
                {"X-Telegram-Bot-Api-Secret-Token": secret},
                "",
            )
        )

    def test_parse_text_callback_query_and_ignore_service_updates(self):
        text_update = {
            "update_id": 1001,
            "message": {
                "message_id": 10,
                "date": 1735120000,
                "chat": {"id": 987654321, "type": "private"},
                "text": "سلام",
            },
        }
        parsed_text = self.adapter.parse_webhook_payload(text_update)
        self.assertEqual(len(parsed_text), 1)
        self.assertEqual(parsed_text[0][1].channel, "telegram")
        self.assertEqual(parsed_text[0][1].external_user_id, "987654321")
        self.assertEqual(parsed_text[0][1].message_id, "tg:1001")
        self.assertEqual(parsed_text[0][1].event_type, "text")
        self.assertEqual(parsed_text[0][1].text, "سلام")

        cb_update = {
            "update_id": 1002,
            "callback_query": {
                "id": "cbq_555",
                "from": {"id": 987654321},
                "message": {
                    "message_id": 11,
                    "date": 1735120010,
                    "chat": {"id": 987654321, "type": "private"},
                },
                "data": "v:452",
            },
        }
        parsed_cb = self.adapter.parse_webhook_payload(cb_update)
        self.assertEqual(len(parsed_cb), 1)
        self.assertEqual(parsed_cb[0][1].event_type, "action")
        self.assertEqual(parsed_cb[0][1].action_id, "v:452")
        self.assertEqual(self.adapter.extract_callback_query_id(cb_update), "cbq_555")

        service_update = {
            "update_id": 1003,
            "message": {
                "message_id": 12,
                "chat": {"id": 987654321, "type": "group"},
                "new_chat_members": [{"id": 111}],
            },
        }
        self.assertEqual(self.adapter.parse_webhook_payload(service_update), [])

    def test_build_send_message_payload_escapes_html_and_caps_callback_bytes(self):
        long_persian_action = "flt:val:city:" + ("آپارتمان‌شهر" * 10)
        resp = CanonicalResponse(
            recipient_id="987654321",
            text="*نتایج* <تست & نمونه>",
            actions=[
                ActionItem(
                    id="v:42",
                    title="آپارتمان بیلک",
                    description="2 خواب • 68 متر • Düsseldorf • 295,000€",
                    section="املاک پیشنهادی",
                ),
                ActionItem(
                    id=long_persian_action,
                    title="فیلتر طولانی",
                ),
            ],
        )
        payload = self.adapter.build_send_message_payload(resp)
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertIn("<b>نتایج</b> &lt;تست &amp; نمونه&gt;", payload["text"])
        self.assertIn("<b>آپارتمان بیلک</b>", payload["text"])
        self.assertIn("Düsseldorf", payload["text"])

        rows = payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0]["callback_data"], "v:42")
        self.assertLessEqual(len(rows[1][0]["callback_data"].encode("utf-8")), 64)

    def test_send_response_sends_media_before_message_and_answers_callback(self):
        recorder = _RecordingTelegramHttpClient()
        adapter = TelegramAdapter(http_client=recorder)
        resp = CanonicalResponse(
            recipient_id="987654321",
            text="*آپارتمان بیلک*",
            actions=[ActionItem(id="nav:back", title="بازگشت")],
            media=[
                {
                    "type": "image",
                    "tg_file_id": "AgACAgQ_123",
                    "url": "https://example.com/ignored.jpg",
                    "caption": "نمای سالن",
                },
                {
                    "type": "document",
                    "url": "https://example.com/expose.pdf",
                    "caption": "بروشور PDF",
                },
            ],
        )
        account = _DummyTelegramAccount()
        adapter.send_response(account, resp)
        adapter.answer_callback_query(account, "cbq_999")

        self.assertEqual(len(recorder.calls), 4)
        self.assertTrue(recorder.calls[0]["url"].endswith("/sendPhoto"))
        self.assertEqual(recorder.calls[0]["json"]["photo"], "AgACAgQ_123")
        self.assertTrue(recorder.calls[1]["url"].endswith("/sendDocument"))
        self.assertEqual(recorder.calls[1]["json"]["document"], "https://example.com/expose.pdf")
        self.assertTrue(recorder.calls[2]["url"].endswith("/sendMessage"))
        self.assertTrue(recorder.calls[3]["url"].endswith("/answerCallbackQuery"))
        self.assertEqual(recorder.calls[3]["json"]["callback_query_id"], "cbq_999")


@override_settings(CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY)
class TelegramWebhookAndE2ETests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.tenant = self._provision_tenant("p3-tg")
        self.account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.TELEGRAM,
            external_account_id="tg_bordbord_bot",
            display_name="BordBord Telegram",
        )
        self.account.set_credentials({"bot_token": "999:TG_SECRET_TOKEN"})
        self.account.set_webhook_secret("tg_hook_secret")
        self.account.save()
        self.client = Client()
        self.webhook_url = reverse(
            "channels:telegram_webhook_account",
            kwargs={"external_account_id": "tg_bordbord_bot"},
        )

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision_tenant(self, slug: str):
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name="BordBord TG",
            schema_name=schema_name,
            blueprint="real_estate_de_v1",
            verbosity=0,
        )
        config = dict(tenant.config)
        config["whatsapp_flows"] = {"catalog_filter": {"flow_id": "wa_only_flow"}}
        tenant.config = config
        tenant.save(update_fields=["config", "updated_at"])
        return tenant

    def test_webhook_auth_and_update_id_deduplication(self):
        raw_body = json.dumps(
            {
                "update_id": 5001,
                "message": {
                    "message_id": 1,
                    "chat": {"id": 445566, "type": "private"},
                    "text": "/start",
                },
            }
        ).encode("utf-8")

        bad_secret = self.client.post(
            self.webhook_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="wrong",
        )
        self.assertEqual(bad_secret.status_code, 403)

        unknown_url = reverse(
            "channels:telegram_webhook_account",
            kwargs={"external_account_id": "nonexistent_bot"},
        )
        unknown_resp = self.client.post(
            unknown_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="tg_hook_secret",
        )
        self.assertEqual(unknown_resp.status_code, 403)

        first = self.client.post(
            self.webhook_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="tg_hook_secret",
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["enqueued"], 1)

        second = self.client.post(
            self.webhook_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="tg_hook_secret",
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["enqueued"], 0)
        self.assertEqual(MessageQueue.objects.count(), 1)

    def test_end_to_end_telegram_real_estate_flow_with_step_by_step_filter_fallback(self):
        with tenant_schema_context(self.tenant.schema_name):
            Offering.objects.create(
                category_slug="re_invest_apt",
                title="آپارتمان بیلک",
                base_price=Decimal("295000.00"),
                attributes={"city": "Düsseldorf", "rooms": 2, "area_sqm": 68},
            )
            Offering.objects.create(
                category_slug="re_invest_apt",
                title="آپارتمان کلن",
                base_price=Decimal("390000.00"),
                attributes={"city": "Köln", "rooms": 3, "area_sqm": 84},
            )

        recorder = _RecordingTelegramHttpClient()
        tg_adapter = TelegramAdapter(http_client=recorder)

        def post_and_run(update_payload: dict) -> dict:
            before = len(recorder.calls)
            resp = self.client.post(
                self.webhook_url,
                data=json.dumps(update_payload).encode("utf-8"),
                content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="tg_hook_secret",
            )
            self.assertEqual(resp.status_code, 200)
            in_cnt, out_cnt = run_once(adapter_resolver=lambda _ch: tg_adapter)
            self.assertEqual((in_cnt, out_cnt), (1, 1))
            new_calls = recorder.calls[before:]
            msg_call = next(c for c in new_calls if c["url"].endswith("/sendMessage"))
            return {"msg": msg_call["json"], "calls": new_calls}

        # 1) /start -> DSGVO consent prompt.
        step1 = post_and_run(
            {
                "update_id": 6001,
                "message": {
                    "message_id": 1,
                    "chat": {"id": 778899, "type": "private"},
                    "text": "/start",
                },
            }
        )
        self.assertEqual(
            step1["msg"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"],
            "consent:accept",
        )

        # 2) Accept consent via callback_query -> root menu + answerCallbackQuery called.
        step2 = post_and_run(
            {
                "update_id": 6002,
                "callback_query": {
                    "id": "cbq_consent",
                    "from": {"id": 778899},
                    "message": {
                        "message_id": 2,
                        "chat": {"id": 778899, "type": "private"},
                    },
                    "data": "consent:accept",
                },
            }
        )
        self.assertTrue(
            any(c["url"].endswith("/answerCallbackQuery") for c in step2["calls"])
        )
        root_callbacks = [
            row[0]["callback_data"]
            for row in step2["msg"]["reply_markup"]["inline_keyboard"]
        ]
        self.assertIn("m:invest_apt", root_callbacks)

        # 3) Open search results -> inline list with descriptions in HTML body.
        step3 = post_and_run(
            {
                "update_id": 6003,
                "callback_query": {
                    "id": "cbq_search",
                    "from": {"id": 778899},
                    "message": {
                        "message_id": 3,
                        "chat": {"id": 778899, "type": "private"},
                    },
                    "data": "m:invest_apt_search",
                },
            }
        )
        self.assertIn("آپارتمان بیلک", step3["msg"]["text"])
        self.assertIn("Düsseldorf", step3["msg"]["text"])

        # 4) Open filter menu -> falls back to step-by-step buttons even though whatsapp_flows is configured.
        step4 = post_and_run(
            {
                "update_id": 6004,
                "callback_query": {
                    "id": "cbq_flt",
                    "from": {"id": 778899},
                    "message": {
                        "message_id": 4,
                        "chat": {"id": 778899, "type": "private"},
                    },
                    "data": "flt:menu",
                },
            }
        )
        flt_callbacks = [
            row[0]["callback_data"]
            for row in step4["msg"]["reply_markup"]["inline_keyboard"]
        ]
        self.assertIn("flt:set:city", flt_callbacks)
        self.assertIn("flt:set:max_price", flt_callbacks)


class _RecordingInstagramHttpResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _RecordingInstagramHttpClient:
    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return _RecordingInstagramHttpResponse(
            {"recipient_id": json["recipient"]["id"], "message_id": f"m_OUT_{len(self.calls)}"}
        )


class _DummyInstagramAccount:
    id = 88
    external_account_id = "17841400001"

    def get_credentials(self) -> dict:
        return {"access_token": "IG_PAGE_TOKEN_TEST"}


class InstagramAdapterTests(SimpleTestCase):
    def setUp(self):
        self.adapter = InstagramAdapter()

    def test_verify_signature(self):
        body = b'{"object":"instagram"}'
        secret = "ig_app_secret"
        valid_sig = _sign_body(body, secret)

        self.assertTrue(
            self.adapter.verify_signature(body, {"X-Hub-Signature-256": valid_sig}, secret)
        )
        self.assertFalse(
            self.adapter.verify_signature(body, {"X-Hub-Signature-256": "sha256=bad"}, secret)
        )
        self.assertFalse(self.adapter.verify_signature(body, {}, secret))
        self.assertFalse(
            self.adapter.verify_signature(body, {"X-Hub-Signature-256": valid_sig}, "")
        )

    def test_parse_text_quick_reply_postback_and_ignore_echo_and_delivery(self):
        payload = {
            "object": "instagram",
            "entry": [
                {
                    "id": "17841400001",
                    "messaging": [
                        {
                            "sender": {"id": "17841400001"},
                            "recipient": {"id": "ig_user_1"},
                            "timestamp": 1735120000,
                            "message": {"mid": "m_self", "text": "self msg"},
                        },
                        {
                            "sender": {"id": "ig_user_1"},
                            "recipient": {"id": "17841400001"},
                            "timestamp": 1735120001,
                            "message": {"mid": "m_echo", "text": "bot reply", "is_echo": True},
                        },
                        {
                            "sender": {"id": "ig_user_1"},
                            "recipient": {"id": "17841400001"},
                            "timestamp": 1735120002,
                            "delivery": {"mids": ["m_1"]},
                        },
                        {
                            "sender": {"id": "ig_user_1"},
                            "recipient": {"id": "17841400001"},
                            "timestamp": 1735120003,
                            "message": {"mid": "m_text_1", "text": "سلام"},
                        },
                        {
                            "sender": {"id": "ig_user_1"},
                            "recipient": {"id": "17841400001"},
                            "timestamp": 1735120004,
                            "message": {
                                "mid": "m_qr_1",
                                "text": "تنظیم فیلترها",
                                "quick_reply": {"payload": "flt:menu"},
                            },
                        },
                        {
                            "sender": {"id": "ig_user_1"},
                            "recipient": {"id": "17841400001"},
                            "timestamp": 1735120005,
                            "postback": {
                                "mid": "m_pb_1",
                                "title": "جستجوی املاک",
                                "payload": "m:invest_apt_search",
                            },
                        },
                    ],
                }
            ],
        }

        parsed = self.adapter.parse_webhook_payload(payload)
        self.assertEqual(len(parsed), 3)

        self.assertEqual(parsed[0][0], "17841400001")
        self.assertEqual(parsed[0][1].event_type, "text")
        self.assertEqual(parsed[0][1].text, "سلام")

        self.assertEqual(parsed[1][1].event_type, "action")
        self.assertEqual(parsed[1][1].action_id, "flt:menu")

        self.assertEqual(parsed[2][1].event_type, "action")
        self.assertEqual(parsed[2][1].action_id, "m:invest_apt_search")

    def test_build_message_payload_with_quick_replies_and_card_descriptions(self):
        actions = [
            ActionItem(
                id=f"v:{idx}",
                title=f"آپارتمان شماره {idx} با عنوان خیلی طولانی",
                description=f"{idx} خواب • Düsseldorf • 300,000€",
                section="املاک پیشنهادی",
            )
            for idx in range(1, 16)
        ]
        resp = CanonicalResponse(
            recipient_id="ig_user_1",
            text="*نتایج جستجو*",
            actions=actions,
        )
        payload = self.adapter.build_message_payload(resp)
        self.assertIn("نتایج جستجو", payload["message"]["text"])
        self.assertNotIn("*نتایج جستجو*", payload["message"]["text"])
        self.assertIn("Düsseldorf", payload["message"]["text"])

        quick_replies = payload["message"]["quick_replies"]
        self.assertEqual(len(quick_replies), 13)
        self.assertLessEqual(len(quick_replies[0]["title"]), 20)
        self.assertEqual(quick_replies[0]["payload"], "v:1")

    def test_send_response_sends_media_and_converts_documents_to_links(self):
        recorder = _RecordingInstagramHttpClient()
        adapter = InstagramAdapter(http_client=recorder)
        resp = CanonicalResponse(
            recipient_id="ig_user_1",
            text="*آپارتمان بیلک*",
            actions=[ActionItem(id="nav:back", title="بازگشت")],
            media=[
                {
                    "type": "image",
                    "ig_attachment_id": "att_id_123",
                    "url": "https://example.com/ignored.jpg",
                },
                {
                    "type": "video",
                    "url": "https://example.com/tour.mp4",
                },
                {
                    "type": "document",
                    "url": "https://example.com/expose.pdf",
                    "caption": "بروشور PDF",
                },
            ],
        )

        adapter.send_response(_DummyInstagramAccount(), resp)
        self.assertEqual(len(recorder.calls), 3)

        self.assertEqual(
            recorder.calls[0]["json"]["message"]["attachment"],
            {"type": "image", "payload": {"attachment_id": "att_id_123"}},
        )
        self.assertEqual(
            recorder.calls[1]["json"]["message"]["attachment"],
            {
                "type": "video",
                "payload": {"url": "https://example.com/tour.mp4", "is_reusable": True},
            },
        )
        self.assertIn("https://example.com/expose.pdf", recorder.calls[2]["json"]["message"]["text"])
        self.assertEqual(
            recorder.calls[2]["json"]["message"]["quick_replies"][0]["payload"],
            "nav:back",
        )


@override_settings(
    CHANNEL_ENCRYPTION_KEY=TEST_FERNET_KEY,
    INSTAGRAM_APP_SECRET="shared_ig_secret",
    INSTAGRAM_WEBHOOK_VERIFY_TOKEN="shared_ig_verify",
)
class InstagramWebhookAndE2ETests(TransactionTestCase):
    def setUp(self):
        self._schemas_to_drop: list[str] = []
        self.tenant = self._provision_hybrid_tenant("p3-ig")
        self.account = ChannelAccount(
            tenant=self.tenant,
            channel=ChannelAccount.ChannelType.INSTAGRAM,
            external_account_id="17841400999",
            display_name="BordBord IG",
        )
        self.account.set_credentials(
            {
                "access_token": "IG_TOKEN_LIVE",
                "verify_token": "ig_acct_verify",
            }
        )
        self.account.set_webhook_secret("ig_acct_secret")
        self.account.save()
        self.client = Client()
        self.account_url = reverse(
            "channels:instagram_webhook_account",
            kwargs={"external_account_id": "17841400999"},
        )
        self.shared_url = reverse("channels:instagram_webhook_shared")

    def tearDown(self):
        with connection.cursor() as cursor:
            for schema_name in self._schemas_to_drop:
                quoted = connection.ops.quote_name(schema_name)
                cursor.execute(f"DROP SCHEMA IF EXISTS {quoted} CASCADE")
        super().tearDown()

    def _provision_hybrid_tenant(self, slug: str):
        schema_name = f"tenant_{slug.replace('-', '_')}"
        self._schemas_to_drop.append(schema_name)
        tenant, _ = provision_tenant(
            slug=slug,
            name="BordBord IG",
            schema_name=schema_name,
            blueprint="real_estate_de_v1",
            verbosity=0,
        )
        apply_blueprint(tenant, "services_de_v1")
        tenant.refresh_from_db()
        config = dict(tenant.config)
        config["whatsapp_flows"] = {"catalog_filter": {"flow_id": "wa_only_flow"}}
        tenant.config = config
        tenant.save(update_fields=["config", "updated_at"])
        return tenant

    def test_get_verification_account_and_shared(self):
        acct_ok = self.client.get(
            self.account_url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "ig_acct_verify",
                "hub.challenge": "556677",
            },
        )
        self.assertEqual(acct_ok.status_code, 200)
        self.assertEqual(acct_ok.content.decode("utf-8"), "556677")

        acct_bad = self.client.get(
            self.account_url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong",
                "hub.challenge": "556677",
            },
        )
        self.assertEqual(acct_bad.status_code, 403)

        shared_ok = self.client.get(
            self.shared_url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "shared_ig_verify",
                "hub.challenge": "889900",
            },
        )
        self.assertEqual(shared_ok.status_code, 200)
        self.assertEqual(shared_ok.content.decode("utf-8"), "889900")

    def test_post_hmac_echo_ignore_and_deduplication(self):
        payload = {
            "object": "instagram",
            "entry": [
                {
                    "id": "17841400999",
                    "messaging": [
                        {
                            "sender": {"id": "ig_user_77"},
                            "recipient": {"id": "17841400999"},
                            "timestamp": 1735120010,
                            "message": {"mid": "m_echo_skip", "text": "echo", "is_echo": True},
                        },
                        {
                            "sender": {"id": "ig_user_77"},
                            "recipient": {"id": "17841400999"},
                            "timestamp": 1735120011,
                            "message": {"mid": "m_real_1", "text": "سلام"},
                        },
                    ],
                }
            ],
        }
        raw_body = json.dumps(payload).encode("utf-8")

        bad_sig = self.client.post(
            self.account_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256="sha256=invalid",
        )
        self.assertEqual(bad_sig.status_code, 403)

        valid_sig = _sign_body(raw_body, "ig_acct_secret")
        first = self.client.post(
            self.account_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=valid_sig,
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["enqueued"], 1)

        second = self.client.post(
            self.account_url,
            data=raw_body,
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256=valid_sig,
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["enqueued"], 0)
        self.assertEqual(MessageQueue.objects.count(), 1)
        self.assertEqual(ProcessedEvent.objects.count(), 1)

    def test_end_to_end_instagram_real_estate_and_services_flow(self):
        with tenant_schema_context(self.tenant.schema_name):
            Offering.objects.create(
                category_slug="re_invest_apt",
                title="آپارتمان بیلک",
                base_price=Decimal("295000.00"),
                attributes={"city": "Düsseldorf", "rooms": 2, "area_sqm": 68},
            )
            Offering.objects.create(
                category_slug="re_invest_apt",
                title="آپارتمان کلن",
                base_price=Decimal("390000.00"),
                attributes={"city": "Köln", "rooms": 3, "area_sqm": 84},
            )
            svc = Offering.objects.create(
                category_slug="svc_cleaning",
                title="نظافت کامل آپارتمان",
                base_price=Decimal("85.00"),
                pricing_model=Offering.PricingModel.HOURLY,
                fulfillment_mode=Offering.FulfillmentMode.BOOKING,
                attributes={
                    "city": "Düsseldorf",
                    "duration_min": 60,
                    "resource_key": "ig_clean_team",
                    "booking": {
                        "working_weekdays": [0, 1, 2, 3, 4, 5, 6],
                        "workday_start": "08:00",
                        "workday_end": "20:00",
                        "days_ahead": 7,
                        "min_lead_minutes": 15,
                    },
                },
            )
            svc_id = svc.id

        recorder = _RecordingInstagramHttpClient()
        ig_adapter = InstagramAdapter(http_client=recorder)

        def post_and_run(messaging_item: dict) -> dict:
            before = len(recorder.calls)
            raw_body = json.dumps(
                {
                    "object": "instagram",
                    "entry": [
                        {
                            "id": "17841400999",
                            "messaging": [messaging_item],
                        }
                    ],
                }
            ).encode("utf-8")
            sig = _sign_body(raw_body, "shared_ig_secret")
            resp = self.client.post(
                self.shared_url,
                data=raw_body,
                content_type="application/json",
                HTTP_X_HUB_SIGNATURE_256=sig,
            )
            self.assertEqual(resp.status_code, 200)
            in_cnt, out_cnt = run_once(adapter_resolver=lambda _ch: ig_adapter)
            self.assertEqual((in_cnt, out_cnt), (1, 1))
            return recorder.calls[before:][-1]["json"]

        # 1) Initial text -> DSGVO consent quick reply.
        step1 = post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121001,
                "message": {"mid": "m_e2e_1", "text": "سلام"},
            }
        )
        self.assertEqual(
            [qr["payload"] for qr in step1["message"]["quick_replies"]],
            ["consent:accept"],
        )

        # 2) Accept consent via quick_reply -> root menu with both real estate and services.
        step2 = post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121002,
                "message": {
                    "mid": "m_e2e_2",
                    "text": "شروع و پذیرش قوانین",
                    "quick_reply": {"payload": "consent:accept"},
                },
            }
        )
        root_payloads = [qr["payload"] for qr in step2["message"]["quick_replies"]]
        self.assertIn("m:invest_apt", root_payloads)
        self.assertIn("m:services_root", root_payloads)

        # 3) Open real estate search via postback -> single message with card summaries + quick replies.
        step3 = post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121003,
                "postback": {
                    "mid": "m_e2e_3",
                    "title": "جستجوی املاک",
                    "payload": "m:invest_apt_search",
                },
            }
        )
        self.assertIn("آپارتمان بیلک", step3["message"]["text"])
        self.assertIn("Düsseldorf", step3["message"]["text"])
        self.assertIn(
            "flt:menu",
            [qr["payload"] for qr in step3["message"]["quick_replies"]],
        )

        # 4) Open filter menu -> falls back to step-by-step quick replies on Instagram.
        step4 = post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121004,
                "message": {
                    "mid": "m_e2e_4",
                    "text": "تنظیم فیلترها",
                    "quick_reply": {"payload": "flt:menu"},
                },
            }
        )
        flt_payloads = [qr["payload"] for qr in step4["message"]["quick_replies"]]
        self.assertIn("flt:set:city", flt_payloads)
        self.assertIn("flt:set:max_price", flt_payloads)

        # 5) Switch to services branch and trigger booking day picker.
        post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121005,
                "message": {
                    "mid": "m_e2e_5",
                    "text": "خدمات",
                    "quick_reply": {"payload": "m:services_cleaning"},
                },
            }
        )
        step6 = post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121006,
                "message": {
                    "mid": "m_e2e_6",
                    "text": "نظافت",
                    "quick_reply": {"payload": f"v:{svc_id}"},
                },
            }
        )
        self.assertIn(
            f"cta:book:{svc_id}",
            [qr["payload"] for qr in step6["message"]["quick_replies"]],
        )

        step7 = post_and_run(
            {
                "sender": {"id": "ig_cust_1"},
                "recipient": {"id": "17841400999"},
                "timestamp": 1735121007,
                "message": {
                    "mid": "m_e2e_7",
                    "text": "رزرو نوبت",
                    "quick_reply": {"payload": f"cta:book:{svc_id}"},
                },
            }
        )
        day_payloads = [qr["payload"] for qr in step7["message"]["quick_replies"]]
        self.assertTrue(any(p.startswith(f"bk:day:{svc_id}:") for p in day_payloads))
