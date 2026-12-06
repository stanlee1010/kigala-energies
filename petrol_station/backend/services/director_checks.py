"""Things the director is told about straight away (security review S-01; the owner's choice, Dec 2026).

A manager runs the station alone, so the director is notified (an urgent "To check" item on the
Oversight page and a red counter in the director's menu) when a manager:
  * records and approves their OWN expenses for, together on one day, at least the check amount
    (one large expense, or several smaller ones that add up to it), or
  * closes a cash or fuel warning by hand where the money involved is at least the check amount
    (a cash difference, or litres x the current selling price).
The check amount starts at TZS 200,000 (setting `director_check_amount`); only the director changes
it, and managers never see it, so they cannot keep just under it. These items belong to the
director: managers never see or close them (routes/alerts.py leaves out DIRECTOR_KINDS).
"""
import json
from decimal import Decimal

from sqlalchemy import func

from ..calculations import D, money
from ..extensions import db
from ..models import Alert, Expense
from . import alerts
from .settings import get_setting

KIND = "DIRECTOR_CHECK"
DIRECTOR_KINDS = (KIND,)
SETTING = "director_check_amount"
DEFAULT_AMOUNT = Decimal("200000")
# Warnings whose closing is checked, and where their amount is kept.
VALUED_WARNINGS = ("DEPOSIT_DIFFERENCE", "STOCK_MISMATCH", "REFILL_NOT_RECONCILED", "MISSING_STOCK_UPDATE")


def check_amount(station_id):
    return D(get_setting(station_id, SETTING), DEFAULT_AMOUNT)


def _currency(station_id):
    return get_setting(station_id, "currency") or "TZS"


def expense_saved(expense, user):
    """After a manager saved an expense: notify the director when the manager's own approved
    expenses of that day reach the check amount. Call before the commit."""
    if (user is None or user.role != "MANAGER" or expense.status != "APPROVED"
            or expense.entered_by != user.id or expense.approved_by != user.id):
        return None
    db.session.flush()
    day = expense.expense_date
    count, total = (db.session.query(func.count(Expense.id), func.coalesce(func.sum(Expense.amount), 0))
                    .filter(Expense.station_id == expense.station_id, Expense.expense_date == day,
                            Expense.status == "APPROVED", Expense.entered_by == user.id,
                            Expense.approved_by == user.id).one())
    total = money(total)
    if total < check_amount(expense.station_id):
        return None
    cur = _currency(expense.station_id)
    what = (f"'{expense.description}'" if count == 1
            else f"{count} expenses (the last: '{expense.description}')")
    return alerts.raise_alert(
        expense.station_id, KIND, f"Manager approved own expenses — {cur} {total:,.0f}",
        f"{user.full_name} recorded and approved {what} on {day:%d/%m/%Y}, {cur} {total:,.0f} in all. "
        "Nobody else checked them.",
        severity="CRITICAL", dedupe_key=f"{KIND}:EXPENSES:{user.id}:{day.isoformat()}",
        related_record_id=expense.id,
        details={"kind": "EXPENSES", "manager_id": user.id, "manager": user.full_name, "date": day,
                 "count": count, "total": total, "last_expense_id": expense.id})


def _warning_value(alert):
    """(money involved or None when it cannot be worked out, words for the director)."""
    details = json.loads(alert.details) if alert.details else {}
    cur = _currency(alert.station_id)
    if alert.alert_type == "DEPOSIT_DIFFERENCE":
        difference = D(details.get("difference"))
        if difference is None:
            return None, "money difference not recorded"
        return abs(money(difference)), f"money difference {cur} {difference:+,.0f}"
    amount = D(details.get("difference" if alert.alert_type == "STOCK_MISMATCH" else "quantity"))
    if amount is None:
        return None, "litres not recorded"
    amount = abs(amount)
    from .periods import current_price
    price = current_price(alert.station_id, alert.fuel_type_id) if alert.fuel_type_id else None
    if price is None or not price.price_per_litre:
        return None, f"{amount:,.0f} L (no selling price to value it)"
    value = money(amount * D(price.price_per_litre))
    return value, f"{amount:,.0f} L, worth about {cur} {value:,.0f}"


def warning_resolved(alert, user, note):
    """After a manager closed a cash or fuel warning by hand: notify the director when the money
    involved reaches the check amount (or cannot be worked out). Call before the commit."""
    if user is None or user.role != "MANAGER" or alert.alert_type not in VALUED_WARNINGS:
        return None
    value, words = _warning_value(alert)
    if value is not None and value < check_amount(alert.station_id):
        return None
    return alerts.raise_alert(
        alert.station_id, KIND, f"Manager closed a warning — {alert.title}"[:150],
        f"{user.full_name} closed \"{alert.title}\" ({words}) with the note: \"{note}\".",
        severity="CRITICAL", dedupe_key=f"{KIND}:WARNING:{alert.id}", shift_id=alert.shift_id,
        fuel_type_id=alert.fuel_type_id, related_record_id=alert.id,
        details={"kind": "WARNING", "warning_id": alert.id, "warning_type": alert.alert_type,
                 "manager_id": user.id, "manager": user.full_name, "value": value, "note": note})


def open_count(station_ids):
    """Open "To check" items of these locations (the director's menu counter)."""
    return (Alert.query.filter(Alert.station_id.in_(list(station_ids) or [0]), Alert.alert_type.in_(DIRECTOR_KINDS),
                               Alert.is_resolved.is_(False)).count())

