# File: dialogmate_back/tenant_urls.py
from django.http import HttpRequest, JsonResponse
from django.urls import include, path
from django.views.decorators.http import require_GET

from tenancy.admin_site import tenant_admin_site


@require_GET
def tenant_health(request: HttpRequest) -> JsonResponse:
    tenant = getattr(request, "tenant", None)
    return JsonResponse(
        {
            "status": "ok",
            "tenant": tenant.slug if tenant is not None else None,
        }
    )


urlpatterns = [
    path("admin/", tenant_admin_site.urls),
    path("api/v1/manage/", include("dialogmate_back.manage_api_urls")),
    path("health/", tenant_health, name="tenant_health"),
]
