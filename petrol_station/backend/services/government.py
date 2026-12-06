"""Government payments: the manager is reminded before each deadline and warned when it has passed.

For every payment still DUE (checked by the monitor and right after each change):
  * first reminder  (GOVERNMENT_PAYMENT_DUE)      - from `first_reminder_days` before the deadline
  * final reminder  (GOVERNMENT_PAYMENT_DEADLINE) - from `final_reminder_days` before the deadline;
                                                    the first reminder is then cleared
  * overdue         (same warning, re-titled)     - from the day after the deadline
Both warnings clear by themselves once the payment is marked PAID or CANCELLED (or its deadline is
moved further away); the manager cannot just dismiss them.
"""
from datetime import timedelta

from ..calculations import money
from ..calculations.deadlines import DEADLINE, LATER, SOON, next_deadline, stage
from ..extensions import db
from ..models import Alert, GovernmentPayment
from . import alerts
from .clock import today_local
from .settings import get_setting

KIND_SOON = "GOVERNMENT_PAYMENT_DUE"
KIND_DEADLINE = "GOVERNMENT_PAYMENT_DEADLINE"
KINDS = (KIND_SOON, KIND_DEADLINE)


def _keys(payment):
    return f"GOV_PAYMENT_SOON:{payment.id}", f"GOV_PAYMENT_DEADLINE:{payment.id}"


def _amount_text(payment):
    if payment.amount is None:
        return "Amount not entered yet"
    return f"Amount: {get_setting(payment.station_id, 'currency')} {money(payment.amount):,.2f}"


def _what(payment):
    return f"{payment.name} ({payment.authority})" if payment.authority else payment.name


def _when(days_left):
    if days_left == 0:
        return "today"
    if days_left == 1:
        return "tomorrow"
    return f"in {days_left} days"


def check_payment(payment, today=None):
    """Raise, update or clear this payment's reminders for today (idempotent)."""
    station_id = payment.station_id
    soon_key, deadline_key = _keys(payment)
    if payment.status != "DUE":
        note = "Payment marked as paid" if payment.status == "PAID" else "Payment cancelled"
        alerts.resolve_by_key(station_id, soon_key, note)
        alerts.resolve_by_key(station_id, deadline_key, note)
        return LATER
    today = today or today_local(station_id)
    now = stage(payment.due_date, today, payment.first_reminder_days, payment.final_reminder_days)
    days_left = (payment.due_date - today).days
    deadline = f"{payment.due_date:%a %d/%m/%Y}"
    reference = f" Control number / reference: {payment.reference}." if payment.reference else ""
    details = {"payment_id": payment.id, "due_date": payment.due_date, "stage": now, "days_left": days_left}

    if now == LATER:
        alerts.resolve_by_key(station_id, soon_key, "Deadline moved further away")
        alerts.resolve_by_key(station_id, deadline_key, "Deadline moved further away")
    elif now == SOON:
        alerts.resolve_by_key(station_id, deadline_key, "Deadline moved further away")
        alerts.raise_alert(
            station_id, KIND_SOON, f"GOVERNMENT PAYMENT DUE SOON — {payment.name}"[:150],
            f"{_what(payment)} must be paid by {deadline} ({_when(days_left)}). {_amount_text(payment)}."
            f"{reference} Prepare the money and pay before the deadline.",
            dedupe_key=soon_key, related_record_id=payment.id, details=details)
    else:
        alerts.resolve_by_key(station_id, soon_key, "Final reminder sent")
        if now == DEADLINE:
            title = f"GOVERNMENT PAYMENT DEADLINE — {payment.name}"
            message = (f"The deadline for {_what(payment)} is {_when(days_left)}, {deadline}. "
                       f"{_amount_text(payment)}.{reference} Pay it now, then mark it as paid on the "
                       "Government Payments page.")
        else:
            late = -days_left
            title = f"GOVERNMENT PAYMENT OVERDUE — {payment.name}"
            message = (f"The deadline for {_what(payment)} was {deadline} ({late} day{'s' if late != 1 else ''} ago) "
                       f"and it is not marked as paid. {_amount_text(payment)}.{reference} "
                       "Pay it as soon as possible to avoid penalties.")
        alerts.raise_alert(station_id, KIND_DEADLINE, title[:150], message, dedupe_key=deadline_key,
                           related_record_id=payment.id, details=details)
    return now


def check_government_payments(station_id):
    today = today_local(station_id)
    for payment in GovernmentPayment.query.filter_by(station_id=station_id, status="DUE").all():
        check_payment(payment, today)
    # Warnings left open for a payment that was paid or cancelled meanwhile.
    for alert in Alert.query.filter(Alert.station_id == station_id, Alert.alert_type.in_(KINDS),
                                    Alert.is_resolved.is_(False)).all():
        payment = db.session.get(GovernmentPayment, alert.related_record_id) if alert.related_record_id else None
        if payment is None or payment.status != "DUE":
            alerts.resolve(alert, None, "Payment is no longer due")


def needs_attention(station_id):
    """Payments still DUE that are within their reminders or overdue (dashboard counter)."""
    today = today_local(station_id)
    # Reminders start at most 365 days before a deadline (routes/government.py), so later ones can wait.
    rows = GovernmentPayment.query.filter(GovernmentPayment.station_id == station_id,
                                          GovernmentPayment.status == "DUE",
                                          GovernmentPayment.due_date <= today + timedelta(days=366)).all()
    return sum(1 for p in rows if stage(p.due_date, today, p.first_reminder_days, p.final_reminder_days) != LATER)


def create_next(payment, user_id):
    """The next payment of a repeating one (same details, next deadline), or None."""
    due = next_deadline(payment.due_date, payment.repeat_every, payment.repeat_day)
    if due is None:
        return None
    following = GovernmentPayment(
        station_id=payment.station_id, name=payment.name, authority=payment.authority,
        reference=payment.reference, amount=payment.amount, due_date=due, repeat_every=payment.repeat_every,
        repeat_day=payment.repeat_day or payment.due_date.day,
        first_reminder_days=payment.first_reminder_days, final_reminder_days=payment.final_reminder_days,
        note=payment.note, status="DUE", previous_id=payment.id, created_by=user_id)
    db.session.add(following)
    db.session.flush()
    return following
