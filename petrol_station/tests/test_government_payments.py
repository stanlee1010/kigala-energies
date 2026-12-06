"""Government payments: a first and a final reminder before the deadline, overdue after it, until paid."""
from datetime import date, timedelta

from backend.calculations.deadlines import DEADLINE, LATER, OVERDUE, SOON, next_deadline, stage
from backend.extensions import db
from backend.services import government, monitor
from backend.services.clock import today_local

from .conftest import login


def _today(app):
    with app.app_context():
        return today_local(1)


def _add(manager, due, **extra):
    data = {"name": "EWURA levy", "authority": "EWURA", "amount": "450000", "due_date": due.isoformat()}
    data.update(extra)
    r = manager.post("/api/government-payments", json=data)
    assert r.status_code == 201, r.json
    return r.json["payment"]


def _reminders(manager):
    return [a for a in manager.get("/api/alerts?resolved=0").json["alerts"] if a["alert_type"].startswith("GOVERNMENT_")]


def test_stages_and_next_deadline():
    due = date(2026, 12, 20)
    assert stage(due, date(2026, 12, 12), 7, 2) == LATER
    assert stage(due, date(2026, 12, 13), 7, 2) == SOON          # 7 days before: first reminder
    assert stage(due, date(2026, 12, 18), 7, 2) == DEADLINE      # 2 days before: final reminder
    assert stage(due, date(2026, 12, 20), 7, 2) == DEADLINE      # the day itself
    assert stage(due, date(2026, 12, 21), 7, 2) == OVERDUE
    assert next_deadline(due, "NONE") is None
    assert next_deadline(due, "MONTHLY") == date(2027, 1, 20)
    assert next_deadline(due, "QUARTERLY") == date(2027, 3, 20)
    assert next_deadline(due, "YEARLY") == date(2027, 12, 20)
    # A deadline on the 31st: the last day of shorter months, and back to the 31st afterwards.
    assert next_deadline(date(2027, 1, 31), "MONTHLY", 31) == date(2027, 2, 28)
    assert next_deadline(date(2027, 2, 28), "MONTHLY", 31) == date(2027, 3, 31)
    assert next_deadline(date(2028, 1, 31), "MONTHLY", 31) == date(2028, 2, 29)
    assert next_deadline(date(2027, 11, 30), "QUARTERLY", 30) == date(2028, 2, 29)


def test_reminders_come_as_the_days_pass(app, manager, monkeypatch):
    """No reminder at first; the first reminder 7 days before; the final one 2 days before; then overdue."""
    start = _today(app)
    p = _add(manager, start + timedelta(days=10), name="VAT return", authority="TRA", reference="994120001234")
    assert p["stage"] == "LATER" and _reminders(manager) == []
    assert p["first_reminder_on"] == (start + timedelta(days=3)).isoformat()
    assert p["final_reminder_on"] == (start + timedelta(days=8)).isoformat()

    def day(n):
        monkeypatch.setattr(government, "today_local", lambda station_id: start + timedelta(days=n))
        with app.app_context():
            monitor.run_checks(1)          # what the background monitor does every few minutes
        return _reminders(manager)

    assert day(2) == []
    [first] = day(3)
    assert first["alert_type"] == "GOVERNMENT_PAYMENT_DUE" and first["severity"] == "WARNING"
    assert "VAT return" in first["title"] and "(TRA)" in first["message"] and "in 7 days" in first["message"]
    assert "TZS 450,000.00" in first["message"] and "994120001234" in first["message"]
    assert "in 6 days" in day(4)[0]["message"]                 # the same reminder, kept up to date

    [final] = day(8)
    assert final["alert_type"] == "GOVERNMENT_PAYMENT_DEADLINE" and final["severity"] == "CRITICAL"
    assert "DEADLINE" in final["title"] and "in 2 days" in final["message"]
    assert "tomorrow" in day(9)[0]["message"] and "today" in day(10)[0]["message"]

    [late] = day(13)
    assert late["id"] == final["id"] and "OVERDUE" in late["title"] and "3 days ago" in late["message"]
    resolved = manager.get("/api/alerts?resolved=1").json["alerts"]
    assert [a["resolution_note"] for a in resolved if a["id"] == first["id"]] == ["Final reminder sent"]


def test_paying_stops_the_reminders_and_a_repeating_payment_gets_its_next_deadline(app, manager):
    today = _today(app)
    p = _add(manager, today + timedelta(days=1), repeat_every="MONTHLY")
    assert [a["alert_type"] for a in _reminders(manager)] == ["GOVERNMENT_PAYMENT_DEADLINE"]
    assert manager.get("/api/dashboard/manager").json["pending"]["government_payments_due"] == 1

    future = manager.post(f"/api/government-payments/{p['id']}/pay", json={"paid_on": (today + timedelta(days=1)).isoformat()})
    assert future.status_code == 400
    r = manager.post(f"/api/government-payments/{p['id']}/pay", json={"payment_reference": "RCPT-77"})
    assert r.status_code == 200, r.json
    paid, following = r.json["payment"], r.json["next"]
    assert (paid["status"], paid["paid_amount"], paid["paid_on"]) == ("PAID", 450000, today.isoformat())
    assert paid["payment_reference"] == "RCPT-77" and paid["paid_by_name"]
    assert following["status"] == "DUE" and following["previous_id"] == p["id"] and following["amount"] == 450000
    assert following["due_date"] == next_deadline(today + timedelta(days=1), "MONTHLY").isoformat()
    assert _reminders(manager) == []                                     # next deadline is a month away
    notes = [a["resolution_note"] for a in manager.get("/api/alerts?resolved=1").json["alerts"]]
    assert "Payment marked as paid" in notes

    # A paid payment is locked; the lists show each where it belongs.
    assert manager.put(f"/api/government-payments/{p['id']}", json={"amount": "1"}).status_code == 409
    assert manager.post(f"/api/government-payments/{p['id']}/pay", json={}).status_code == 409
    assert [x["id"] for x in manager.get("/api/government-payments").json["payments"]] == [following["id"]]
    assert [x["id"] for x in manager.get("/api/government-payments?status=paid").json["payments"]] == [p["id"]]
    actions = [e["action"] for e in manager.get("/api/audit").json["logs"]]
    assert "GOVERNMENT PAYMENT PAID" in actions and actions.count("GOVERNMENT PAYMENT ADDED") == 2


def test_cancel_needs_a_reason_and_stops_the_reminders(app, manager):
    today = _today(app)
    p = _add(manager, today - timedelta(days=2), repeat_every="YEARLY")
    assert "OVERDUE" in _reminders(manager)[0]["title"]
    summary = manager.get("/api/government-payments").json["summary"]
    assert summary["overdue"] == 1 and summary["overdue_amount"] == 450000
    assert manager.post(f"/api/government-payments/{p['id']}/cancel", json={}).status_code == 400
    r = manager.post(f"/api/government-payments/{p['id']}/cancel", json={"reason": "Entered twice"})
    assert r.status_code == 200 and r.json["payment"]["status"] == "CANCELLED"
    assert _reminders(manager) == []
    assert manager.get("/api/government-payments").json["payments"] == []          # no next one for a cancelled payment
    assert manager.get("/api/government-payments?status=CANCELLED").json["payments"][0]["cancel_reason"] == "Entered twice"


def test_reminders_cannot_just_be_dismissed(app, manager):
    _add(manager, _today(app))
    [alert] = _reminders(manager)
    r = manager.post(f"/api/alerts/{alert['id']}/resolve", json={"note": "seen"})
    assert r.status_code == 409 and "Government Payments" in r.json["error"]


def test_moving_the_deadline_further_away_clears_the_reminder(app, manager):
    today = _today(app)
    p = _add(manager, today + timedelta(days=3))
    assert len(_reminders(manager)) == 1
    r = manager.put(f"/api/government-payments/{p['id']}", json={"due_date": (today + timedelta(days=40)).isoformat()})
    assert r.status_code == 200 and r.json["payment"]["stage"] == "LATER"
    assert _reminders(manager) == []
    log = next(e for e in manager.get("/api/audit").json["logs"] if e["action"] == "GOVERNMENT PAYMENT CHANGED")
    assert log["old_values"] == {"due_date": (today + timedelta(days=3)).isoformat()}


def test_bad_details_are_refused(app, manager):
    due = (_today(app) + timedelta(days=20)).isoformat()
    post = lambda **d: manager.post("/api/government-payments", json={"name": "Licence", "due_date": due, **d})
    assert post(name="").status_code == 400
    assert manager.post("/api/government-payments", json={"name": "Licence"}).status_code == 400        # no deadline
    assert post(amount="-5").status_code == 400
    assert post(amount="abc").status_code == 400
    assert post(repeat_every="WEEKLY").status_code == 400
    r = post(first_reminder_days="3", final_reminder_days="3")
    assert r.status_code == 400 and "final reminder" in r.json["error"]
    assert post(first_reminder_days="0").status_code == 400
    assert post(first_reminder_days="400").status_code == 400
    assert post(due_date="1999-01-01").status_code == 400
    # The amount may be unknown at first, but paying needs the amount paid.
    p = post(amount="").json["payment"]
    assert p["amount"] is None
    assert manager.post(f"/api/government-payments/{p['id']}/pay", json={}).status_code == 400
    assert manager.post(f"/api/government-payments/{p['id']}/pay", json={"paid_amount": "120000"}).json["payment"]["paid_amount"] == 120000


def test_staff_cannot_see_or_change_government_payments(app, manager):
    p = _add(manager, _today(app) + timedelta(days=30))
    manager.post("/api/users", json={"full_name": "Asha", "username": "asha01", "password": "Temp@1234"})
    asha = login(app, "asha01", "Temp@1234")
    assert asha.get("/api/government-payments").status_code == 403
    assert asha.post("/api/government-payments", json={"name": "x", "due_date": "2030-01-01"}).status_code == 403
    assert asha.post(f"/api/government-payments/{p['id']}/pay", json={}).status_code == 403


def test_a_reminder_left_open_for_a_payment_no_longer_due_is_cleared(app, manager):
    from backend.models import GovernmentPayment
    p = _add(manager, _today(app))
    with app.app_context():
        row = db.session.get(GovernmentPayment, p["id"])
        row.status = "PAID"                       # changed without going through the page
        db.session.commit()
        government.check_government_payments(1)
        db.session.commit()
    assert _reminders(manager) == []
