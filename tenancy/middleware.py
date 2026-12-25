# File: tenancy/middleware.py
import re

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound

from tenancy.models import Tenant
from tenancy.schema import tenant_schema_context

TENANT_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


def extract_tenant_subdomain(
    host: str,
    base_domains: list[str] | tuple[str, ...],
    reserved_subdomains: set[str] | frozenset[str],
) -> tuple[str | None, bool]:
    normalized_host = (host or "").split(":", 1)[0].strip().lower().rstrip(".")
    if not normalized_host:
        return None, False

    sorted_domains = sorted(
        (d.strip().lower().lstrip(".").rstrip(".") for d in base_domains if d.strip()),
        key=len,
        reverse=True,
    )

    for base_domain in sorted_domains:
        if normalized_host == base_domain:
            return None, False

        suffix = f".{base_domain}"
        if normalized_host.endswith(suffix):
            subdomain = normalized_host[: -len(suffix)]
            if "." in subdomain:
                return None, True
            if subdomain in reserved_subdomains:
                return None, False
            if not TENANT_SLUG_RE.fullmatch(subdomain):
                return None, True
            return subdomain, False

    return None, False


class TenantSubdomainMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        base_domains = getattr(settings, "TENANT_BASE_DOMAINS", ["localhost"])
        reserved = getattr(
            settings,
            "TENANT_RESERVED_SUBDOMAINS",
            {"www", "api", "admin", "platform"},
        )

        tenant_slug, is_invalid = extract_tenant_subdomain(
            request.get_host(),
            base_domains,
            reserved,
        )
        if is_invalid:
            request.tenant = None
            return HttpResponseNotFound("Tenant not found.")

        if tenant_slug is None:
            request.tenant = None
            return self.get_response(request)

        tenant = Tenant.objects.filter(slug=tenant_slug, is_active=True).first()
        if tenant is None:
            request.tenant = None
            return HttpResponseNotFound("Tenant not found.")

        request.tenant = tenant
        request.urlconf = getattr(
            settings,
            "TENANT_ROOT_URLCONF",
            "dialogmate_back.tenant_urls",
        )

        with tenant_schema_context(tenant.schema_name):
            return self.get_response(request)
