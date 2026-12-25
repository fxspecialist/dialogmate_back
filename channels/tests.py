# File: channels/tests.py
from datetime import timedelta
import hashlib
import hmac
import json

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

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
from tenancy.schema import get_current_schema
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
