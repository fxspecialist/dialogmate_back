# File: channels/tests.py
from datetime import datetime, timedelta, timezone as dt_timezone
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
