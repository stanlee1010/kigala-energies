"""Government payment deadlines: when to remind the manager, and the next deadline of a repeating payment.

A payment is reminded twice before its deadline and warned about after it:
  * first reminder  - `first_days` before the deadline: the payment is coming up, prepare the money
  * final reminder  - `final_days` before the deadline: the deadline is close, pay now
  * overdue         - from the day after the deadline until it is marked paid
"""
import calendar
from datetime import date, timedelta

REPEATS = ("NONE", "MONTHLY", "QUARTERLY", "YEARLY")
_MONTHS = {"MONTHLY": 1, "QUARTERLY": 3, "YEARLY": 12}

LATER, SOON, DEADLINE, OVERDUE = "LATER", "SOON", "DEADLINE", "OVERDUE"


def stage(due_date, today, first_days, final_days):
    """LATER (no reminder yet), SOON (first reminder), DEADLINE (final reminder) or OVERDUE."""
    days_left = (due_date - today).days
    if days_left < 0:
        return OVERDUE
    if days_left <= final_days:
        return DEADLINE
    if days_left <= first_days:
        return SOON
    return LATER


def reminder_dates(due_date, first_days, final_days):
    """(first reminder day, final reminder day)."""
    return due_date - timedelta(days=first_days), due_date - timedelta(days=final_days)


def next_deadline(due_date, repeat, day_of_month=None):
    """The deadline after `due_date` for a repeating payment (None if it does not repeat).

    `day_of_month` is the day the deadline normally falls on: a deadline on the 31st moves to the
    last day of shorter months (28/29 Feb, 30 Apr) and back to the 31st when the month has one.
    """
    months = _MONTHS.get(repeat)
    if not months:
        return None
    index = due_date.year * 12 + (due_date.month - 1) + months
    year, month = index // 12, index % 12 + 1
    wanted = day_of_month or due_date.day
    return date(year, month, min(wanted, calendar.monthrange(year, month)[1]))
