"""GOVERNMENT PAYMENTS: taxes, levies, licences and fees the station owes, with their deadlines (manager).

The manager is reminded twice before each deadline (first and final reminder, days chosen per
payment) and warned once it has passed, until the payment is marked paid (services/government.py).
A repeating payment (monthly, quarterly, yearly) creates the next one when it is paid. Payments
are never deleted: one that is no longer owed is cancelled with a reason.
"""
from datetime import date

from flask import Blueprint, jsonify, request

from ..auth import current_user, manager_required
from ..calculations import ZERO, D, money
from ..calculations.deadlines import REPEATS, reminder_dates, stage
from ..extensions import db
from ..models import GovernmentPayment, User, utcnow
from ..services import audit
from ..services.clock import today_local
from ..services.government import check_payment, create_next
from .common import ApiError, body, date_field, decimal_field, get_or_404, optional_text, require_text

bp = Blueprint("government", __name__, url_prefix="/api")

MAX_AMOUNT = D("1000000000000")      # a typing mistake guard (1 trillion)
MAX_REMINDER_DAYS = 365
TRACKED = ("name", "authority", "reference", "amount", "due_date", "repeat_every", "first_reminder_days",
           "final_reminder_days", "note")


def _days(data, key, label, default, minimum, maximum):
    raw = data.get(key)
    if raw in (None, ""):
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ApiError(f"{label} must be a whole number of days")
    if not minimum <= value <= maximum:
        raise ApiError(f"{label} must be between {minimum} and {maximum} days")
    return value


def _fields(data, station_id, current=None):
    """The payment's details from the form (the current values fill anything not sent)."""
    def given(key):
        return key in data or current is None

    out = {}
    out["name"] = require_text(data, "name", "Payment name", 100) if given("name") else current.name
    out["authority"] = optional_text(data, "authority", 120) if given("authority") else current.authority
    out["reference"] = optional_text(data, "reference", 80) if given("reference") else current.reference
    out["note"] = optional_text(data, "note", 255) if given("note") else current.note
    if given("amount"):
        amount = decimal_field(data, "amount", "Amount", required=False, minimum=ZERO)
        out["amount"] = money(amount) if amount is not None else None
        if amount is not None and amount > MAX_AMOUNT:
            raise ApiError("That amount is too large - please check it")
    else:
        out["amount"] = current.amount
    if given("due_date"):
        due = date_field(data.get("due_date"), "Deadline")
        today = today_local(station_id)
        if due < date(2000, 1, 1) or due.year > today.year + 10:
            raise ApiError("Please check the deadline date")
        out["due_date"] = due
    else:
        out["due_date"] = current.due_date
    repeat = str(data.get("repeat_every") or "NONE").strip().upper() if given("repeat_every") else current.repeat_every
    if repeat not in REPEATS:
        raise ApiError("Repeat must be one of: " + ", ".join(r.lower() for r in REPEATS))
    out["repeat_every"] = repeat
    out["first_reminder_days"] = _days(data, "first_reminder_days", "First reminder",
                                       current.first_reminder_days if current else 7, 1, MAX_REMINDER_DAYS)
    out["final_reminder_days"] = _days(data, "final_reminder_days", "Final reminder",
                                       current.final_reminder_days if current else 2, 0, MAX_REMINDER_DAYS)
    if out["final_reminder_days"] >= out["first_reminder_days"]:
        raise ApiError("The final reminder must come after the first one: give it fewer days before the deadline "
                       f"(first reminder {out['first_reminder_days']} days before)")
    return out


def payment_dict(p, today, names=None):
    names = names if names is not None else {}
    first_on, final_on = reminder_dates(p.due_date, p.first_reminder_days, p.final_reminder_days)
    data = p.to_dict()
    data.update(
        stage=stage(p.due_date, today, p.first_reminder_days, p.final_reminder_days) if p.status == "DUE" else p.status,
        days_left=(p.due_date - today).days,
        first_reminder_on=first_on, final_reminder_on=final_on,
        created_by_name=names.get(p.created_by), paid_by_name=names.get(p.paid_by),
        cancelled_by_name=names.get(p.cancelled_by),
    )
    return data


def _names(payments):
    ids = {i for p in payments for i in (p.created_by, p.paid_by, p.cancelled_by) if i}
    return {u.id: u.full_name for u in User.query.filter(User.id.in_(ids))} if ids else {}


def _due_payment(payment_id, me):
    payment = get_or_404(GovernmentPayment, payment_id, me.station_id, "Payment")
    if payment.status != "DUE":
        raise ApiError(f"This payment is already {payment.status.lower()} and can no longer be changed", 409)
    return payment


def _audit_values(p):
    return {k: getattr(p, k) for k in TRACKED}


@bp.get("/government-payments")
@manager_required
def list_payments():
    me = current_user()
    today = today_local(me.station_id)
    status = (request.args.get("status") or "DUE").upper()
    q = GovernmentPayment.query.filter_by(station_id=me.station_id)
    if status not in ("DUE", "PAID", "CANCELLED"):
        raise ApiError("Status must be due, paid or cancelled")
    q = q.filter_by(status=status)
    if status == "DUE":
        q = q.order_by(GovernmentPayment.due_date, GovernmentPayment.id)
    elif status == "PAID":
        q = q.order_by(GovernmentPayment.paid_on.desc(), GovernmentPayment.id.desc())
    else:
        q = q.order_by(GovernmentPayment.cancelled_at.desc(), GovernmentPayment.id.desc())
    rows = q.limit(500).all()
    names = _names(rows)
    payments = [payment_dict(p, today, names) for p in rows]

    due = [payment_dict(p, today) for p in GovernmentPayment.query.filter_by(station_id=me.station_id, status="DUE")]
    overdue = [p for p in due if p["stage"] == "OVERDUE"]
    summary = {
        "overdue": len(overdue),
        "overdue_amount": money(sum((D(p["amount"], ZERO) for p in overdue), ZERO)),
        "reminded": sum(1 for p in due if p["stage"] in ("SOON", "DEADLINE")),
        "due_count": len(due),
        "next": min((p for p in due if p["stage"] != "OVERDUE"), key=lambda p: p["due_date"], default=None),
    }
    return jsonify({"today": today, "status": status, "payments": payments, "summary": summary})


@bp.post("/government-payments")
@manager_required
def add_payment():
    me = current_user()
    fields = _fields(body(), me.station_id)
    payment = GovernmentPayment(station_id=me.station_id, status="DUE", created_by=me.id,
                                repeat_day=fields["due_date"].day, **fields)
    db.session.add(payment)
    db.session.flush()
    check_payment(payment)
    audit.log(me.station_id, me.id, "GOVERNMENT PAYMENT ADDED", "government_payments", payment.id, None,
              _audit_values(payment))
    db.session.commit()
    today = today_local(me.station_id)
    return jsonify({"payment": payment_dict(payment, today, _names([payment]))}), 201


@bp.put("/government-payments/<int:payment_id>")
@manager_required
def edit_payment(payment_id):
    me = current_user()
    payment = _due_payment(payment_id, me)
    fields = _fields(body(), me.station_id, payment)
    before = _audit_values(payment)
    if fields["due_date"] != payment.due_date:
        payment.repeat_day = fields["due_date"].day       # later deadlines follow the new day of the month
    for key, value in fields.items():
        setattr(payment, key, value)
    after = _audit_values(payment)
    changed = [k for k in TRACKED if before[k] != after[k]]
    check_payment(payment)
    if changed:
        audit.log(me.station_id, me.id, "GOVERNMENT PAYMENT CHANGED", "government_payments", payment.id,
                  {k: before[k] for k in changed}, {k: after[k] for k in changed})
    db.session.commit()
    today = today_local(me.station_id)
    return jsonify({"payment": payment_dict(payment, today, _names([payment]))})


@bp.post("/government-payments/<int:payment_id>/pay")
@manager_required
def mark_paid(payment_id):
    """Mark a payment as paid: its reminders stop, and a repeating payment gets its next deadline."""
    me = current_user()
    payment = _due_payment(payment_id, me)
    data = body()
    today = today_local(me.station_id)
    paid_on = date_field(data.get("paid_on"), "Date paid") if data.get("paid_on") else today
    if paid_on > today:
        raise ApiError("The date paid cannot be in the future")
    if paid_on < date(2000, 1, 1):
        raise ApiError("Please check the date paid")
    if data.get("paid_amount") in (None, "") and payment.amount:
        paid_amount = money(payment.amount)
    else:
        paid_amount = money(decimal_field(data, "paid_amount", "Amount paid", minimum=ZERO, allow_zero=False))
    if paid_amount > MAX_AMOUNT:
        raise ApiError("That amount is too large - please check it")
    payment.status, payment.paid_on, payment.paid_amount = "PAID", paid_on, paid_amount
    payment.payment_reference = optional_text(data, "payment_reference", 80)
    payment.paid_by, payment.paid_at = me.id, utcnow()
    check_payment(payment)
    audit.log(me.station_id, me.id, "GOVERNMENT PAYMENT PAID", "government_payments", payment.id,
              {"status": "DUE"},
              {"status": "PAID", "name": payment.name, "paid_on": paid_on, "paid_amount": paid_amount,
               "payment_reference": payment.payment_reference})
    following = create_next(payment, me.id)
    if following is not None:
        check_payment(following, today)
        audit.log(me.station_id, me.id, "GOVERNMENT PAYMENT ADDED", "government_payments", following.id, None,
                  _audit_values(following), reason=f"Repeats {payment.repeat_every.lower()}: next deadline")
    db.session.commit()
    names = _names([payment] + ([following] if following else []))
    return jsonify({"payment": payment_dict(payment, today, names),
                    "next": payment_dict(following, today, names) if following else None})


@bp.post("/government-payments/<int:payment_id>/cancel")
@manager_required
def cancel_payment(payment_id):
    """No longer owed (entered by mistake, waived): its reminders stop; it stays in the list as cancelled."""
    me = current_user()
    payment = _due_payment(payment_id, me)
    reason = require_text(body(), "reason", "Reason")
    payment.status, payment.cancel_reason = "CANCELLED", reason
    payment.cancelled_by, payment.cancelled_at = me.id, utcnow()
    check_payment(payment)
    audit.log(me.station_id, me.id, "GOVERNMENT PAYMENT CANCELLED", "government_payments", payment.id,
              {"status": "DUE", "name": payment.name}, {"status": "CANCELLED"}, reason=reason)
    db.session.commit()
    today = today_local(me.station_id)
    return jsonify({"payment": payment_dict(payment, today, _names([payment]))})
