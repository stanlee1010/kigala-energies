"""Regression tests for the security review of Dec 2026 (SECURITY-AUDIT.md, findings S-01 ... S-12)."""
import io
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image

from backend.app import check_production_secrets, create_app
from backend.config import TestConfig
from backend.extensions import db

from .conftest import login, add_staff
from .test_audit_fixes import _code, _device, _turn_on

ROOT = Path(__file__).resolve().parents[1]


def director(app):
    return login(app, "director", "Director123!")


def _staff(app, manager, username="asha01"):
    add_staff(app, manager, "Asha", username)
    return login(app, username, "Temp@1234")


def _today(client):
    return client.get("/api/time").json["now"][:10]


def _photo(fmt="PNG", size=(40, 30), exif=False):
    img = Image.new("RGB", size, (200, 30, 30))
    out = io.BytesIO()
    if exif:
        tags = Image.Exif()
        tags[0x0110] = "SpyPhone 9"              # camera model: stands in for the hidden GPS location
        img.save(out, fmt, exif=tags)
    else:
        img.save(out, fmt)
    return out.getvalue()


def _upload(client, name, content):
    return client.post("/api/attachments", data={"file": (io.BytesIO(content), name)},
                       content_type="multipart/form-data")


@pytest.fixture()
def uploads(app, tmp_path):
    app.config["UPLOAD_DIR"] = tmp_path / "uploads"
    return app.config["UPLOAD_DIR"]


# S-02: no known passwords or weak keys on the internet ----------------------------------------------------
SAFE = {"TESTING": False, "ENV_NAME": "production", "VERCEL": False, "SECRET_KEY_FROM_ENV": True,
        "SECRET_KEY": "x" * 64, "TWO_STEP_KEY": "y" * 40,
        "INITIAL_MANAGER_PASSWORD": "Own-Manager-Pass-91", "INITIAL_DIRECTOR_PASSWORD": "Own-Director-Pass-27"}


@pytest.mark.parametrize("change, words", [
    ({"INITIAL_MANAGER_PASSWORD": "ChangeMe123!"}, "MANAGER_PASSWORD"),
    ({"INITIAL_DIRECTOR_PASSWORD": "Director123!"}, "DIRECTOR_PASSWORD"),
    ({"SECRET_KEY_FROM_ENV": False}, "SECRET_KEY must be set"),
    ({"SECRET_KEY": "change-me"}, "SECRET_KEY must be a long random value"),
    ({"SECRET_KEY": "short-but-random-9f2"}, "SECRET_KEY must be a long random value"),
    ({"TWO_STEP_KEY": "too-short"}, "TWO_STEP_KEY"),
    ({"ENV_NAME": "development", "VERCEL": True, "INITIAL_MANAGER_PASSWORD": "ChangeMe123!"}, "MANAGER_PASSWORD"),
])
def test_internet_server_refuses_to_start_with_unsafe_settings(change, words):
    with pytest.raises(RuntimeError, match=words):
        check_production_secrets({**SAFE, **change})


def test_safe_settings_and_the_station_computer_still_start():
    check_production_secrets(SAFE)
    check_production_secrets({**SAFE, "TWO_STEP_KEY": ""})                         # allowed, with a warning
    # The station computer (development) keeps the simple first-login passwords and its own random key.
    check_production_secrets({**SAFE, "ENV_NAME": "development", "SECRET_KEY_FROM_ENV": False,
                              "INITIAL_MANAGER_PASSWORD": "ChangeMe123!"})


def test_example_settings_file_has_no_passwords():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "ChangeMe123!" not in text and "Director123!" not in text
    for name in ("SECRET_KEY", "MANAGER_PASSWORD", "DIRECTOR_PASSWORD"):
        assert f"\n{name}=\n" in text.replace("\r\n", "\n")


# S-09: currency code cannot carry HTML; S-10: list sizes are capped ---------------------------------------
def test_currency_must_be_a_three_letter_code(app, manager):
    bad = manager.put("/api/settings", json={"settings": {"currency": '<img src=x onerror="alert(1)">'}})
    assert bad.status_code == 400
    assert manager.put("/api/settings", json={"settings": {"currency": "usd"}}).status_code == 200
    assert manager.get("/api/settings").json["settings"]["currency"] == "USD"


def test_list_limits_cannot_be_negative_or_huge(app, manager):
    from backend.models import AuditLog
    asha = _staff(app, manager).first_login_user["id"]                    # adding her is recorded too
    with app.app_context():
        total = AuditLog.query.filter_by(station_id=1).count()
    assert total > 1
    for limit, rows in (("-5", 1), ("0", 1), ("1", 1), ("99999999", total)):
        r = manager.get(f"/api/audit?limit={limit}")
        assert r.status_code == 200 and len(r.json["logs"]) == rows, limit
    assert manager.get(f"/api/users/{asha}/activity?limit=-5").status_code == 200
    assert manager.get(f"/api/users/{asha}/activity?limit=99999999").status_code == 200
    assert manager.get("/api/audit?limit=abc").status_code == 400


# S-07: a stolen session cannot guess the password on account screens ----------------------------------------
def test_wrong_current_password_counts_like_a_wrong_login(app, manager):
    wrong = {"current_password": "Guess-1234!", "new_password": "Brand-New-Pass-42!"}
    assert manager.post("/api/auth/change-password", json=wrong).status_code == 400
    assert manager.post("/api/auth/change-password", json=wrong).status_code == 400
    third = manager.post("/api/auth/change-password", json=wrong)
    assert third.status_code == 429 and third.json["retry_after"] == 30
    # While waiting, even the right password is refused: guessing cannot go faster than at the login page.
    right = dict(wrong, current_password="ChangeMe123!")
    assert manager.post("/api/auth/change-password", json=right).status_code == 429


def test_too_many_wrong_passwords_end_the_session(app, manager):
    from backend.models import LoginFailure, utcnow
    with app.app_context():
        for row in LoginFailure.query.filter_by(username="manager"):
            db.session.delete(row)
        db.session.add(LoginFailure(username="manager", ip="127.0.0.1", count=4, updated_at=utcnow()))  # 4 wrong
        db.session.commit()
    r = manager.post("/api/auth/two-step/setup", json={"password": "Guess-1234!"})
    assert r.status_code == 401 and "logged out" in r.json["error"]
    assert manager.get("/api/auth/me").status_code == 401
    with app.app_context():
        from backend.models import AuditLog
        assert AuditLog.query.filter_by(action="LOGGED OUT AFTER WRONG PASSWORDS").count() == 1


# S-05: uploads are limited and photos are cleaned -------------------------------------------------------------
def test_photos_are_resaved_without_hidden_details(app, manager, uploads):
    sent = _photo("JPEG", size=(3000, 1000), exif=True)
    assert Image.open(io.BytesIO(sent)).getexif()
    ok = _upload(manager, "receipt.jpg", sent)
    assert ok.status_code == 201
    kept = manager.get(f"/api/attachments/{ok.json['attachment']['id']}").data
    with Image.open(io.BytesIO(kept)) as img:
        assert not img.getexif() and max(img.size) == 2400 and img.format == "JPEG"
    assert ok.json["attachment"]["size_bytes"] == len(kept)


def test_fake_or_broken_photos_are_refused(app, manager, uploads):
    assert _upload(manager, "receipt.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64).status_code == 400
    assert _upload(manager, "receipt.png", _photo("PNG")).status_code == 201
    assert _upload(manager, "receipt.webp", _photo("WEBP")).status_code == 201


def test_upload_limits_per_day_and_free_disk(app, manager, uploads):
    app.config.update(MANAGER_UPLOADS_PER_DAY=2, UPLOADS_PER_DAY=1)
    assert _upload(manager, "a.png", _photo()).status_code == 201
    assert _upload(manager, "b.png", _photo()).status_code == 201
    third = _upload(manager, "c.png", _photo())
    assert third.status_code == 429 and "24 hours" in third.json["error"]
    asha = _staff(app, manager)
    assert _upload(asha, "a.png", _photo()).status_code == 201                  # each person has their own count
    assert _upload(asha, "b.png", _photo()).status_code == 429
    app.config.update(MANAGER_UPLOADS_PER_DAY=100, MANAGER_UPLOAD_MB_PER_DAY=0)
    assert _upload(manager, "d.png", _photo()).status_code == 429                # megabytes per day
    app.config.update(MANAGER_UPLOAD_MB_PER_DAY=500, MIN_FREE_DISK_MB=10 ** 12)
    full = _upload(manager, "e.png", _photo())
    assert full.status_code == 507 and "disk space" in full.json["error"]


def test_uploads_never_used_are_removed_after_four_days(app, manager, uploads):
    from backend.models import Attachment, AuditLog, utcnow
    from backend.services import receipts
    unused = _upload(manager, "unused.png", _photo()).json["attachment"]["id"]
    used = _upload(manager, "used.png", _photo()).json["attachment"]["id"]
    fresh = _upload(manager, "fresh.png", _photo()).json["attachment"]["id"]
    r = manager.post("/api/expenses", json={"category_name": "Cleaning", "description": "Soap", "amount": 5000,
                                           "expense_date": _today(manager), "receipt_attachment_id": used})
    assert r.status_code == 201
    with app.app_context():
        for att in Attachment.query.filter(Attachment.id.in_([unused, used])):
            att.created_at = utcnow() - timedelta(days=5)
        db.session.commit()
        names = {a.id: a.stored_name for a in Attachment.query}
        assert receipts.remove_unused(1) == 1
        db.session.commit()
        assert {a.id for a in Attachment.query} == {used, fresh}
        assert not (uploads / names[unused]).exists() and (uploads / names[used]).exists()
        assert AuditLog.query.filter_by(action="UNUSED RECEIPT UPLOADS REMOVED").count() == 1
        assert receipts.remove_unused(1) == 0


# S-03: 2-step login can be required for managers and the director -------------------------------------------
def test_required_two_step_blocks_managers_until_turned_on(app, manager):
    asha = _staff(app, manager)
    app.config["REQUIRE_TWO_STEP"] = True
    refused = manager.get("/api/alerts")
    assert refused.status_code == 403 and refused.json["must_set_up_two_step"] is True
    me = manager.get("/api/auth/me")
    assert me.status_code == 200 and me.json["user"]["two_step_required"] is True
    assert director(app).get("/api/director/overview").status_code == 403
    assert asha.get("/api/auth/me").json["user"]["two_step_required"] is False   # staff are not asked
    _turn_on(manager)
    assert manager.get("/api/alerts").status_code == 200
    assert manager.get("/api/auth/me").json["user"]["two_step_required"] is False


# S-08: 2-step keys are stored encrypted ---------------------------------------------------------------------
def test_two_step_keys_are_encrypted_with_two_step_key(app, manager):
    from backend.models import TwoStepLogin
    app.config["TWO_STEP_KEY"] = "k" * 40
    secret = _turn_on(manager)
    with app.app_context():
        stored = db.session.get(TwoStepLogin, manager.first_login_user["id"]).secret
    assert stored.startswith("enc1:") and secret not in stored
    device = _device(app, "10.4.0.1")
    ticket = device.post("/api/auth/login", json={"username": "manager", "password": "ChangeMe123!"}).json["ticket"]
    assert device.post("/api/auth/login/code", json={"ticket": ticket, "code": _code(secret, 1)}).status_code == 200
    # A different (or lost) TWO_STEP_KEY cannot read the keys: logins with a code stop, clearly.
    app.config["TWO_STEP_KEY"] = "z" * 40
    other = _device(app, "10.4.0.2")
    ticket = other.post("/api/auth/login", json={"username": "manager", "password": "ChangeMe123!"}).json["ticket"]
    assert other.post("/api/auth/login/code", json={"ticket": ticket, "code": _code(secret, 2)}).status_code == 503


def test_keys_saved_before_encryption_are_encrypted_by_the_upgrade(app, manager):
    from backend.models import TwoStepLogin
    from backend.services import twostep
    from backend.services.migrations import upgrade_006_two_step_keys
    secret = _turn_on(manager)                                     # no TWO_STEP_KEY yet: kept as it is
    uid = manager.first_login_user["id"]
    with app.app_context():
        assert db.session.get(TwoStepLogin, uid).secret == secret
        app.config["TWO_STEP_KEY"] = "k" * 40
        upgrade_006_two_step_keys()
        upgrade_006_two_step_keys()                                # running it again changes nothing
        stored = db.session.get(TwoStepLogin, uid).secret
        assert stored.startswith("enc1:") and twostep.unseal(stored) == secret
        assert twostep.unseal(twostep.seal("ABC")) == "ABC"


# S-01: money and fuel warnings are always urgent (a manager cannot downgrade them) ----------------------
def test_money_and_fuel_warnings_are_always_urgent(app, manager):
    from backend.models import Alert
    from backend.services import alerts
    from backend.services.migrations import upgrade_007_always_urgent_warnings
    kinds = {k["type"]: k for k in manager.get("/api/alerts/urgency").json["kinds"]}
    for kind in ("DEPOSIT_DIFFERENCE", "STOCK_MISMATCH", "MISSING_STOCK_UPDATE"):
        assert kinds[kind]["always"] is True and kinds[kind]["urgent"] is True
    manager.put("/api/alerts/urgency", json={"urgent": {"DEPOSIT_DIFFERENCE": False}})
    with app.app_context():
        alerts.raise_alert(1, "DEPOSIT_DIFFERENCE", "Cash short", "short", severity="WARNING", dedupe_key="DD:1")
        db.session.add(Alert(station_id=1, alert_type="STOCK_MISMATCH", title="Old", message="old",
                             severity="WARNING", dedupe_key="SM:old"))   # opened before this change
        db.session.commit()
        upgrade_007_always_urgent_warnings()
    severities = {a["alert_type"]: a["severity"] for a in manager.get("/api/alerts?resolved=0").json["alerts"]}
    assert severities["DEPOSIT_DIFFERENCE"] == "CRITICAL" and severities["STOCK_MISMATCH"] == "CRITICAL"


# S-01: the director sees what managers did -----------------------------------------------------------------------
def test_director_oversight_shows_what_managers_did(app, manager):
    from backend.services import alerts
    r = manager.post("/api/expenses", json={"category_name": "Repairs", "description": "Pump repair", "amount": 250000,
                                           "expense_date": _today(manager)})
    assert r.status_code == 201 and r.json["expense"]["status"] == "APPROVED"          # approved by the same manager
    fuels = {f["code"]: f["id"] for f in manager.get("/api/fuel-types").json["fuel_types"]}
    assert manager.post("/api/prices", json={"fuel_type_id": fuels["PETROL"], "price_per_litre": 3100}).status_code in (200, 201)
    with app.app_context():
        alerts.raise_alert(1, "DEPOSIT_DIFFERENCE", "Cash short", "Shift was 80,000 short", dedupe_key="DD:x")
        db.session.commit()
    alert_id = next(a["id"] for a in manager.get("/api/alerts?resolved=0").json["alerts"]
                    if a["alert_type"] == "DEPOSIT_DIFFERENCE")
    assert manager.post(f"/api/alerts/{alert_id}/resolve", json={"note": "Counted again, fine"}).status_code == 200

    d = director(app)
    checks = d.get("/api/director/checks?station=all&days=30").json
    assert [e["description"] for e in checks["self_approved_expenses"]] == ["Pump repair"]
    assert float(checks["self_approved_total"]) == 250000
    assert checks["self_approved_expenses"][0]["manager"]
    hand = checks["warnings_resolved_by_hand"]
    assert len(hand) == 1 and hand[0]["resolution_note"] == "Counted again, fine" and hand[0]["resolved_by_name"]
    assert "Fuel price changed" in [c["what"] for c in checks["sensitive_changes"]]
    assert checks["locations"]

    resolved = d.get("/api/director/alerts?resolved=1").json["alerts"]
    assert any(a["id"] == alert_id and a["resolved_by_name"] for a in resolved)
    logs = d.get("/api/director/audit?search=price").json["logs"]
    assert logs and all("PRICE" in r["action"] for r in logs) and logs[0]["user"]
    assert d.get("/api/director/audit?station=999999").json["logs"] == []
    assert d.get("/api/director/checks?station=abc").status_code == 400


def test_only_the_director_sees_oversight(app, manager):
    asha = _staff(app, manager)
    for url in ("/api/director/checks", "/api/director/alerts", "/api/director/audit"):
        assert manager.get(url).status_code == 403
        assert asha.get(url).status_code == 403
        assert app.test_client().get(url).status_code == 401


def test_oversight_page_is_in_the_director_menu():
    app_js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert '"/director/oversight.html"' in app_js
    page = (ROOT / "frontend" / "js" / "pages" / "director-oversight.js").read_text(encoding="utf-8")
    assert 'role: "DIRECTOR"' in page and "innerHTML" in page


# S-06: phones do not keep private answers -------------------------------------------------------------------------
def test_phones_do_not_keep_private_answers():
    import re
    sw = (ROOT / "frontend" / "sw.js").read_text(encoding="utf-8")
    never_saved = re.search(r"const NOT_KEPT = /\^\\/api\\/\(([^)]*)\)/;", sw)
    assert never_saved, "the list of answers phones never save is missing from sw.js"
    # Used for data asked for alone and for each part of data asked for together (app.js, /api/batch).
    assert "if (NOT_KEPT.test(url.pathname)) return;" in sw and "!NOT_KEPT.test(pathOf(address))" in sw
    kinds = never_saved.group(1).replace("\\/", "/").split("|")
    for private in ("salaries", "staff/my-salary", "users", "audit", "director", "government-payments", "capital"):
        assert private in kinds, private
    assert "response.status === 401" in sw and "caches.delete(API)" in sw     # logged out: saved answers go


# S-04: backups of the station computer ------------------------------------------------------------------------
def test_backup_command_makes_a_checked_copy_and_removes_old_ones(tmp_path):
    folder = tmp_path / "backups"

    class FileConfig(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{(tmp_path / 'station.db').as_posix()}"
        BACKUP_DIR = str(folder)
        BACKUP_KEEP_DAYS = 30
        UPLOAD_DIR = tmp_path / "uploads"

    app = create_app(FileConfig)
    try:
        FileConfig.UPLOAD_DIR.mkdir()
        (FileConfig.UPLOAD_DIR / "receipt1.png").write_bytes(_photo())
        folder.mkdir()
        (folder / "petrol_station_20000101_000000.db").write_bytes(b"old")
        result = app.test_cli_runner().invoke(args=["backup"])
        assert result.exit_code == 0, result.output
        assert "Backup saved" in result.output and "Old copies removed: 1" in result.output
        copies = list(folder.glob("petrol_station_*.db"))
        assert len(copies) == 1
        with sqlite3.connect(copies[0]) as copy:
            assert copy.execute("SELECT count(*) FROM users").fetchone()[0] >= 2
        assert (folder / "receipts" / "receipt1.png").exists()
    finally:
        with app.app_context():
            db.engine.dispose()


def test_backup_command_explains_online_databases(app):
    result = app.test_cli_runner().invoke(args=["backup"])                    # the tests use an in-memory database
    assert result.exit_code != 0 and "online database" in result.output
