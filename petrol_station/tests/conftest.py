import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app import create_app  # noqa: E402
from backend.config import TestConfig  # noqa: E402
from backend.extensions import db  # noqa: E402
from backend.services import guard, ratelimit  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    ratelimit.reset()
    guard.reset()
    yield
    ratelimit.reset()
    guard.reset()


@pytest.fixture()
def app():
    app = create_app(TestConfig)
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()


def browser_client(app):
    """A test client that behaves like this site's own pages (sends the anti-CSRF header)."""
    client = app.test_client()
    client.environ_base["HTTP_X_REQUESTED_WITH"] = "fetch"
    return client


def login(app, username, password, first_login=False):
    """Log in. A temporary password only allows changing it (see test_security); most tests are not
    about that, so the first-login password change is marked done for them unless first_login=True.
    client.first_login_user is the user as the server returned it at login."""
    client = browser_client(app)
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.json
    client.first_login_user = r.json["user"]
    if r.json["user"]["must_change_password"] and not first_login:
        from backend.models import User
        with app.app_context():
            user = db.session.get(User, r.json["user"]["id"])
            user.must_change_password = False
            db.session.commit()
    return client


@pytest.fixture()
def manager(app):
    return login(app, "manager", "ChangeMe123!")


def add_staff(app, manager, full_name="Asha", username=None, password="Temp@1234", **fields):
    """Add a staff member as the Staff page does: the server makes the sign-in name and a temporary
    password and returns them once (reply.json["sign_in"]). Most tests are not about that and sign
    in with a short name and a known password, so when `username` is given the account gets that
    name and `password` straight away. Returns the server's reply."""
    r = manager.post("/api/users", json={"full_name": full_name, **fields})
    if r.status_code == 201 and username:
        from backend.models import User
        with app.app_context():
            user = db.session.get(User, r.json["user"]["id"])
            user.username = username
            user.set_password(password)
            db.session.commit()
    return r


def business_clock_at(monkeypatch, hour, minute=0):
    """Set the business clock (services/clock.py) to today at hour:minute station time, so a test does
    not depend on when it runs. A night shift belongs to the day it started, so between midnight and
    its end "today" has no sales yet: tests about today's figures run in the daytime."""
    from datetime import datetime as real_datetime
    from zoneinfo import ZoneInfo

    from backend.services import clock
    tz = ZoneInfo("Africa/Dar_es_Salaam")                      # the test station's time zone
    at = real_datetime.now(tz).replace(hour=hour, minute=minute, second=0, microsecond=0)

    class FixedClock(real_datetime):
        @classmethod
        def now(cls, zone=None):
            return at.astimezone(zone) if zone is not None else at.replace(tzinfo=None)

    monkeypatch.setattr(clock, "datetime", FixedClock)
    return at.replace(tzinfo=None)


@pytest.fixture()
def daytime(monkeypatch):
    """The business clock at 10:00 today (station time)."""
    return business_clock_at(monkeypatch, 10)
