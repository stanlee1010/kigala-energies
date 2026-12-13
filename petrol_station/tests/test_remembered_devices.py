"""2-step login remembers each phone or computer: once the code was typed there, it is asked again only
when 30 days pass without a sign-in there. The password is always asked, and a new device always asks."""
import hashlib
from datetime import timedelta

from backend.extensions import db

from .conftest import login
from .test_audit_fixes import _code, _device, _turn_on

PASSWORD = "ChangeMe123!"
COOKIE = "kigala_device"


def _sign_in(device, password=PASSWORD, username="manager"):
    return device.post("/api/auth/login", json={"username": username, "password": password})


def _with_code(device, secret, username="manager", password=PASSWORD):
    first = _sign_in(device, password, username).json
    assert first["two_step_required"] is True
    r = device.post("/api/auth/login/code", json={"ticket": first["ticket"], "code": _code(secret, 1)})
    assert r.status_code == 200, r.json
    return r


def _device_cookie(response):
    return next((c for c in response.headers.getlist("Set-Cookie") if c.startswith(COOKIE + "=")), None)


def _rows(app):
    from backend.models import RememberedDevice
    with app.app_context():
        return [dict(device_hash=r.device_hash, user_id=r.user_id, last_used_at=r.last_used_at)
                for r in RememberedDevice.query.all()]


def _last_used(app, days_ago):
    from backend.models import RememberedDevice, utcnow
    with app.app_context():
        RememberedDevice.query.update({"last_used_at": utcnow() - timedelta(days=days_ago)})
        db.session.commit()


def test_a_device_where_the_code_was_typed_is_not_asked_again(app, manager):
    from backend.models import AuditLog
    secret = _turn_on(manager)
    phone = _device(app, "10.6.0.1")
    cookie = _device_cookie(_with_code(phone, secret))
    assert cookie and "HttpOnly" in cookie and "Path=/api/auth/login" in cookie and "SameSite=Strict" in cookie
    assert "Max-Age=2592000" in cookie                                   # 30 days
    key = cookie.split(";")[0].split("=", 1)[1]
    rows = _rows(app)
    assert len(rows) == 1 and rows[0]["device_hash"] == hashlib.sha256(key.encode()).hexdigest()   # only a digest
    assert all(key not in str(value) for value in rows[0].values())

    phone.post("/api/auth/logout")
    again = _sign_in(phone)
    assert again.status_code == 200 and "two_step_required" not in again.json and again.json["user"]["two_step"]
    assert phone.get("/api/auth/me").status_code == 200
    assert _device_cookie(again).split(";")[0] == cookie.split(";")[0]   # the same key, kept 30 more days
    with app.app_context():
        skipped = AuditLog.query.filter_by(action="USER LOGGED IN").order_by(AuditLog.id.desc()).first()
        assert "2-step code not asked" in skipped.reason

    # Another phone or computer: the code is asked.
    assert _sign_in(_device(app, "10.6.0.2")).json["two_step_required"] is True
    # The remembered device still needs the right password.
    phone.post("/api/auth/logout")
    assert _sign_in(phone, "Not-The-Password1!").status_code == 401
    assert phone.get("/api/auth/me").status_code == 401


def test_the_code_is_asked_again_after_30_days_without_a_sign_in_there(app, manager):
    from backend.models import utcnow
    secret = _turn_on(manager)
    phone = _device(app, "10.6.1.1")
    _with_code(phone, secret)
    phone.post("/api/auth/logout")
    _last_used(app, 29)
    assert "user" in _sign_in(phone).json                                # 29 days: still remembered...
    assert utcnow() - _rows(app)[0]["last_used_at"] < timedelta(minutes=1)   # ...and the 30 days start again
    phone.post("/api/auth/logout")
    _last_used(app, 31)
    assert _sign_in(phone).json["two_step_required"] is True


def test_changing_the_password_makes_every_device_ask_again(app, manager):
    secret = _turn_on(manager)
    phone = _device(app, "10.6.2.1")
    _with_code(phone, secret)
    phone.post("/api/auth/logout")
    new = "Kituo4Mafuta9!"
    assert manager.post("/api/auth/change-password",
                        json={"current_password": PASSWORD, "new_password": new}).status_code == 200
    assert _sign_in(phone, new).json["two_step_required"] is True


def test_turning_two_step_off_or_a_director_reset_forgets_every_device(app, manager):
    from backend.models import TwoStepLogin
    secret = _turn_on(manager)
    phone = _device(app, "10.6.3.1")
    _with_code(phone, secret)
    assert len(_rows(app)) == 1
    uid = manager.first_login_user["id"]
    with app.app_context():                                              # the login used the newest code
        db.session.get(TwoStepLogin, uid).last_step = None
        db.session.commit()
    assert manager.post("/api/auth/two-step/off", json={"password": PASSWORD, "code": _code(secret)}).json["enabled"] is False
    assert _rows(app) == []

    secret = _turn_on(manager)
    _with_code(phone, secret)
    assert len(_rows(app)) == 1
    director = login(app, "director", "Director123!")
    assert director.post(f"/api/director/managers/{uid}/reset-two-step").status_code == 200
    assert _rows(app) == []
    _turn_on(manager)                                                    # on again, with a new phone
    phone.post("/api/auth/logout")
    assert _sign_in(phone).json["two_step_required"] is True


def test_a_device_turned_on_again_before_is_not_remembered(app, manager):
    """Even a row left over from before 2-step login was last turned on does not count."""
    from backend.models import RememberedDevice, TwoStepLogin, utcnow
    secret = _turn_on(manager)
    phone = _device(app, "10.6.4.1")
    _with_code(phone, secret)
    phone.post("/api/auth/logout")
    with app.app_context():
        two_step = db.session.get(TwoStepLogin, manager.first_login_user["id"])
        two_step.enabled_at = utcnow() + timedelta(seconds=5)           # turned on after the code was typed
        db.session.commit()
        assert RememberedDevice.query.count() == 1
    assert _sign_in(phone).json["two_step_required"] is True


def test_one_device_is_remembered_for_each_person_separately(app, manager):
    director = login(app, "director", "Director123!")
    manager_secret = _turn_on(manager)
    director_secret = _turn_on(director, "Director123!")
    office = _device(app, "10.6.5.1")
    key = _device_cookie(_with_code(office, manager_secret)).split(";")[0]
    office.post("/api/auth/logout")
    # The director has not typed a code here yet: asked.
    assert _sign_in(office, "Director123!", "director").json["two_step_required"] is True
    assert _device_cookie(_with_code(office, director_secret, "director", "Director123!")).split(";")[0] == key
    office.post("/api/auth/logout")
    assert "user" in _sign_in(office, "Director123!", "director").json
    office.post("/api/auth/logout")
    assert "user" in _sign_in(office).json
    assert len(_rows(app)) == 2


def test_a_made_up_or_borrowed_device_key_does_not_skip_the_code(app, manager):
    secret = _turn_on(manager)
    stranger = _device(app, "10.6.6.1")
    stranger.set_cookie(COOKIE, "x" * 43, path="/api/auth/login")
    assert _sign_in(stranger).json["two_step_required"] is True
    stranger.set_cookie(COOKIE, "short", path="/api/auth/login")
    assert _sign_in(stranger).json["two_step_required"] is True
    # The password alone never gives a new device a device key: only a typed code does.
    phone = _device(app, "10.6.6.2")
    _with_code(phone, secret)
    phone.post("/api/auth/logout")
    plain = _device(app, "10.6.6.3")
    first = _sign_in(plain)
    assert first.json["two_step_required"] is True and _device_cookie(first) is None


def test_without_two_step_login_no_device_cookie_is_set(app, manager):
    r = _sign_in(_device(app, "10.6.7.1"))
    assert "user" in r.json and _device_cookie(r) is None
