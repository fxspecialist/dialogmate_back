# File: dialogmate_back/asgi.py
import os
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dialogmate_back.settings")

application = get_asgi_application()
