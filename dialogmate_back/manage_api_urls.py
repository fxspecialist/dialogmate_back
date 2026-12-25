# File: dialogmate_back/manage_api_urls.py
from django.urls import path

from bot_engine.api import contact_handoff_view, contacts_collection_view
from catalog.api import (
    interaction_detail_view,
    interactions_collection_view,
    menu_node_detail_view,
    menu_nodes_collection_view,
    offering_detail_view,
    offerings_collection_view,
)
from tenancy.api_auth import (
    auth_login_view,
    auth_logout_view,
    auth_me_view,
    tenant_settings_view,
)

app_name = "manage_api"

urlpatterns = [
    path("auth/me/", auth_me_view, name="auth_me"),
    path("auth/login/", auth_login_view, name="auth_login"),
    path("auth/logout/", auth_logout_view, name="auth_logout"),
    path("offerings/", offerings_collection_view, name="offerings_collection"),
    path("offerings/<int:offering_id>/", offering_detail_view, name="offering_detail"),
    path("menu-nodes/", menu_nodes_collection_view, name="menu_nodes_collection"),
    path("menu-nodes/<int:node_id>/", menu_node_detail_view, name="menu_node_detail"),
    path("interactions/", interactions_collection_view, name="interactions_collection"),
    path(
        "interactions/<int:interaction_id>/",
        interaction_detail_view,
        name="interaction_detail",
    ),
    path("contacts/", contacts_collection_view, name="contacts_collection"),
    path(
        "contacts/<int:contact_id>/handoff/",
        contact_handoff_view,
        name="contact_handoff",
    ),
    path("settings/", tenant_settings_view, name="tenant_settings"),
]
