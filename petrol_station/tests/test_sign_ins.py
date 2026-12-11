"""Staff sign-in details are made by the server, never typed by the manager (services/accounts.py,
routes/users.py): first.last@kigalaenergy.com and a random temporary password, returned once. The
manager can give every staff member who still has an older typed username new details at once."""
import re

from backend.extensions import db
from backend.models import AuditLog, User

from .conftest import add_staff, browser_client, login

MADE_PASSWORD = re.compile(r"[A-HJ-NP-Za-km-z2-9]{5}-[A-HJ-NP-Za-km-z2-9]{5}")


def _audit_text(app):
    with app.app_context():
        return " ".join(f"{a.old_values} {a.new_values} {a.reason}" for a in AuditLog.query)


def test_new_staff_get_an_email_and_a_temporary_password_shown_once(app, manager):
    r = manager.post("/api/users", json={"full_name": "Asha Juma"})
    assert r.status_code == 201
    made = r.json["sign_in"]
    assert made["username"] == r.json["user"]["username"] == "asha.juma@kigalaenergy.com"
    assert MADE_PASSWORD.fullmatch(made["password"])
    asha = login(app, made["username"].upper(), made["password"], first_login=True)    # any capitals
    assert asha.first_login_user["must_change_password"] is True
    assert asha.get("/api/staff/my-shift").status_code == 403          # their own password first
    # Shown once: never in the staff list, the audit log or the database as text.
    assert made["password"] not in manager.get("/api/users").get_data(as_text=True)
    assert made["password"] not in _audit_text(app)
    with app.app_context():
        assert made["password"] not in User.query.filter_by(username=made["username"]).one().password_hash


def test_temporary_passwords_differ_and_follow_the_password_rules(app, manager):
    passwords = {manager.post("/api/users", json={"full_name": f"Staff {n}"}).json["sign_in"]["password"] for n in range(6)}
    assert len(passwords) == 6
    for p in passwords:
        assert any(c.isupper() for c in p) and any(c.islower() for c in p) and any(c.isdigit() for c in p) and "-" in p


def test_sign_in_names_from_any_name(app, manager):
    def made(name):
        return manager.post("/api/users", json={"full_name": name}).json["user"]["username"]
    assert made("Asha Juma") == "asha.juma@kigalaenergy.com"
    assert made("asha   JUMA") == "asha.juma2@kigalaenergy.com"            # taken: a number is added
    assert made("Asha Mary Juma") == "asha.juma3@kigalaenergy.com"         # first and last name
    assert made("Zoë O'Brien-Smith") == "zoe.smith@kigalaenergy.com"       # letters a-z only
    assert made("Baraka") == "baraka@kigalaenergy.com"
    assert made("<script>") == "script@kigalaenergy.com"
    assert made("姓名") == "staff@kigalaenergy.com"
    long = made("A" * 80 + " " + "B" * 80)
    assert len(long) <= 60 and long.endswith("@kigalaenergy.com")


def test_typed_details_from_a_page_saved_before_the_update_are_refused(app, manager):
    r = manager.post("/api/users", json={"full_name": "Asha", "username": "asha01", "password": "Temp@1234"})
    assert r.status_code == 409 and "reload" in r.json["error"]
    assert manager.post("/api/users", json={"full_name": "Asha", "password": "Temp@1234"}).status_code == 409
    uid = manager.post("/api/users", json={"full_name": "Asha"}).json["user"]["id"]
    assert manager.post(f"/api/users/{uid}/reset-password", json={"password": "Reset@2026a"}).status_code == 409


def test_a_reset_gives_new_details_and_ends_the_old_sessions(app, manager):
    made = manager.post("/api/users", json={"full_name": "Asha Juma"}).json
    asha = login(app, made["sign_in"]["username"], made["sign_in"]["password"])
    new = manager.post(f"/api/users/{made['user']['id']}/reset-password").json["sign_in"]
    assert new["username"] == made["sign_in"]["username"] and new["password"] != made["sign_in"]["password"]
    assert asha.get("/api/auth/me").status_code == 401                 # the old session ended
    assert browser_client(app).post("/api/auth/login", json={
        "username": new["username"], "password": made["sign_in"]["password"]}).status_code == 401
    assert login(app, new["username"], new["password"], first_login=True).first_login_user["must_change_password"]


def test_everyone_with_an_old_username_gets_new_details_at_once(app, manager):
    add_staff(app, manager, "Asha Juma", "asha01")                      # older typed usernames
    add_staff(app, manager, "Juma Ali", "juma01")
    gone = add_staff(app, manager, "Peter Mushi", "peter01").json["user"]["id"]
    manager.post(f"/api/users/{gone}/disable", json={})                 # disabled: not switched now
    kept = manager.post("/api/users", json={"full_name": "Neema Said"}).json["sign_in"]["username"]
    users = manager.get("/api/users").json["users"]
    old = {u["full_name"] for u in users if u["old_sign_in"]}
    assert old == {"Asha Juma", "Juma Ali", "Peter Mushi"}              # never the manager, never a new one

    r = manager.post("/api/users/new-sign-ins")
    assert r.status_code == 200
    given = {s["full_name"]: s for s in r.json["sign_ins"]}
    assert set(given) == {"Asha Juma", "Juma Ali"}
    assert given["Asha Juma"]["username"] == "asha.juma@kigalaenergy.com"
    assert all(MADE_PASSWORD.fullmatch(s["password"]) for s in given.values())
    assert browser_client(app).post("/api/auth/login", json={"username": "asha01", "password": "Temp@1234"}).status_code == 401
    asha = login(app, given["Asha Juma"]["username"], given["Asha Juma"]["password"], first_login=True)
    assert asha.first_login_user["must_change_password"] is True
    assert login(app, "manager", "ChangeMe123!").get("/api/auth/me").status_code == 200   # managers untouched
    with app.app_context():
        assert User.query.filter_by(username=kept).one()                                   # already new: kept
        logged = AuditLog.query.filter_by(action="MANAGER GAVE NEW SIGN-IN").count()
    assert logged == 2 and all(s["password"] not in _audit_text(app) for s in given.values())
    assert manager.post("/api/users/new-sign-ins").json["sign_ins"] == []              # nothing left to switch
    assert asha.post("/api/users/new-sign-ins").status_code == 403                     # managers only
