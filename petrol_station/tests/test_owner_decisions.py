"""The owner's security decisions of Dec 2026 (SECURITY-AUDIT.md, "Decisions"): the director is told
straight away from an amount, managers and the director are logged out after 30 idle minutes, the audit
log is fingerprinted, iPhone photos become JPEG, new installs get random starting passwords, and every
package is pinned."""
import io
import re
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image

from backend.app import create_app
from backend.config import TestConfig
from backend.extensions import db

from .conftest import browser_client, login

ROOT = Path(__file__).resolve().parents[1]


def director(app):
    return login(app, "director", "Director123!")


def _today(client):
    return client.get("/api/time").json["now"][:10]


def _expense(client, amount, words="Generator repair"):
    r = client.post("/api/expenses", json={"category_name": "Repairs", "description": words, "amount": amount,
                                          "expense_date": _today(client)})
    assert r.status_code == 201, r.json
    return r.json["expense"]


def _to_check(d):
    return d.get("/api/director/checks").json["to_check"]


def _raise(app, kind, details, fuel_type_id=None, key="x"):
    from backend.services import alerts
    with app.app_context():
        alerts.raise_alert(1, kind, f"{kind} test", "message", severity="CRITICAL", dedupe_key=f"{kind}:{key}",
                           fuel_type_id=fuel_type_id, details=details)
        db.session.commit()


def _open_id(manager, kind):
    return next(a["id"] for a in manager.get("/api/alerts?resolved=0").json["alerts"] if a["alert_type"] == kind)


# Question 1: the director is told straight away from TZS 200,000 ----------------------------------------------
def test_director_is_told_when_a_managers_own_expenses_reach_the_amount(app, manager):
    d = director(app)
    _expense(manager, 150000)
    assert _to_check(d) == [] and d.get("/api/director/to-check").json["count"] == 0
    _expense(manager, 60000, "Fuel for the generator")             # 210,000 on one day: split to stay under
    items = _to_check(d)
    assert len(items) == 1 and items[0]["alert_type"] == "DIRECTOR_CHECK" and items[0]["severity"] == "CRITICAL"
    assert "2 expenses" in items[0]["message"] and "210,000" in items[0]["message"]
    _expense(manager, 10000, "Soap")                                  # the same day's item is updated, not repeated
    assert len(_to_check(d)) == 1 and "220,000" in _to_check(d)[0]["message"]
    assert d.get("/api/director/to-check").json["count"] == 1

    # The manager never sees it, cannot close it, and does not know the amount.
    assert all(a["alert_type"] != "DIRECTOR_CHECK" for a in manager.get("/api/alerts?resolved=0").json["alerts"])
    assert "DIRECTOR_CHECK" not in manager.get("/api/alerts?resolved=0").json["open_counts"]
    assert manager.post(f"/api/alerts/{items[0]['id']}/resolve", json={"note": "fine"}).status_code == 404
    assert "director_check_amount" not in manager.get("/api/settings").json["settings"]
    assert d.get("/api/settings").json["settings"]["director_check_amount"] == "200000"

    r = d.post(f"/api/director/alerts/{items[0]['id']}/checked", json={"note": "Receipts seen"})
    assert r.status_code == 200 and r.json["alert"]["resolution_note"] == "Receipts seen"
    assert _to_check(d) == [] and d.get("/api/director/to-check").json["count"] == 0
    actions = [e["action"] for e in d.get("/api/director/audit?search=DIRECTOR").json["logs"]]
    assert "DIRECTOR CHECKED" in actions


def test_staff_expenses_approved_by_the_manager_are_not_self_approved(app, manager):
    manager.post("/api/users", json={"full_name": "Asha", "username": "asha01", "password": "Temp@1234"})
    asha = login(app, "asha01", "Temp@1234")
    expense = _expense(asha, 300000)
    assert expense["status"] == "PENDING"
    assert manager.post(f"/api/expenses/{expense['id']}/approve").status_code == 200
    assert _to_check(director(app)) == []


def test_director_is_told_when_a_manager_closes_a_big_cash_or_fuel_warning(app, manager):
    d = director(app)
    _raise(app, "DEPOSIT_DIFFERENCE", {"difference": -5000}, key="small")
    assert manager.post(f"/api/alerts/{_open_id(manager, 'DEPOSIT_DIFFERENCE')}/resolve",
                        json={"note": "Counted again"}).status_code == 200
    assert _to_check(d) == []                                             # below the amount

    _raise(app, "DEPOSIT_DIFFERENCE", {"difference": -250000}, key="big")
    big = _open_id(manager, "DEPOSIT_DIFFERENCE")
    assert manager.post(f"/api/alerts/{big}/resolve", json={"note": "Owner took it"}).status_code == 200
    items = _to_check(d)
    assert len(items) == 1 and "Owner took it" in items[0]["message"] and "-250,000" in items[0]["message"]

    fuels = {f["code"]: f["id"] for f in manager.get("/api/fuel-types").json["fuel_types"]}
    manager.post("/api/prices", json={"fuel_type_id": fuels["PETROL"], "price_per_litre": 3000})
    _raise(app, "STOCK_MISMATCH", {"difference": -100}, fuel_type_id=fuels["PETROL"])   # 100 L x 3,000
    manager.post(f"/api/alerts/{_open_id(manager, 'STOCK_MISMATCH')}/resolve", json={"note": "Dip error"})
    stock = [a for a in _to_check(d) if "STOCK_MISMATCH" in a["title"]]
    assert len(stock) == 1 and "300,000" in stock[0]["message"]


def test_only_the_director_changes_the_amount(app, manager):
    d = director(app)
    assert d.put("/api/director/check-amount", json={"amount": -1}).status_code == 400
    assert d.put("/api/director/check-amount", json={"amount": "lots"}).status_code == 400
    assert d.put("/api/director/check-amount", json={"amount": 500000}).json["check_amount"] == 500000
    assert float(d.get("/api/director/checks").json["check_amount"]) == 500000
    assert manager.put("/api/director/check-amount", json={"amount": 1}).status_code == 403
    manager.put("/api/settings", json={"settings": {"director_check_amount": "1"}})          # ignored
    assert float(d.get("/api/director/checks").json["check_amount"]) == 500000
    _expense(manager, 300000)
    assert _to_check(d) == []                                             # under the new amount
    assert d.post("/api/director/alerts/999999/checked").status_code == 404


# Question 2: managers and the director are logged out after 30 minutes without use ----------------------------
def _set_last_use(app, username, minutes_ago):
    from backend.models import User, UserSession, utcnow
    with app.app_context():
        user = User.query.filter_by(username=username).one()
        for row in UserSession.query.filter_by(user_id=user.id, ended_at=None):
            row.last_seen_at = utcnow() - timedelta(minutes=minutes_ago)
        db.session.commit()


def _last_use(app, username):
    from backend.models import User, UserSession
    with app.app_context():
        user = User.query.filter_by(username=username).one()
        return UserSession.query.filter_by(user_id=user.id, ended_at=None).one().last_seen_at


def test_managers_are_logged_out_after_30_minutes_without_use(app, manager):
    manager.post("/api/users", json={"full_name": "Asha", "username": "asha01", "password": "Temp@1234"})
    asha = login(app, "asha01", "Temp@1234")
    _set_last_use(app, "manager", 29)
    assert manager.get("/api/alerts").status_code == 200                   # still in time: counts as use
    _set_last_use(app, "manager", 31)
    r = manager.get("/api/alerts")
    assert r.status_code == 401 and r.json["idle"] is True and "30 minutes" in r.json["error"]
    assert manager.get("/api/auth/me").status_code == 401                  # the session has ended
    _set_last_use(app, "asha01", 600)
    assert asha.get("/api/auth/me").status_code == 200                     # staff are not affected


def test_the_clock_the_page_asks_for_is_not_use(app, manager):
    _set_last_use(app, "manager", 20)
    before = _last_use(app, "manager")
    assert manager.get("/api/time").status_code == 200
    assert _last_use(app, "manager") == before                            # the 5-minute clock does not count
    assert manager.get("/api/auth/me").status_code == 200                  # the page's "still being used"
    assert _last_use(app, "manager") > before


def test_idle_logout_can_be_switched_off(app, manager):
    app.config["IDLE_MINUTES"] = 0
    _set_last_use(app, "manager", 600)
    assert manager.get("/api/alerts").status_code == 200


# Question 5: audit log fingerprints ----------------------------------------------------------------------------
def test_audit_log_changes_outside_the_system_are_found(app, manager):
    from backend.models import AuditLog, utcnow
    from backend.services import audit_chain
    for name in ("asha01", "baraka01", "chiku01"):
        manager.post("/api/users", json={"full_name": name, "username": name, "password": "Temp@1234"})
    with app.app_context():
        assert audit_chain.seal_new() == 0                                  # entries under a minute old wait
        later = utcnow() + timedelta(minutes=2)
        sealed = audit_chain.seal_new(now=later)
        assert sealed == AuditLog.query.count() >= 3
        assert audit_chain.seal_new(now=later) == 0
        assert audit_chain.verify()["ok"] is True
    d = director(app)
    check = d.get("/api/director/audit-check").json
    assert check["ok"] is True and check["checked"] == sealed and check["last_sealed"]["id"]

    with app.app_context():                                                 # someone edits the database file
        ids = [r.id for r in AuditLog.query.order_by(AuditLog.id)]
        db.session.execute(db.text("UPDATE audit_logs SET reason = 'nothing happened' WHERE id = :i"), {"i": ids[1]})
        db.session.execute(db.text("DELETE FROM audit_logs WHERE id = :i"), {"i": ids[2]})
        db.session.commit()
    check = d.get("/api/director/audit-check").json
    assert check["ok"] is False and check["changed"] == [ids[1]] and check["deleted"] == [ids[2]]
    assert check["problems"] == 2
    assert manager.get("/api/director/audit-check").status_code == 403


def test_a_removed_seal_breaks_the_chain(app, manager):
    from backend.models import AuditLog, AuditSeal, utcnow
    from backend.services import audit_chain
    for name in ("asha01", "baraka01"):
        manager.post("/api/users", json={"full_name": name, "username": name, "password": "Temp@1234"})
    with app.app_context():
        audit_chain.seal_new(now=utcnow() + timedelta(minutes=2))
        ids = [r.id for r in AuditLog.query.order_by(AuditLog.id)]
        db.session.execute(db.text("DELETE FROM audit_logs WHERE id = :i"), {"i": ids[1]})
        db.session.delete(db.session.get(AuditSeal, ids[1]))                # the seal removed too
        db.session.commit()
        result = audit_chain.verify()
    assert result["ok"] is False and result["chain_broken"] == [ids[2]]


# Question 7: iPhone (HEIC) photos are saved as cleaned JPEG ------------------------------------------------------
def test_iphone_photos_become_jpeg(app, manager, tmp_path):
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    app.config["UPLOAD_DIR"] = tmp_path
    out = io.BytesIO()
    Image.new("RGB", (60, 40), (20, 90, 160)).save(out, "HEIF")
    r = manager.post("/api/attachments", data={"file": (io.BytesIO(out.getvalue()), "IMG_0042.HEIC")},
                     content_type="multipart/form-data")
    assert r.status_code == 201, r.json
    att = r.json["attachment"]
    assert att["content_type"] == "image/jpeg" and att["file_name"] == "IMG_0042.jpg"
    kept = manager.get(f"/api/attachments/{att['id']}")
    assert kept.mimetype == "image/jpeg"
    with Image.open(io.BytesIO(kept.data)) as img:
        assert img.format == "JPEG" and img.size == (60, 40) and not img.getexif()


# Question 8: a new install gets random starting passwords, shown once --------------------------------------------
def test_new_install_gets_random_starting_passwords(tmp_path, capsys):
    class NewInstall(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{(tmp_path / 'station.db').as_posix()}"
        INITIAL_MANAGER_PASSWORD = ""
        INITIAL_DIRECTOR_PASSWORD = ""

    app = create_app(NewInstall)
    try:
        note = tmp_path / "FIRST-LOGIN.txt"
        assert note.exists() and "FIRST LOGIN" in capsys.readouterr().out
        found = dict(re.findall(r"username:\s*(\S+)\s+password:\s*(\S+)", note.read_text(encoding="utf-8")))
        assert set(found) == {"manager", "director"}
        assert not {"ChangeMe123!", "Director123!"} & set(found.values()) and found["manager"] != found["director"]
        for username, password in found.items():
            client = browser_client(app)
            r = client.post("/api/auth/login", json={"username": username, "password": password})
            assert r.status_code == 200 and r.json["user"]["must_change_password"] is True
            assert client.post("/api/auth/change-password", json={
                "current_password": password, "new_password": "Kilimanjaro-Sunrise-77!"}).status_code == 200
            assert note.exists() == (username == "manager")                # gone once both are changed
        # The old example passwords never work on a new install.
        for username, old in (("manager", "ChangeMe123!"), ("director", "Director123!")):
            assert browser_client(app).post("/api/auth/login", json={"username": username, "password": old}).status_code == 401
    finally:
        with app.app_context():
            db.engine.dispose()


def test_configured_starting_passwords_are_not_announced(tmp_path, capsys):
    class Configured(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{(tmp_path / 'station.db').as_posix()}"

    app = create_app(Configured)
    try:
        assert not (tmp_path / "FIRST-LOGIN.txt").exists() and "FIRST LOGIN" not in capsys.readouterr().out
    finally:
        with app.app_context():
            db.engine.dispose()


# Question 6: every package at an exact version ------------------------------------------------------------------
def test_every_package_is_pinned():
    lines = [line.split("#", 1)[0].strip() for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    packages = [line for line in lines if line]
    assert len(packages) > 30
    for line in packages:
        assert re.match(r"^[A-Za-z0-9_.-]+==[0-9][^ ;]*( *;.*)?$", line), line
    names = [re.split(r"[=;]", line)[0].strip().lower() for line in packages]
    assert len(names) == len(set(names)) and "pillow-heif" in names

