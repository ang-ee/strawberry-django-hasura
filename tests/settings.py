"""Django settings for the test suite *and* the mypy ``django-stubs`` plugin.

The settings live in a real module (not only inlined in ``conftest.py``) so
``mypy_django_plugin`` can read them statically to resolve ORM/model field
types. The harness still configures Django programmatically — ``conftest``'s
``pytest_configure`` calls ``settings.configure()`` from these same constants,
so there is one source of truth and no ``DJANGO_SETTINGS_MODULE`` env var is
required to run the suite.
"""

from __future__ import annotations

import os

DEBUG = True

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    },
}

if os.environ.get("SDH_TEST_POSTGRES") == "1":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("PGDATABASE", "sdh_tests"),
            "USER": os.environ.get("PGUSER", "postgres"),
            "PASSWORD": os.environ.get("PGPASSWORD", "postgres"),
            "HOST": os.environ.get("PGHOST", "127.0.0.1"),
            "PORT": os.environ.get("PGPORT", "5432"),
        }
    }

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "tests.apps.TestsConfig",
]
# The test models have no migrations, and Django creates such tables first. The
# tables they link to are created with them.
MIGRATION_MODULES = {"auth": None, "contenttypes": None}

USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
