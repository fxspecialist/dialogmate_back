# dialogmate_back
git clone https://github.com/fxspecialist/dialogmate_back
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
pip install django psycopg2-binary python-dotenv
pip install -r requirements.txt

Copy-Item .env.example .env
Set Database Password & Set SECRET_KEY=django-insecure-... by:
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

python manage.py makemigrations tenancy
python manage.py migrate
python manage.py test tenancy

python manage.py provision_tenant --slug demo --name "Demo Company"

python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
Put result in CHANNEL_ENCRYPTION_KEY in .env

python manage.py makemigrations channels
python manage.py migrate
python manage.py test tenancy channels

# ترمینال ۱: اجرای سرور جنگو
python manage.py runserver

# ترمینال ۲: ارسال یک پیام شبیه‌سازی‌شده واتسپ با امضای معتبر
@'
from tenancy.services import provision_tenant
from channels.models import ChannelAccount

tenant, _ = provision_tenant(slug="demo", name="Demo Real Estate")
tenant.is_active = True
tenant.save(update_fields=["is_active"])

account, _ = ChannelAccount.objects.get_or_create(
    channel=ChannelAccount.ChannelType.WHATSAPP,
    external_account_id="100200300",
    defaults={"tenant": tenant, "display_name": "Demo WA", "is_active": True},
)
account.tenant = tenant
account.is_active = True
account.set_credentials({"access_token": "dev_access_token", "verify_token": "dev_verify"})
account.set_webhook_secret("dev_secret")
account.save()
print("Ready:", account.id, account.external_account_id, account.tenant.schema_name)
'@ | python manage.py shell



$secret = "dev_secret"
$body = '{"object":"whatsapp_business_account","entry":[{"id":"1","changes":[{"field":"messages","value":{"metadata":{"phone_number_id":"100200300"},"messages":[{"from":"4917612345678","id":"wamid.LOCAL_1","timestamp":"1735120000","type":"text","text":{"body":"سلام تست"}}]}}]}]}'
$hmac = New-Object System.Security.Cryptography.HMACSHA256
$hmac.Key = [Text.Encoding]::UTF8.GetBytes($secret)
$hash = ($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body)) | ForEach-Object { $_.ToString("x2") }) -join ""
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/webhooks/whatsapp/100200300/" `
  -Headers @{ "X-Hub-Signature-256" = "sha256=$hash" } `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($body))

# اجرای یک چرخه ورکر روی پیام دریافت‌شده
python manage.py run_queue_worker --direction in --once

python manage.py makemigrations bot_engine catalog
python manage.py migrate_tenants
python manage.py apply_blueprint --schema tenant_demo --blueprint real_estate_de_v1
python manage.py apply_blueprint --schema tenant_demo --blueprint real_estate_de_v1

python manage.py test tenancy channels catalog

python manage.py check
python manage.py test tenancy channels catalog

python manage.py test tenancy channels catalog bot_engine

بارگذاری آگهی‌های نمونه در اسکیمای tenant_demo برای تست عملی و بررسی لیست‌ها
python manage.py seed_demo_offerings --schema tenant_demo

تست دستی شبیه‌سازی مکالمه واقعی در صف
python manage.py run_queue_worker --direction in --once

python manage.py makemigrations catalog
python manage.py migrate_tenants

python manage.py apply_blueprint --schema tenant_demo --blueprint services_de_v1

python manage.py test tenancy channels catalog bot_engine

python manage.py send_booking_reminders --schema tenant_demo --lookahead-hours 24

python manage.py makemigrations tenancy
python manage.py migrate

python manage.py tenant_command createsuperuser --schema=dmo

در پنل مرکزی http://localhost:8000/admin/ با حساب superuser وارد شوید و برای tenant_demo یک رکورد TenantMembership به کاربر دلخواه اختصاص دهید.
سپس با مرورگر به [http://demo.localhost:8000/admin/](http://demo.localhost:8000/admin/) بروید و پنل اختصاصی شرکت را بررسی کنید.



cd frontend
npm install
npm run check
npm run build

npm run dev

اعتبارسنجی فایل Compose و بالا آوردن سرویس‌ها:
docker version
docker compose config -q
docker compose up --build -d
docker compose ps

ایجاد کاربر superuser و ساخت/پرکردن داده‌های نمونه برای شرکت demo داخل دیتابیس Docker:
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py provision_tenant --slug demo --name "Demo Company" --blueprint real_estate_de_v1
docker compose exec web python manage.py seed_demo_offerings --slug demo

تست در مرورگر:
پنل مرکزی پلتفرم: http://localhost/admin/ (از اینجا می‌توانید یک TenantMembership برای demo ثبت کنید)
سلامت ساب‌دامین شرکت: [http://demo.localhost/health/](http://demo.localhost/health/)
داشبورد مدیریتی Svelte 5 (سرو شده از Nginx): [http://demo.localhost/](http://demo.localhost/)
بررسی لاگ Worker و Scheduler:
docker compose logs -f worker scheduler

نظیمات لازم هنگام انتقال به سرور Production (پشت Cloudflare)
هنگام استقرار روی سرور Linux، فقط این مقادیر را در .env سرور تغییر دهید و سپس docker compose up --build -d را اجرا کنید:
DEBUG=False
ALLOWED_HOSTS=yourdomain.de,.yourdomain.de
TENANT_BASE_DOMAINS=yourdomain.de
APP_DOMAIN=yourdomain.de
USE_HTTPS=True
CSRF_TRUSTED_ORIGINS=https://yourdomain.de,https://*.yourdomain.de

پس از هر آپدیت کد که مایگریشن جدید برای اپ‌های Tenant دارد:
docker compose exec web python manage.py migrate_tenants

