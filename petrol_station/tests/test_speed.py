"""Opening a page stays fast online, where every database query is a trip over the network
(CLAUDE.md invariant 11):
  * the station checks never run inside another request: the page asks for them once it is shown
    (POST /api/checks), and they run at most once a minute for every copy of the app;
  * lists build their reply before saving, so rows are not loaded again one by one, and per-row
    totals come from one grouped query;
  * a restart looks at the database once to find missing tables.
"""
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import event, inspect

from backend.app import create_app
from backend.config import TestConfig
from backend.extensions import db
from backend.models import RateCounter
from backend.services import monitor

from .conftest import browser_client, login
from .test_owner_decisions import _last_use, _set_last_use

MINUTE = 1_800_000_000          # a moment that starts a minute (unix seconds)


@contextmanager
def counted(app):
    """The database queries made inside the block."""
    with app.app_context():
        engine = db.engine
    seen = []

    def note(*_args, **_kwargs):
        seen.append(1)

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


def _today(app):
    from backend.services.clock import today_local
    with app.app_context():
        return today_local(1)


def test_station_checks_never_run_inside_other_requests(app, manager, monkeypatch):
    ran = []
    monkeypatch.setattr(monitor, "run_checks", lambda station_id: ran.append(station_id))
    monkeypatch.setattr(monitor, "time", SimpleNamespace(time=lambda: MINUTE + 10))
    for url in ("/api/auth/me", "/api/dashboard/manager", "/api/shifts", "/api/time", "/api/alerts", "/api/settings"):
        assert manager.get(url).status_code == 200, url
    assert ran == []                                                    # no page waited for them
    assert manager.post("/api/checks").json == {"ran": True}            # asked for once the page is shown
    assert ran == [1]
    assert manager.post("/api/checks").json == {"ran": False}           # not again in the same minute
    assert ran == [1]


def test_station_checks_need_a_login_and_are_not_use(app, manager):
    assert browser_client(app).post("/api/checks").status_code == 401
    _set_last_use(app, "manager", 20)
    before = _last_use(app, "manager")
    assert manager.post("/api/checks").status_code == 200
    assert _last_use(app, "manager") == before                          # sent by the page, not by the person


def test_a_failing_check_is_logged_not_shown(app, manager, monkeypatch):
    def broken(_station_id):
        raise RuntimeError("check failed")
    monkeypatch.setattr(monitor, "run_checks", broken)
    r = manager.post("/api/checks")
    assert r.status_code == 200 and r.json == {"ran": False}
    assert manager.get("/api/auth/me").status_code == 200


def test_checks_run_once_a_minute_for_every_copy_of_the_app(tmp_path, monkeypatch):
    class Online(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{(tmp_path / 'station.db').as_posix()}"

    first, second = create_app(Online), create_app(Online)        # two copies, one database
    ran = []
    monkeypatch.setattr(monitor, "run_all_stations", lambda: ran.append(1))
    try:
        with first.app_context():
            assert monitor.run_checks_if_due(now=MINUTE + 5) is True
        with second.app_context():
            assert monitor.run_checks_if_due(now=MINUTE + 40) is False    # same minute, other copy
            assert monitor.run_checks_if_due(now=MINUTE + 65) is True     # the next minute
        assert ran == [1, 1]
        with first.app_context():
            assert monitor.run_checks_if_due(now=MINUTE + 2 * 86400) is True
            claims = RateCounter.query.filter_by(key=monitor.CLAIM_KEY).count()
        assert claims == 1                                                 # claims older than a day are removed
    finally:
        for copy in (first, second):
            with copy.app_context():
                db.session.remove()
                db.engine.dispose()


def test_shift_list_does_not_query_once_per_shift(app, manager):
    today = _today(app)
    manager.post("/api/shifts/generate", json={"start_date": (today - timedelta(days=9)).isoformat(),
                                               "end_date": today.isoformat()})

    def listed(days):
        with counted(app) as seen:
            r = manager.get(f"/api/shifts?start={(today - timedelta(days=days)).isoformat()}&end={today.isoformat()}")
        assert r.status_code == 200
        return len(r.json["shifts"]), len(seen)

    few, few_queries = listed(0)
    many, many_queries = listed(9)
    assert many >= few + 18
    assert many_queries <= few_queries + 2


def test_shift_list_totals_and_deposit(app, manager):
    fuels = {f["code"]: f["id"] for f in manager.get("/api/fuel-types").json["fuel_types"]}
    manager.post("/api/prices", json={"fuel_type_id": fuels["PETROL"], "price_per_litre": 3000})
    pump = next(p["id"] for p in manager.get("/api/pumps").json["pumps"] if p["fuel_code"] == "PETROL")
    today = _today(app)
    day, yesterday = today.isoformat(), (today - timedelta(days=1)).isoformat()
    shifts = manager.post("/api/shifts/generate", json={"start_date": yesterday, "end_date": day}).json["shifts"]
    sold, quiet = shifts[0]["id"], shifts[1]["id"]
    assert manager.post(f"/api/shifts/{sold}/start").status_code == 200
    manager.put(f"/api/shifts/{sold}/readings/{pump}", json={"opening_meter": 100, "closing_meter": 350})
    assert manager.post(f"/api/shifts/{sold}/deposit", json={"actual_amount": 740000}).status_code in (200, 201)

    listed = {s["id"]: s for s in manager.get(f"/api/shifts?start={yesterday}&end={day}").json["shifts"]}
    assert listed[sold]["expected_money"] == 750000                    # 250 L x 3,000
    assert listed[sold]["total_litres"] == 250
    assert listed[sold]["deposited"] == 740000 and listed[sold]["deposit_difference"] == -10000
    assert (listed[quiet]["expected_money"], listed[quiet]["total_litres"], listed[quiet]["deposited"]) == (0, 0, None)


def test_dashboard_does_not_query_once_per_warning(app, manager):
    from backend.services import alerts

    def raise_warnings(first, last):
        with app.app_context():
            for n in range(first, last):
                alerts.raise_alert(1, "MISSING_SHIFT", f"Missing shift {n}", "Test warning", dedupe_key=f"speed:{n}")
            db.session.commit()

    def queries():
        with counted(app) as seen:
            r = manager.get("/api/dashboard/manager")
        assert r.status_code == 200
        return r.json["alert_count"], len(seen)

    raise_warnings(0, 1)
    one, one_queries = queries()
    raise_warnings(1, 8)
    eight, eight_queries = queries()
    assert (one, eight) == (1, 8)
    assert eight_queries <= one_queries + 1


def test_a_restart_creates_only_the_missing_tables(tmp_path):
    class Local(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{(tmp_path / 'station.db').as_posix()}"

    app = create_app(Local)
    with app.app_context():
        db.session.execute(db.text("DROP TABLE rate_counters"))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
    again = create_app(Local)                                           # the next start
    with again.app_context():
        assert "rate_counters" in inspect(db.engine).get_table_names()
        assert login(again, "manager", "ChangeMe123!").get("/api/auth/me").status_code == 200
        db.session.remove()
        db.engine.dispose()
