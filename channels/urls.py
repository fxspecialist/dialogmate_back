# File: channels/urls.py
from django.urls import path

from channels.views import whatsapp_webhook

app_name = "channels"

urlpatterns = [
    path("whatsapp/", whatsapp_webhook, name="whatsapp_webhook_shared"),
    path(
        "whatsapp/<str:external_account_id>/",
        whatsapp_webhook,
        name="whatsapp_webhook_account",
    ),
]
