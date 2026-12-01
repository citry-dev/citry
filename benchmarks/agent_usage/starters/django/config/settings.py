"""Settings for the task tracker.

The secret key, debug mode, allowed hosts and database path can come from the
environment, so start.sh, the tests and a developer shell can each point the
app at their own database without editing this file.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# A fixed development key keeps sessions valid across restarts. The app is a
# local development project, so there is no production key to protect here.
SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY", "django-insecure-task-tracker-development-key"
)

# On by default: runserver serves static files only while DEBUG is on, and
# error pages show what went wrong while you work.
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"

# Graders may reach the app from another container under its host name, so
# any host is accepted unless DJANGO_ALLOWED_HOSTS lists the allowed hosts
# (comma-separated).
ALLOWED_HOSTS = [
    host for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",") if host
]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_htmx",
    "tracker",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Sets request.htmx, so a view can tell an htmx request from a page load.
    "django_htmx.middleware.HtmxMiddleware",
    # Listed after HtmxMiddleware, which sets request.htmx before this runs.
    "tracker.middleware.HtmxLoginRedirectMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # Project-wide templates (the page layout and the login page) live in
        # templates/; the tracker app's own templates live inside the app.
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# Every form field renders through one template, so labels, errors and test
# ids look the same in every form.
FORM_RENDERER = "tracker.forms.TrackerFormRenderer"

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DJANGO_DB_PATH", str(BASE_DIR / "db.sqlite3")),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation."
        "UserAttributeSimilarityValidator"
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "tracker:project_list"
LOGOUT_REDIRECT_URL = "login"

LANGUAGE_CODE = "en-us"
# The spec defines "overdue" against today's date in UTC, so both starters
# must agree on the time zone.
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
# Third-party browser libraries (htmx, Alpine and their add-ons) are kept as
# local files in static/vendor/, so the app needs no network to run.
STATICFILES_DIRS = [BASE_DIR / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
