"""One request per page (GET /api/batch, backend/routes/batch.py): every part is answered exactly as
if it had been asked for on its own - same login check, permissions, rate limits and idle log-out -
and nothing is kept, so the figures are always fresh."""
from urllib.parse import quote

from .conftest import add_staff, browser_client, login
from .test_owner_decisions import _last_use, _set_last_use


def batch(client, *addresses):
    r = client.get("/api/batch?" + "&".join("p=" + quote(a, safe="") for a in addresses))
    assert r.status_code == 200, r.json
    return [(part["status"], part["body"]) for part in r.json["results"]]


def test_each_part_is_the_same_as_asking_alone(app, manager):
    addresses = ["/api/auth/me", "/api/settings", "/api/counts", "/api/alerts?resolved=0"]
    alone = [manager.get(a) for a in addresses]
    together = batch(manager, *addresses)
    assert together == [(r.status_code, r.json) for r in alone]
    r = manager.get("/api/batch?p=/api/auth/me")
    assert r.headers["Cache-Control"] == "no-store"                      # never kept: always fresh


def test_the_figures_are_fresh_every_time(app, manager):
    add_staff(app, manager, "Asha", "asha01")
    [(_, before)] = batch(manager, "/api/users")
    add_staff(app, manager, "Baraka", "baraka01")
    [(_, after)] = batch(manager, "/api/users")
    assert len(after["users"]) == len(before["users"]) + 1


def test_only_someone_logged_in_can_ask(app):
    r = browser_client(app).get("/api/batch?p=/api/auth/me&p=/api/settings")
    assert r.status_code == 401 and r.json == {"error": "Please log in"}    # the page then shows the login


def test_a_temporary_password_still_opens_its_start_up_info(app):
    newcomer = login(app, "manager", "ChangeMe123!", first_login=True)
    (me, _), (settings, _), (clock, _), (users, refused) = batch(
        newcomer, "/api/auth/me", "/api/settings", "/api/time", "/api/users")
    assert (me, settings, clock) == (200, 200, 200)
    assert users == 403 and refused["must_change_password"] is True       # as when asked alone


def test_each_part_keeps_its_own_permissions(app, manager):
    add_staff(app, manager, "Asha", "asha01")
    asha = login(app, "asha01", "Temp@1234")
    (me, mine), (users, _), (salaries, _) = batch(asha, "/api/auth/me", "/api/users", "/api/salaries")
    assert me == 200 and mine["user"]["username"] == "asha01"
    assert users == 403 and salaries == 403                              # manager-only, as when asked alone


def test_only_this_sites_data_can_be_asked_for_together(app, manager):
    refused = batch(manager, "/healthz", "/api/batch?p=/api/auth/me", "https://evil.example/api/auth/me",
                    "//evil.example/api/x", "/api/nothing-here")
    assert [status for status, _ in refused] == [400, 400, 400, 400, 404]
    assert manager.get("/api/batch").status_code == 400                  # nothing asked for
    assert manager.get("/api/batch?" + "&".join(["p=/api/auth/me"] * 13)).status_code == 400   # at most 12


def test_files_are_asked_for_on_their_own(app, manager):
    [(status, body)] = batch(manager, "/api/reports/fuel_sales?format=xlsx")
    assert status == 400 and "on its own" in body["error"]


def test_every_part_counts_towards_the_rate_limit(app, manager):
    app.config["API_RATE_LIMIT"] = 5
    parts = batch(manager, *["/api/auth/me"] * 6)
    # The limit of 5: the login, the batch itself and 3 parts.
    assert [status for status, _ in parts] == [200, 200, 200, 429, 429, 429]
    assert manager.get("/api/batch?p=/api/auth/me").status_code == 429   # and the whole request waits now


def test_idle_log_out_still_happens(app, manager):
    _set_last_use(app, "manager", 31)
    r = manager.get("/api/batch?p=/api/alerts&p=/api/settings")
    assert r.status_code == 401 and r.json["idle"] is True                # the login page explains why
    assert manager.get("/api/auth/me").status_code == 401                # the session has ended


def test_only_the_parts_that_are_use_count_as_use(app, manager):
    _set_last_use(app, "manager", 20)
    before = _last_use(app, "manager")
    batch(manager, "/api/counts", "/api/time")                            # the menu counters and the clock
    assert _last_use(app, "manager") == before
    batch(manager, "/api/counts", "/api/alerts")                          # a page being opened
    assert _last_use(app, "manager") > before


def test_the_session_stays_valid_after_a_batch(app, manager):
    batch(manager, "/api/auth/me", "/api/settings", "/api/time")
    assert manager.get("/api/auth/me").status_code == 200
