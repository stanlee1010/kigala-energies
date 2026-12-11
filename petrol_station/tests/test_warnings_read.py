"""Warnings: "Mark all read" (POST /api/alerts/read-all) only stops warnings counting as new for that
manager at that station. Nothing is resolved: open warnings stay open and listed until fixed or
resolved with a note (security audit S-01: managers cannot quietly close cash or fuel warnings)."""
from backend.extensions import db
from backend.services import alerts

from .conftest import add_staff, login
from .test_owner_decisions import _last_use, _set_last_use


def _warn(app, first, last, station_id=1):
    with app.app_context():
        for n in range(first, last):
            alerts.raise_alert(station_id, "MISSING_SHIFT", f"Missing shift {n}", "Test warning", dedupe_key=f"read:{n}")
        db.session.commit()


def _new(client):
    return client.get("/api/counts").json["warnings"]["new"]


def test_mark_all_read_clears_new_but_keeps_warnings_open(app, manager):
    _warn(app, 0, 2)
    listed = manager.get("/api/alerts?resolved=0").json
    assert _new(manager) == listed["new_count"] == 2 and all(a["is_new"] for a in listed["alerts"])

    assert manager.post("/api/alerts/read-all").json["new_count"] == 0
    listed = manager.get("/api/alerts?resolved=0").json
    assert _new(manager) == listed["new_count"] == 0
    assert len(listed["alerts"]) == 2 and not any(a["is_new"] or a["is_resolved"] for a in listed["alerts"])

    _warn(app, 2, 3)                                                    # a later warning is new again
    listed = manager.get("/api/alerts?resolved=0").json
    assert _new(manager) == 1 and [a["title"] for a in listed["alerts"] if a["is_new"]] == ["Missing shift 2"]


def test_read_marks_belong_to_each_manager(app, manager):
    director = login(app, "director", "Director123!")
    main = director.get("/api/director/stations").json["stations"][0]
    director.post("/api/director/managers", json={"full_name": "Neema", "username": "neema", "password": "Temp@1234",
                                                  "station_ids": [main["id"]]})
    neema = login(app, "neema", "Temp@1234")
    _warn(app, 0, 3)
    manager.post("/api/alerts/read-all")
    manager.post("/api/alerts/read-all")                                # twice is fine
    assert (_new(manager), _new(neema)) == (0, 3)


def test_only_managers_mark_warnings_and_counts_need_a_login(app, manager):
    add_staff(app, manager, "Asha", "asha01")
    asha = login(app, "asha01", "Temp@1234")
    assert asha.post("/api/alerts/read-all").status_code == 403
    assert "warnings" not in asha.get("/api/counts").json               # staff: messages only
    from .conftest import browser_client
    assert browser_client(app).get("/api/counts").status_code == 401


def test_asking_for_the_counters_is_not_use(app, manager):
    _set_last_use(app, "manager", 20)
    before = _last_use(app, "manager")
    assert manager.get("/api/counts").status_code == 200
    assert _last_use(app, "manager") == before                          # the page asks on its own
