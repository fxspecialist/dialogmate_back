# File: channels/urls.py
from django.urls import path

from channels.views import instagram_webhook, telegram_webhook, whatsapp_webhook

app_name = "channels"

urlpatterns = [
    path("whatsapp/", whatsapp_webhook, name="whatsapp_webhook_shared"),
    path(
        "whatsapp/<str:external_account_id>/",
        whatsapp_webhook,
        name="whatsapp_webhook_account",
    ),
    path(
        "telegram/<str:external_account_id>/",
        telegram_webhook,
        name="telegram_webhook_account",
    ),
    path("instagram/", instagram_webhook, name="instagram_webhook_shared"),
    path(
        "instagram/<str:external_account_id>/",
        instagram_webhook,
        name="instagram_webhook_account",
    ),
]
