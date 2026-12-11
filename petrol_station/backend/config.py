"""Application configuration.

Values are read from environment variables (or a `.env` file in the
project root). Local development falls back to SQLite; production should
set DATABASE_URL to a PostgreSQL or MySQL connection string, e.g.

    postgresql://user:pass@host:5432/petrol_station
    mysql+pymysql://user:pass@host:3306/petrol_station
"""
import os
import secrets
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")


def _bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _database_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{(PROJECT_DIR / 'database' / 'petrol_station.db').as_posix()}"
    # Some hosts (Heroku/Render) still hand out the old "postgres://" scheme.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    # This project installs psycopg2-binary; select it explicitly with SQLAlchemy 2.1.
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


class Config:
    ENV_NAME = os.environ.get("APP_ENV", "development")
    VERCEL = _bool("VERCEL", False)

    # Training portal: practice data in its own database, never the real one.
    DEMO_MODE = _bool("DEMO_MODE", False)
    # Real and training portals run on the same host (ports 8000/8001) and browsers
    # share cookies across ports, so each needs its own session cookie name.
    SESSION_COOKIE_NAME = "training_session" if DEMO_MODE else "session"
    # Training portal reads (never writes) the real station's set-up — shifts, pumps, tanks, prices —
    # so practice matches the real station.
    REAL_DATABASE_URL = os.environ.get("REAL_DATABASE_URL", "")
    # Online training portal (a separate Vercel project with its own practice database):
    # it fetches the real station's set-up from REAL_SETUP_URL (the real site's /api/demo/setup),
    # proving itself with TRAINING_SYNC_TOKEN, set to the same secret on both projects.
    REAL_SETUP_URL = os.environ.get("REAL_SETUP_URL", "")
    TRAINING_SYNC_TOKEN = os.environ.get("TRAINING_SYNC_TOKEN", "")
    # Real site: where the login page's "Training portal" button goes when it runs online.
    TRAINING_URL = os.environ.get("TRAINING_URL", "")

    # Secrets come only from the environment / .env (never from the code or git).
    # In production a missing SECRET_KEY stops the app (see create_app) instead of silently
    # inventing one that would log everybody out on every restart.
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    SECRET_KEY_FROM_ENV = bool(os.environ.get("SECRET_KEY"))

    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # HTTPS: when served on the internet set FORCE_HTTPS=true (http -> https redirect, HSTS,
    # Secure cookies). TRUST_PROXY=1 when behind a proxy/load balancer (Render, Nginx) so the
    # real client IP and https scheme are read from its X-Forwarded-* headers - never otherwise.
    FORCE_HTTPS = _bool("FORCE_HTTPS", False)
    TRUST_PROXY = int(os.environ.get("TRUST_PROXY", "1" if VERCEL else "0"))

    SESSION_COOKIE_HTTPONLY = True          # JavaScript can never read the session cookie
    SESSION_COOKIE_SAMESITE = "Lax"         # not sent on cross-site form posts
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False) or FORCE_HTTPS or VERCEL
    PERMANENT_SESSION_LIFETIME = timedelta(hours=int(os.environ.get("SESSION_HOURS", "12")))
    # Managers and the director are logged out after this many minutes without using the system
    # (the owner's choice, Dec 2026: a shared office computer left open). 0 = never. Staff are not affected.
    IDLE_MINUTES = int(os.environ.get("IDLE_MINUTES", "30"))
    # Managers and the director must turn on 2-step login before they can do anything else
    # (security audit S-03). Off until the station owner decides to require it.
    REQUIRE_TWO_STEP = _bool("REQUIRE_TWO_STEP", False)
    # Encrypts the authenticator-app keys in the database (security audit S-08). A long random value,
    # kept apart from SECRET_KEY. Once set, keep it: without it 2-step logins cannot be checked.
    TWO_STEP_KEY = os.environ.get("TWO_STEP_KEY", "")
    # Staff sign in with first.last@<this domain>, made by the system when the manager adds them. It is
    # a sign-in name only: no mailbox is needed.
    STAFF_EMAIL_DOMAIN = os.environ.get("STAFF_EMAIL_DOMAIN", "kigalaenergy.com").strip().lower()

    # Login protection (per client IP, on top of the 5-attempt account lock-out).
    LOGIN_RATE_LIMIT = int(os.environ.get("LOGIN_RATE_LIMIT", "20"))          # attempts ...
    LOGIN_RATE_WINDOW_SECONDS = int(os.environ.get("LOGIN_RATE_WINDOW", "600"))  # ... per 10 minutes
    # Every API route: requests per minute per device (a busy page makes about 5).
    API_RATE_LIMIT = int(os.environ.get("API_RATE_LIMIT", "300"))
    # Requests per minute for one signed-in account, from any devices together (a stolen session or a
    # script on someone's account cannot hammer the API by spreading over many devices).
    API_USER_RATE_LIMIT = int(os.environ.get("API_USER_RATE_LIMIT", "180"))
    # A device that goes over the limit this many times in 10 minutes, or gets this many
    # passwords wrong in 10 minutes (any accounts), is blocked for IP_BLOCK_MINUTES.
    API_STRIKES_TO_BLOCK = int(os.environ.get("API_STRIKES_TO_BLOCK", "5"))
    FAILED_LOGINS_TO_BLOCK = int(os.environ.get("FAILED_LOGINS_TO_BLOCK", "15"))
    IP_BLOCK_MINUTES = int(os.environ.get("IP_BLOCK_MINUTES", "30"))
    # Keep those counts and blocks in the database so every running copy shares them. On by
    # default on Vercel (many copies); the station computer is one process and counts in memory.
    SHARED_RATE_LIMITS = _bool("SHARED_RATE_LIMITS", VERCEL)

    FRONTEND_DIR = PROJECT_DIR / "frontend"
    UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", PROJECT_DIR / "uploads"))
    REPORTS_DIR = Path(os.environ.get("REPORTS_DIR", PROJECT_DIR / "reports"))
    # Nightly backups (flask backup / backup.bat). Best on an external drive or a synced cloud folder,
    # not this computer's own disk (security audit S-04). Empty: database/backups/daily.
    BACKUP_DIR = os.environ.get("BACKUP_DIR", "")
    BACKUP_KEEP_DAYS = int(os.environ.get("BACKUP_KEEP_DAYS", "30"))
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB receipts
    # Receipt uploads per person in 24 hours (security audit S-05): enough for real receipts, but a
    # stolen or misused login cannot fill the station computer's disk or the online storage.
    UPLOADS_PER_DAY = int(os.environ.get("UPLOADS_PER_DAY", "30"))
    MANAGER_UPLOADS_PER_DAY = int(os.environ.get("MANAGER_UPLOADS_PER_DAY", "150"))
    UPLOAD_MB_PER_DAY = int(os.environ.get("UPLOAD_MB_PER_DAY", "100"))
    MANAGER_UPLOAD_MB_PER_DAY = int(os.environ.get("MANAGER_UPLOAD_MB_PER_DAY", "500"))
    # Station computer: uploads stop while less than this much disk space is free.
    MIN_FREE_DISK_MB = int(os.environ.get("MIN_FREE_DISK_MB", "1024"))

    # Background monitor (shift generation, first-Wednesday detection, alerts). Online (Vercel) there
    # is no background thread: each page asks for the checks once it is shown (POST /api/checks).
    SCHEDULER_ENABLED = _bool("SCHEDULER_ENABLED", not VERCEL)
    SCHEDULER_INTERVAL_SECONDS = int(os.environ.get("SCHEDULER_INTERVAL_SECONDS", "300"))

    # Used only when the database is first created.
    DEFAULT_TIMEZONE = os.environ.get("STATION_TIMEZONE", "Africa/Dar_es_Salaam")
    DEFAULT_CURRENCY = os.environ.get("STATION_CURRENCY", "TZS")
    DEFAULT_STATION_NAME = os.environ.get("STATION_NAME", "Kigala Energies")
    # An empty value counts as not set (never an account with a blank password). The example passwords
    # are for the station computer only: on the internet the app refuses to start with them (app.py).
    INITIAL_MANAGER_USERNAME = os.environ.get("MANAGER_USERNAME") or "manager"
    # Empty: a random starting password is made and shown once (services/first_login.py).
    INITIAL_MANAGER_PASSWORD = os.environ.get("MANAGER_PASSWORD") or ""
    INITIAL_DIRECTOR_USERNAME = os.environ.get("DIRECTOR_USERNAME") or "director"
    INITIAL_DIRECTOR_PASSWORD = os.environ.get("DIRECTOR_PASSWORD") or ""

    TESTING = False


class TestConfig(Config):
    TESTING = True
    DEMO_MODE = False
    SESSION_COOKIE_NAME = "session"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    SCHEDULER_ENABLED = False
    SECRET_KEY = "test"
    INITIAL_MANAGER_PASSWORD = "ChangeMe123!"      # the tests log in with these
    INITIAL_DIRECTOR_PASSWORD = "Director123!"
    API_RATE_LIMIT = 100000   # tests that check the limit set their own
    API_USER_RATE_LIMIT = 100000


class DemoTestConfig(TestConfig):
    DEMO_MODE = True
    SESSION_COOKIE_NAME = "training_session"
