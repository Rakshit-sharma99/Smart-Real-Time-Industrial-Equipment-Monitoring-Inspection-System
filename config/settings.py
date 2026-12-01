"""
Central Django configuration for RestaurantSpy.

Environment-specific secrets, hostnames, database URLs, and integration
tokens are loaded from `.env` in the project root (see `.env.example`).
"""
import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

_TRUTHY_ENV_VALUES = {"1", "true", "yes", "on"}
_DEV_FALLBACK_SECRET = "dev-only-insecure-key-never-use-in-production"


# --- Environment Parsing Helpers -------------------------------------------


def env_bool(name, default=False):
    """Parse a boolean environment variable, falling back to `default`."""
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in _TRUTHY_ENV_VALUES


def env_list(name, default=""):
    """Split a comma-separated environment variable into trimmed items."""
    raw = os.getenv(name) or default
    return [entry.strip() for entry in raw.split(",") if entry.strip()]


def env_int(name, default):
    """Parse an integer environment variable, or return `default` if unset."""
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _resolve_secret_key(debug_enabled):
    """Return SECRET_KEY from env, permitting a dev fallback only when DEBUG=True."""
    configured_key = os.getenv("SECRET_KEY", "").strip()
    if configured_key:
        return configured_key
    if debug_enabled:
        return _DEV_FALLBACK_SECRET
    raise ImproperlyConfigured(
        "SECRET_KEY is not set. Add it to .env (it is required when DEBUG=False)."
    )


def _build_databases(project_root):
    """Build database settings, preferring DATABASE_URL over local SQLite."""
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        import dj_database_url

        return {"default": dj_database_url.parse(database_url, conn_max_age=60)}

    sqlite_filename = os.getenv("DATABASE_FILE", "restaurantspy.sqlite3")
    return {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            # Separate SQLite filename keeps EquipWatch's db.sqlite3 untouched on main.
            "NAME": project_root / sqlite_filename,
            "OPTIONS": {
                "timeout": 20,
                # WAL + IMMEDIATE serialise concurrent staff writes without lock errors.
                "init_command": "PRAGMA journal_mode=WAL;",
                "transaction_mode": "IMMEDIATE",
            },
        }
    }


# --- Core Runtime & Hosts ---------------------------------------------------

DEBUG = env_bool("DEBUG", default=False)
SECRET_KEY = _resolve_secret_key(DEBUG)

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list(
    "CSRF_TRUSTED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000"
)

# Trust Render's injected external hostname automatically when deployed there.
RENDER_HOST = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if RENDER_HOST:
    ALLOWED_HOSTS.append(RENDER_HOST)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_HOST}")


# --- Applications & Middleware ----------------------------------------------

DJANGO_CORE_APPS = [
    # daphne must precede django.contrib.staticfiles so runserver handles ASGI/WebSockets.
    "daphne",
    "config.apps.SuperuserAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "channels",
]

PROJECT_APPS = [
    "core",
    "accounts",
    "tables",
    "inspections",
    "tasks",
    "reservations",
    "notifications",
    "cctv",
    "reports",
]

INSTALLED_APPS = DJANGO_CORE_APPS + THIRD_PARTY_APPS + PROJECT_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Serve collected static files directly when DEBUG=False (no Nginx required).
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Require authentication globally unless a view is decorated with @login_not_required.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    # Attach request.role and request.restaurant for each authenticated request.
    "core.middleware.RestaurantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"


# --- Templates --------------------------------------------------------------

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.app_context",
            ],
        },
    },
]


# --- Database, Channels & Cache ---------------------------------------------

DATABASES = _build_databases(BASE_DIR)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# In-memory channel layer suffices for a single web process; multi-process needs Redis.
CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}
}

# Process-local cache backs login lockouts, DRF throttling, and overdue-task checks.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
}


# --- Authentication, Sessions & Security ------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:home"
LOGOUT_REDIRECT_URL = "accounts:login"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 8 * 60 * 60  # 8 hours
SESSION_COOKIE_SAMESITE = "Lax"
# Front-end scripts read the CSRF token from a <meta> tag, keeping the cookie HttpOnly.
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"


# --- Internationalisation ---------------------------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True


# --- Static Files, Media & Reverse Proxy ------------------------------------

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    # Compress without filename hashing so templates referencing missing assets still render.
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

if env_bool("BEHIND_HTTPS_PROXY", default=bool(RENDER_HOST)):
    # Avoid SECURE_SSL_REDIRECT because local camera workers post over http://127.0.0.1.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Uploaded inspection photos are served via permission-checked views, not MEDIA_URL.
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "/media/"


# --- Django REST Framework --------------------------------------------------

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    "EXCEPTION_HANDLER": "core.api.json_exception_handler",
    # Views opt into rate limits via `throttle_scope`; ScopedRateThrottle enforces them.
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "detections": "120/min",
        "camera_frames": "3000/min",  # each recorded-video camera sends ~240/min; room for about 12
        "previews": "900/min",
        "reservations": "30/min",
    },
}


# --- Logging ----------------------------------------------------------------

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "{asctime} {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
        # Unrotated FileHandler avoids Windows file-locking errors across worker processes.
        "file": {
            "class": "logging.FileHandler",
            "filename": LOG_DIR / "app.log",
            "encoding": "utf-8",
            "formatter": "standard",
        },
    },
    "root": {"handlers": ["console", "file"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
    },
}


# --- Test Execution Overrides -----------------------------------------------

TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"
if TESTING:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    LOGGING["root"]["level"] = "ERROR"
    LOGGING["loggers"]["django"]["level"] = "ERROR"


# --- RestaurantSpy Domain Settings ------------------------------------------

APP_NAME = os.getenv("APP_NAME", "RestaurantSpy")
COLLEGE_NAME = os.getenv("COLLEGE_NAME", "")
TEAM_NAMES = os.getenv("TEAM_NAMES", "")

_default_base_url = f"https://{RENDER_HOST}" if RENDER_HOST else "http://127.0.0.1:8000"
SITE_BASE_URL = os.getenv("SITE_BASE_URL", _default_base_url).rstrip("/")

DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "").strip()
ALLOW_DEMO_SEED = env_bool("ALLOW_DEMO_SEED", default=False)

# Shared token and minimum confidence threshold for POST /api/v1/detections/.
DETECTION_API_TOKEN = os.getenv("DETECTION_API_TOKEN", "").strip()
DETECTION_MIN_CONFIDENCE = float(os.getenv("DETECTION_MIN_CONFIDENCE", "0.6"))

# Brute-force login lockout window per username and client IP.
LOGIN_MAX_FAILED_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60

# Inspection upload validation limits.
PHOTO_MAX_UPLOAD_BYTES = 5 * 1024 * 1024
PHOTO_MAX_DIMENSION = 1600
