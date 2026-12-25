# File: tenancy/api_auth.py
from collections.abc import Callable
from functools import wraps
import json
import re
from typing import Any

from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from tenancy.models import Tenant, TenantMembership

ALL_TENANT_ROLES: tuple[str, ...] = (
    TenantMembership.Role.OWNER,
    TenantMembership.Role.MANAGER,
    TenantMembership.Role.AGENT,
)

ADMIN_TENANT_ROLES: tuple[str, ...] = (
    TenantMembership.Role.OWNER,
    TenantMembership.Role.MANAGER,
)

ALLOWED_SETTINGS_FIELDS = frozenset(
    {"privacy_policy_url", "lead_handoff_minutes", "lexicon"}
)
LEXICON_KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")
MAX_HANDOFF_MINUTES = 10080
PRIVACY_URL_VALIDATOR = URLValidator(schemes=["http", "https"])


def parse_json_body(request: HttpRequest) -> tuple[dict[str, Any] | None, JsonResponse | None]:
    if not request.body:
        return {}, None
    try:
        parsed = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, JsonResponse({"detail": "Invalid JSON body."}, status=400)

    if not isinstance(parsed, dict):
        return None, JsonResponse({"detail": "JSON body must be an object."}, status=400)
    return parsed, None


def parse_pagination(
    request: HttpRequest,
    *,
    default_limit: int = 20,
    max_limit: int = 100,
) -> tuple[int, int]:
    try:
        limit = int(request.GET.get("limit", default_limit))
    except (TypeError, ValueError):
        limit = default_limit
    limit = max(1, min(max_limit, limit))

    try:
        offset = int(request.GET.get("offset", 0))
    except (TypeError, ValueError):
        offset = 0
    offset = max(0, offset)

    return limit, offset


def get_user_tenant_role(user, tenant: Tenant | None) -> str | None:
    if (
        not user
        or not user.is_authenticated
        or not user.is_active
        or tenant is None
        or not tenant.is_active
    ):
        return None
    if user.is_superuser:
        return "superuser"

    membership = (
        TenantMembership.objects.filter(
            tenant=tenant,
            user=user,
            is_active=True,
            tenant__is_active=True,
        )
        .only("role")
        .first()
    )
    return membership.role if membership is not None else None


def require_tenant_api(
    *,
    read_roles: tuple[str, ...] = ALL_TENANT_ROLES,
    write_roles: tuple[str, ...] = ADMIN_TENANT_ROLES,
) -> Callable:
    def decorator(view_func: Callable) -> Callable:
        @wraps(view_func)
        def wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            tenant = getattr(request, "tenant", None)
            if tenant is None or not tenant.is_active:
                return JsonResponse({"detail": "Tenant not found."}, status=404)

            user = getattr(request, "user", None)
            if not user or not user.is_authenticated or not user.is_active:
                return JsonResponse({"detail": "Authentication required."}, status=401)

            required_roles = (
                read_roles if request.method in ("GET", "HEAD", "OPTIONS") else write_roles
            )
            if not TenantMembership.user_has_access(user, tenant, roles=required_roles):
                return JsonResponse({"detail": "Permission denied."}, status=403)

            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


def _serialize_auth_user(user, role: str) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.get_username(),
        "email": getattr(user, "email", ""),
        "is_superuser": bool(user.is_superuser),
        "role": role,
    }


def _serialize_tenant_settings(tenant: Tenant) -> dict[str, Any]:
    config = dict(tenant.config or {})
    lexicon = config.get("lexicon")
    return {
        "tenant": {
            "slug": tenant.slug,
            "name": tenant.name,
            "is_active": tenant.is_active,
        },
        "capabilities": list(config.get("capabilities") or []),
        "applied_blueprints": list(config.get("applied_blueprints") or []),
        "settings": {
            "privacy_policy_url": str(config.get("privacy_policy_url") or ""),
            "lead_handoff_minutes": int(config.get("lead_handoff_minutes") or 0),
            "lexicon": dict(lexicon) if isinstance(lexicon, dict) else {},
        },
    }


@ensure_csrf_cookie
@require_GET
def auth_me_view(request: HttpRequest) -> JsonResponse:
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_active:
        return JsonResponse({"detail": "Tenant not found."}, status=404)

    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not user.is_active:
        return JsonResponse(
            {
                "authenticated": False,
                "tenant": {"slug": tenant.slug, "name": tenant.name},
                "user": None,
            },
            status=200,
        )

    role = get_user_tenant_role(user, tenant)
    if role is None:
        return JsonResponse(
            {"authenticated": False, "detail": "Permission denied."},
            status=403,
        )

    config = dict(tenant.config or {})
    return JsonResponse(
        {
            "authenticated": True,
            "tenant": {
                "slug": tenant.slug,
                "name": tenant.name,
                "capabilities": list(config.get("capabilities") or []),
            },
            "user": _serialize_auth_user(user, role),
        },
        status=200,
    )


@require_POST
def auth_login_view(request: HttpRequest) -> JsonResponse:
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_active:
        return JsonResponse({"detail": "Tenant not found."}, status=404)

    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    if not username or not password:
        return JsonResponse(
            {"detail": "Username and password are required."},
            status=400,
        )

    user = authenticate(request, username=username, password=password)
    if user is None or not TenantMembership.user_has_access(user, tenant):
        return JsonResponse(
            {"detail": "Invalid credentials or access denied."},
            status=401,
        )

    login(request, user)
    role = get_user_tenant_role(user, tenant) or "member"
    config = dict(tenant.config or {})
    return JsonResponse(
        {
            "authenticated": True,
            "tenant": {
                "slug": tenant.slug,
                "name": tenant.name,
                "capabilities": list(config.get("capabilities") or []),
            },
            "user": _serialize_auth_user(user, role),
        },
        status=200,
    )


@require_POST
def auth_logout_view(request: HttpRequest) -> JsonResponse:
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_active:
        return JsonResponse({"detail": "Tenant not found."}, status=404)

    logout(request)
    return JsonResponse({"authenticated": False}, status=200)


@require_http_methods(["GET", "PATCH"])
@require_tenant_api(read_roles=ALL_TENANT_ROLES, write_roles=ADMIN_TENANT_ROLES)
def tenant_settings_view(request: HttpRequest) -> JsonResponse:
    tenant: Tenant = request.tenant

    if request.method == "GET":
        return JsonResponse(_serialize_tenant_settings(tenant), status=200)

    data, error_resp = parse_json_body(request)
    if error_resp is not None or data is None:
        return error_resp

    disallowed = sorted(set(data.keys()) - ALLOWED_SETTINGS_FIELDS)
    if disallowed:
        return JsonResponse(
            {
                "detail": "Unsupported or protected settings fields.",
                "fields": disallowed,
            },
            status=400,
        )

    locked_tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
    config = dict(locked_tenant.config or {})

    if "privacy_policy_url" in data:
        raw_url = data["privacy_policy_url"]
        if raw_url is None:
            raw_url = ""
        if not isinstance(raw_url, str) or len(raw_url.strip()) > 500:
            return JsonResponse(
                {"detail": "privacy_policy_url must be a valid URL string."},
                status=400,
            )
        cleaned_url = raw_url.strip()
        if cleaned_url:
            try:
                PRIVACY_URL_VALIDATOR(cleaned_url)
            except ValidationError:
                return JsonResponse(
                    {"detail": "privacy_policy_url must be a valid http/https URL."},
                    status=400,
                )
        config["privacy_policy_url"] = cleaned_url

    if "lead_handoff_minutes" in data:
        raw_minutes = data["lead_handoff_minutes"]
        if (
            isinstance(raw_minutes, bool)
            or not isinstance(raw_minutes, int)
            or raw_minutes < 0
            or raw_minutes > MAX_HANDOFF_MINUTES
        ):
            return JsonResponse(
                {
                    "detail": f"lead_handoff_minutes must be an integer between 0 and {MAX_HANDOFF_MINUTES}."
                },
                status=400,
            )
        config["lead_handoff_minutes"] = raw_minutes

    if "lexicon" in data:
        raw_lexicon = data["lexicon"]
        if not isinstance(raw_lexicon, dict):
            return JsonResponse(
                {"detail": "lexicon must be a JSON object of string key-value pairs."},
                status=400,
            )
        updated_lexicon = dict(config.get("lexicon") or {})
        for key, value in raw_lexicon.items():
            if not isinstance(key, str) or not LEXICON_KEY_RE.fullmatch(key):
                return JsonResponse(
                    {"detail": f"Invalid lexicon key: {key!r}."},
                    status=400,
                )
            if value is None or (isinstance(value, str) and not value.strip()):
                updated_lexicon.pop(key, None)
                continue
            if not isinstance(value, str) or len(value) > 500:
                return JsonResponse(
                    {"detail": f"Invalid lexicon value for key '{key}'."},
                    status=400,
                )
            updated_lexicon[key] = value.strip()
        config["lexicon"] = updated_lexicon

    locked_tenant.config = config
    locked_tenant.save(update_fields=["config", "updated_at"])
    request.tenant = locked_tenant

    return JsonResponse(_serialize_tenant_settings(locked_tenant), status=200)
