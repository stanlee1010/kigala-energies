"""Flask application factory.

Run for development (from the petrol_station folder):
    python -m backend.app
Run for production:
    python serve.py            (Waitress, works on Windows and Linux)
    gunicorn -w 1 --threads 8 "backend.app:create_app()"
"""
import hashlib
import logging
import os
import re
import time
from decimal import Decimal
from pathlib import Path

import click
from flask import Flask, abort, jsonify, redirect, request, send_from_directory, session
from flask.sessions import SecureCookieSessionInterface
from sqlalchemy import event
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException
from werkzeug.security import safe_join

from .config import Config
from .extensions import db
from .models.base import serialize
from .routes.common import ApiError


class JSONProvider(DefaultJSONProvider):
    sort_keys = False

    @staticmethod
    def default(o):
        if isinstance(o, Decimal):
            return float(o)
        value = serialize(o)
        if value is o:
            return DefaultJSONProvider.default(o)
        return value


IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9-]{16,64}")
# The saves a phone may keep offline and send again (QUEUEABLE in js/app.js): only these use the key.
SAVED_ONCE = {"shifts.save_reading", "shifts.save_online", "expenses.save_shift_expenses",
              "expenses.save_my_expense_sheet"}


def save_once_key(user_id, key):
    """How a save's Idempotency-Key is kept: per person, so one person's keys never touch another
    person's saves. ":" is never in a key a device sends, so the two forms never mix."""
    return f"{user_id}:{hashlib.sha256(key.encode()).hexdigest()}"[:64]

# Passwords and keys anyone can read in this project's code and documentation.
KNOWN_PASSWORDS = frozenset({"ChangeMe123!", "Director123!"})
WEAK_SECRET_KEYS = frozenset({"change-me", "changeme", "secret", "secret-key", "dev", "test", "password"})
MIN_SECRET_KEY_LENGTH = 32


def check_production_secrets(config):
    """On the internet (APP_ENV=production or Vercel), refuse to start with secrets anyone can know.

    A known starting password lets the first visitor take the manager or director account (they log
    in with it and set their own password); a short or example SECRET_KEY lets anyone sign the
    2-step login tickets. Security audit S-02. The station computer (development) keeps the
    simple first-login passwords, since only someone at that computer can reach it.
    """
    if config.get("TESTING") or not (config["ENV_NAME"] == "production" or config["VERCEL"]):
        return
    problems = []
    if config["INITIAL_MANAGER_PASSWORD"] in KNOWN_PASSWORDS:
        problems.append("set a unique MANAGER_PASSWORD (the example one is public)")
    if config["INITIAL_DIRECTOR_PASSWORD"] in KNOWN_PASSWORDS:
        problems.append("set a unique DIRECTOR_PASSWORD (the example one is public)")
    key = config["SECRET_KEY"] if config.get("SECRET_KEY_FROM_ENV") else ""
    if not key:
        problems.append("SECRET_KEY must be set in the environment (.env)")
    elif key.strip().lower() in WEAK_SECRET_KEYS or len(key) < MIN_SECRET_KEY_LENGTH:
        problems.append(f"SECRET_KEY must be a long random value (at least {MIN_SECRET_KEY_LENGTH} characters): "
                        "python -c \"import secrets;print(secrets.token_hex(32))\"")
    two_step_key = config.get("TWO_STEP_KEY") or ""
    if two_step_key and len(two_step_key) < MIN_SECRET_KEY_LENGTH:
        problems.append(f"TWO_STEP_KEY must be a long random value (at least {MIN_SECRET_KEY_LENGTH} characters)")
    if problems:
        raise RuntimeError("Not starting on the internet with unsafe settings: " + "; ".join(problems))
    if not two_step_key:
        logging.getLogger(__name__).warning(
            "TWO_STEP_KEY is not set: 2-step login keys are stored unencrypted (security audit S-08)")


def _tune_sqlite(engine):
    """Local SQLite: let many people work at once. WAL lets readers carry on while one person
    saves; busy_timeout makes a second writer wait its turn instead of failing."""
    if engine.url.get_backend_name() != "sqlite":
        return
    in_memory = engine.url.database in (None, "", ":memory:")
    read_only = "mode=ro" in str(engine.url)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA busy_timeout=15000")
        if not in_memory and not read_only:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()


class ApiOnlySessionInterface(SecureCookieSessionInterface):
    """Only API replies send or refresh the login cookie.

    Page files (HTML, CSS, JS, images) then carry nothing personal, so a CDN may keep one copy for
    everyone. Every page calls the API, which keeps the login fresh.
    """

    def save_session(self, app, session, response):
        if request.path.startswith("/api/"):
            super().save_session(app, session, response)


def create_app(config_class=Config):
    frontend_dir = Path(config_class.FRONTEND_DIR)
    app = Flask(__name__, static_folder=None)
    app.config.from_object(config_class)
    app.session_interface = ApiOnlySessionInterface()
    if app.config["VERCEL"] and app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:"):
        raise RuntimeError("Vercel deployments require DATABASE_URL to point to a persistent PostgreSQL database")
    check_production_secrets(app.config)
    if app.config.get("TRUST_PROXY"):
        # Behind a trusted load balancer, use its client IP and HTTPS headers.
        from werkzeug.middleware.proxy_fix import ProxyFix
        hops = app.config["TRUST_PROXY"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)
    app.json_provider_class = JSONProvider
    app.json = JSONProvider(app)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    db.init_app(app)
    with app.app_context():
        _tune_sqlite(db.engine)

    from .auth.routes import bp as auth_bp
    from .routes import (alerts, batch, capital, dashboard, demo, director, expenses, fuel, government, messages,
                         oversight, pumps, refills, reports, roster, salaries, shifts, tanks, users)
    app.register_blueprint(auth_bp)
    for module in (users, pumps, tanks, fuel, capital, shifts, roster, refills, expenses, salaries, government, alerts,
                   messages, dashboard, reports, director, oversight, demo, batch):
        app.register_blueprint(module.bp)

    STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}

    @app.before_request
    def enforce_https_and_same_origin():
        # Force HTTPS on the internet (the health check stays reachable for the host's probe).
        if app.config.get("FORCE_HTTPS") and not request.is_secure and request.path != "/healthz":
            return redirect(request.url.replace("http://", "https://", 1), code=308)
        # Rate limit every API route per device; block a device that keeps attacking.
        if request.path.startswith("/api/"):
            from .services import guard
            from .services.audit import client_ip
            refused = guard.check_api_request(client_ip(), session.get("user_id"))
            if refused:
                status, message, retry_after = refused
                response = jsonify({"error": message, "retry_after": retry_after})
                response.headers["Retry-After"] = str(retry_after)
                return response, status
        # Block cross-site request forgery: a state-changing API call must be JSON or carry the
        # X-Requested-With header that only this site's own JavaScript sends (browsers do not let
        # other websites add it without permission).
        if request.path.startswith("/api/") and request.method in STATE_CHANGING:
            if not request.is_json and request.headers.get("X-Requested-With") != "fetch":
                return jsonify({"error": "Request blocked: it did not come from this website."}), 403
        return None

    @app.errorhandler(ApiError)
    def handle_api_error(exc):
        db.session.rollback()
        return jsonify(exc.to_dict()), exc.status

    @app.errorhandler(ValueError)
    @app.errorhandler(TypeError)
    def handle_bad_value(exc):
        # e.g. letters sent where a number is expected: a clear 400, not a server error.
        db.session.rollback()
        if request.path.startswith("/api/"):
            app.logger.warning("Rejected invalid input on %s: %s", request.path, exc, exc_info=True)
            return jsonify({"error": "Some of the information sent is not valid. Please check and try again."}), 400
        raise exc

    @app.errorhandler(HTTPException)
    def handle_http(exc):
        if request.path.startswith("/api/"):
            return jsonify({"error": exc.description}), exc.code
        if exc.code == 404:
            return send_page("404.html"), 404
        return exc

    @app.errorhandler(Exception)
    def handle_unexpected(exc):
        db.session.rollback()
        app.logger.exception("Unhandled error")
        return jsonify({"error": "Something went wrong on the server. The error has been logged."}), 500

    versions = {"checked": 0.0, "stamp": None, "v": ""}

    def app_version():
        """A short fingerprint of every frontend file. File times are looked at every 10 seconds
        (files can change without a server restart); the contents are hashed only when they moved."""
        now = time.monotonic()
        if versions["v"] and now - versions["checked"] < 10:
            return versions["v"]
        versions["checked"] = now
        files = sorted(f for f in frontend_dir.rglob("*") if f.is_file())
        stamp = [(f.as_posix(), f.stat().st_mtime, f.stat().st_size) for f in files]
        if stamp != versions["stamp"]:
            digest = hashlib.sha256()
            for f in files:
                digest.update(f.relative_to(frontend_dir).as_posix().encode() + b"\0" + f.read_bytes())
            versions["stamp"], versions["v"] = stamp, digest.hexdigest()[:12]
        return versions["v"]

    @app.after_request
    def security_headers(response):
        # Changes whenever a page file changes: phones then refresh their saved copies (see sw.js).
        response.headers["X-App-Version"] = app_version()
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        # A private tool: search engines must not list it (see also /robots.txt and the page meta tags).
        response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy",
                                    "geolocation=(), microphone=(), payment=(), usb=(), camera=(self)")
        response.headers.setdefault(
            "Content-Security-Policy",
            # Scripts only from this site: Chart.js is kept in frontend/js/vendor (saved for offline use).
            "default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; font-src 'self'; "
            "img-src 'self' data: blob:; connect-src 'self'; "
            "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
        if app.config.get("FORCE_HTTPS"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        # The health check too: a kept "ok" would say the server and database work when they do not.
        if request.path.startswith("/api/") or request.path == "/healthz":
            response.headers["Cache-Control"] = "no-store"
        else:
            # Pages, scripts and styles: always check for a newer version (cheap 304 if unchanged),
            # so every phone gets updates immediately instead of an old cached copy.
            response.headers["Cache-Control"] = "no-cache"
            # Chrome/Edge: build the page behind a link the moment it is touched or hovered, so it
            # opens at once when tapped (rules in frontend/speculation-rules.json).
            if response.mimetype == "text/html":
                response.headers["Speculation-Rules"] = '"/speculation-rules.json"'
            # Vercel: keep the files in the nearby CDN so pages open fast (each deploy starts a fresh
            # cache, so updates still show at once). Never for anything tied to a login.
            if (app.config.get("VERCEL") and response.status_code == 200 and "Set-Cookie" not in response.headers
                    and "Cookie" not in response.headers.get("Vary", "")):
                response.headers["Vercel-CDN-Cache-Control"] = "max-age=31536000"
        return response

    # ------------------------------------------------------------ frontend
    etags = {}

    def send_page(path):
        """A frontend file whose ETag comes from its contents (file times are not kept on every host)."""
        safe = safe_join(str(frontend_dir), path)
        target = Path(safe) if safe else None
        try:
            stat = target.stat()
            if not target.is_file():
                raise OSError
        except (OSError, AttributeError):
            return send_from_directory(frontend_dir, path)   # 404 page
        key = (path, stat.st_mtime, stat.st_size)
        if etags.get(path, (None,))[0] != key:
            etags[path] = (key, hashlib.sha256(target.read_bytes()).hexdigest()[:20])
        mimetype = "application/speculationrules+json" if path == "speculation-rules.json" else None
        return send_from_directory(frontend_dir, path, etag=etags[path][1], mimetype=mimetype)

    @app.get("/")
    def index():
        return send_page("index.html")

    @app.get("/<path:path>")
    def frontend(path):
        if path.startswith("api/"):
            abort(404)
        target = frontend_dir / path
        if target.is_dir():
            path = f"{path.rstrip('/')}/index.html"
        return send_page(path)

    @app.get("/healthz")
    def health():
        db.session.execute(db.text("SELECT 1"))
        return jsonify({"status": "ok"})

    # Registered last, so nothing else commits before the request's own work: the key is saved in
    # the same transaction as the change (and rolled back with it if the save fails).
    @app.before_request
    def apply_each_save_once():
        key = request.headers.get("Idempotency-Key")
        # Only on the saves a phone may send again (SAVED_ONCE), and only for a signed-in person:
        # anywhere else the key is ignored, so nobody can fill the table without signing in.
        if not key or request.method != "PUT" or request.endpoint not in SAVED_ONCE:
            return None
        if not IDEMPOTENCY_KEY.fullmatch(key):
            return jsonify({"error": "Invalid Idempotency-Key"}), 400
        from .auth import current_user
        me = current_user()           # first: it may save the time of use, which must not save the key
        if me is None:
            return None               # the save itself answers (log in again)
        from .models import ProcessedRequest
        mine = save_once_key(me.id, key)
        # Keys saved before Dec 2026 were kept as sent: a save sent again after the update still
        # finds them. (They are all forgotten 60 days later; this second look can go after Feb 2027.)
        if db.session.get(ProcessedRequest, mine) is not None or db.session.get(ProcessedRequest, key) is not None:
            return jsonify({"ok": True, "already_saved": True})      # sent again: already applied
        now = int(time.time())
        db.session.add(ProcessedRequest(key=mine, created_at=now))
        if now % 50 == 0:   # now and then: forget keys older than 60 days
            db.session.query(ProcessedRequest).filter(ProcessedRequest.created_at < now - 60 * 86400).delete()
        return None

    register_cli(app)

    with app.app_context():
        from .services.bootstrap import bootstrap
        created = bootstrap()
        if app.config["DEMO_MODE"]:
            from .models import Station, User
            from .services.clock import paused_at
            from .services.bootstrap import training_lock
            from .services.demo import needs_rebuild, reset, scramble_passwords, seed
            # Online, several copies can start at once: they take turns, and each looks again at what
            # the copy before it built (so the practice data is never built twice).
            with training_lock():
                station = Station.query.first()
                if not User.query.filter(User.username.like("demo.%")).first():
                    seed() if created else reset()     # new database / unfinished practice data
                elif paused_at(station.id) is None or needs_rebuild(station.id):
                    reset()   # older practice data, or the real station's shifts/pumps/tanks changed
                else:
                    scramble_passwords()
                    db.session.commit()
            app.logger.warning("Training portal: practice data ready (trainees sign in by choosing their shift)")
        elif created:
            app.logger.warning("Created station and initial manager account '%s' - change the password at first login.",
                               app.config["INITIAL_MANAGER_USERNAME"])

    from .services import scheduler
    scheduler.start(app)
    return app


def register_cli(app):
    @app.cli.command("backup")
    def backup_command():
        """Back up the station database and receipts (run nightly by backup.bat / Task Scheduler)."""
        from .services.backup import run_backup
        try:
            done = run_backup()
        except RuntimeError as exc:
            raise click.ClickException(str(exc))
        print(f"Backup saved: {done['file']} ({done['size_mb']} MB). New receipt files copied: "
              f"{done['new_receipts']}. Old copies removed: {done['old_copies_removed']}.")

    @app.cli.command("check")
    def run_checks_command():
        """Run the real-time business checks once (shifts, periods, alerts)."""
        from .services.monitor import run_all_stations
        run_all_stations()
        print("Checks completed.")

    @app.cli.command("reset-two-step")
    @click.argument("username")
    def reset_two_step(username):
        """Switch off 2-step login for one account (e.g. the director lost the phone with the app)."""
        from .auth.routes import forget_devices
        from .models import TwoStepLogin, User
        user = User.query.filter(db.func.lower(User.username) == username.lower()).first()
        row = db.session.get(TwoStepLogin, user.id) if user else None
        if row is None:
            print("That account has no 2-step login.")
            return
        db.session.delete(row)
        forget_devices(user.id)
        db.session.commit()
        print(f"2-step login switched off for {user.username}. They can turn it on again after logging in.")

    @app.cli.command("reset-manager-password")
    def reset_manager_password():
        """Reset the first manager account's password (prompts for a new one)."""
        import getpass
        from .models import User
        user = User.query.filter_by(role="MANAGER").order_by(User.id).first()
        password = getpass.getpass(f"New password for {user.username}: ")
        user.set_password(password)
        user.must_change_password = True
        user.is_active = True
        user.locked_until = None
        from .auth.routes import forget_failures
        forget_failures(user.username)
        db.session.commit()
        print("Password updated.")


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    if debug and host not in ("127.0.0.1", "localhost", "::1"):
        # The debugger can run code typed into the browser: never reachable from other devices.
        raise SystemExit("Refusing to start the debugger on the network: use serve.py, or set FLASK_DEBUG=0.")
    application = create_app()
    application.run(host=host, port=int(os.environ.get("PORT", "5000")), debug=debug)
