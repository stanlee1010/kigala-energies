"""Saves a phone may keep offline and send again carry an Idempotency-Key (App.api outbox in
js/app.js), and the server applies each one once (app.py::apply_each_save_once). The key is used
only on those saves and only for a signed-in person, and it is kept per person: a key someone makes
up can neither fill the database nor touch another person's saves."""
import re
import uuid
from pathlib import Path

from backend.app import SAVED_ONCE, save_once_key
from backend.extensions import db
from backend.models import ProcessedRequest

from .conftest import browser_client
from .test_expense_sheet import _open_shift


def _key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def _kept(app):
    with app.app_context():
        return sorted(r.key for r in ProcessedRequest.query.all())


def test_keys_from_people_not_signed_in_are_never_kept(app):
    stranger = browser_client(app)
    for name in ("nobody", "manager"):                     # made-up and real usernames alike
        r = stranger.post("/api/auth/login", json={"username": name, "password": "wrong"}, headers=_key())
        assert r.status_code == 401
    assert stranger.put("/api/staff/expenses", json={"lines": []}, headers=_key()).status_code == 401
    assert _kept(app) == []


def test_keys_are_used_only_on_saves_a_phone_may_send_again(app, manager):
    key = _key()
    assert manager.post("/api/checks", headers=key).status_code == 200
    assert manager.post("/api/checks", headers=key).json.get("already_saved") is None
    assert _kept(app) == []


def test_a_save_sent_again_is_applied_once_and_kept_for_its_sender(app, manager):
    asha, sid = _open_shift(app, manager)
    key = _key()
    sheet = {"lines": [{"name": "Umeme", "amount": "1000"}]}
    assert asha.put(f"/api/shifts/{sid}/expenses", json=sheet, headers=key).json["added"] == 1
    again = asha.put(f"/api/shifts/{sid}/expenses", json=sheet, headers=key)
    assert again.status_code == 200 and again.json["already_saved"] is True
    asha_id = asha.first_login_user["id"]
    assert _kept(app) == [save_once_key(asha_id, key["Idempotency-Key"])]
    assert _kept(app)[0].startswith(f"{asha_id}:") and len(_kept(app)[0]) <= 64


def test_one_persons_key_never_blocks_another_persons_save(app, manager):
    asha, sid = _open_shift(app, manager)
    key = _key()
    assert asha.put(f"/api/shifts/{sid}/expenses", json={"lines": [{"name": "Umeme", "amount": "1000"}]},
                    headers=key).json["added"] == 1
    # The manager's own line on the same shift, with the same key: applied, not "already saved".
    r = manager.put(f"/api/shifts/{sid}/expenses", headers=key, json={"lines": [{"name": "Maji", "amount": "500"}]})
    assert r.status_code == 200 and r.json.get("already_saved") is None and r.json["added"] == 1
    items = asha.get(f"/api/shifts/{sid}").json["shift"]["money"]["expense_items"]
    assert sorted(e["category"] for e in items) == ["Maji", "Umeme"]
    assert len(_kept(app)) == 2


def test_keys_kept_before_the_update_still_stop_a_save_sent_again(app, manager):
    asha, sid = _open_shift(app, manager)
    key = _key()
    with app.app_context():                                # as the server kept them before Dec 2026
        db.session.add(ProcessedRequest(key=key["Idempotency-Key"], created_at=1_796_000_000))
        db.session.commit()
    sheet = {"lines": [{"name": "Umeme", "amount": "1000"}]}
    assert asha.put(f"/api/shifts/{sid}/expenses", json=sheet, headers=key).json["already_saved"] is True
    assert asha.put(f"/api/shifts/{sid}/expenses", json=sheet, headers=_key()).json["added"] == 1


def test_the_saves_kept_offline_by_the_browser_are_the_saves_applied_once(app):
    """QUEUEABLE in js/app.js (PUTs kept offline, each with a key) and SAVED_ONCE in app.py must list
    the same saves: a save missing from SAVED_ONCE would be applied again when its reply is lost."""
    js = (Path(__file__).resolve().parents[1] / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    block = re.search(r"const QUEUEABLE = \[(.*?)\];", js, re.S).group(1)
    patterns = [re.compile(p.replace(r"\/", "/")) for p in re.findall(r"/(\^.*?\$)/", block)]
    assert len(patterns) == len(SAVED_ONCE)
    queued = {rule.endpoint for rule in app.url_map.iter_rules() if "PUT" in rule.methods
              and any(p.match(re.sub(r"<int:\w+>", "7", rule.rule)) for p in patterns)}
    assert queued == SAVED_ONCE
