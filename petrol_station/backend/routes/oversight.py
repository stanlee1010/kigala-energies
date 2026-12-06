"""DIRECTOR OVERSIGHT (read-only): what managers did, across every location (security audit S-01).

Managers run the stations: they approve expenses, correct readings and refills, change prices and
resolve warnings. Without these views the director saw only profit totals, so a manager could hide
a cash or fuel loss. Here the director sees, for one location or all:
  * Things to check - self-approved expenses, money/stock warnings resolved by hand, and sensitive
    changes (prices, corrections, reopened shifts, voided expenses, settings, urgency, passwords)
  * Warnings - open and resolved, with who resolved them and their note
  * Audit log - every recorded action
Nothing here changes the stations' records. The director also:
  * gets "To check" items straight away above the check amount (services/director_checks.py) and
    marks them as checked here; sets the check amount;
  * checks that nobody changed the audit log behind the system's back (services/audit_chain.py).
"""
from datetime import datetime, time, timedelta

from flask import Blueprint, jsonify, request

from ..auth import current_user, director_required
from ..calculations import money
from ..extensions import db
from ..models import Alert, AuditLog, Expense, Station, User, utcnow
from ..services import alerts as alert_service
from ..services import audit, audit_chain, director_checks
from ..services.settings import set_setting
from .common import ApiError, body, date_field, decimal_field, get_or_404, limit_arg, optional_text

bp = Blueprint("oversight", __name__, url_prefix="/api/director")

# Warnings about money or fuel that a manager should not be able to close quietly.
MONEY_AND_STOCK_WARNINGS = ("DEPOSIT_DIFFERENCE", "STOCK_MISMATCH", "MISSING_STOCK_UPDATE", "REFILL_NOT_RECONCILED",
                            "METER_ERROR", "TANK_OVER_CAPACITY", "TANK_STOCK_NEGATIVE")
# Recorded actions that can move money or hide a loss: shown to the director under "Things to check".
SENSITIVE_ACTIONS = {
    "MANAGER CHANGED PRICE": "Fuel price changed",
    "MANAGER CORRECTED READING": "Pump reading corrected",
    "MANAGER CORRECTED REFILL": "Refill corrected",
    "MANAGER CORRECTED DEPOSIT": "Shift money corrected",
    "MANAGER RECONCILED STOCK": "Tank stock set by hand",
    "MANAGER REOPENED SHIFT": "Closed shift reopened",
    "MANAGER EDITED EXPENSE": "Expense changed",
    "MANAGER VOID EXPENSE": "Expense voided",
    "MANAGER CANCELLED EXPENSE": "Expense cancelled",
    "MANAGER CHANGED SETTINGS": "Settings changed (e.g. warning tolerances)",
    "WARNING URGENCY CHANGED": "Warning urgency changed",
    "MANAGER RESET PASSWORD": "Staff password reset",
    "2-STEP LOGIN TURNED OFF": "2-step login turned off",
    "MONEY TAKEN CANCELLED": "Salary deduction cancelled",
    "GOVERNMENT PAYMENT CANCELLED": "Government payment cancelled",
    "BLOCKED DEVICE": "Device blocked (security)",
}
SENSITIVE_PREFIXES = {"MANAGER STOCK ": "Stock adjusted by hand"}
MAX_DAYS = 366


def _stations():
    """The locations asked for (?station=<id> or all), including removed ones (their history stays)."""
    raw = request.args.get("station")
    q = Station.query.order_by(Station.id)
    if raw not in (None, "", "all"):
        station_id = request.args.get("station", type=int)
        if station_id is None:
            raise ApiError("Choose a location from the list")
        q = q.filter(Station.id == station_id)
    return {s.id: s.name for s in q}


def _window():
    """(from, to) in UTC from ?days= (default 30) or ?start=&end= dates."""
    start = date_field(request.args.get("start"), "Start", required=False)
    end = date_field(request.args.get("end"), "End", required=False)
    if start or end:
        until = datetime.combine(end, time.max) if end else utcnow()
        since = datetime.combine(start, time.min) if start else until - timedelta(days=30)
        return since, until
    days = max(1, min(request.args.get("days", 30, type=int) or 30, MAX_DAYS))
    return utcnow() - timedelta(days=days), utcnow()


def _limit(default=300, most=1000):
    return limit_arg(default, most)


def _names():
    return {u.id: (u.full_name, u.role) for u in User.query}


def _who(names, user_id):
    name, role = names.get(user_id, (None, None))
    return {"name": name or ("System" if user_id is None else f"User #{user_id}"), "role": role}


def _sensitive_label(action):
    if action in SENSITIVE_ACTIONS:
        return SENSITIVE_ACTIONS[action]
    for prefix, label in SENSITIVE_PREFIXES.items():
        if action.startswith(prefix):
            return label
    return None


@bp.get("/checks")
@director_required
def things_to_check():
    """Self-approved expenses, money/stock warnings resolved by hand and sensitive changes."""
    stations, (since, until) = _stations(), _window()
    ids = list(stations) or [0]
    names = _names()

    managers = {uid for uid, (_, role) in names.items() if role in ("MANAGER", "DIRECTOR")}
    expenses = (Expense.query.filter(Expense.station_id.in_(ids), Expense.created_at >= since,
                                     Expense.created_at <= until, Expense.approved_by == Expense.entered_by,
                                     Expense.entered_by.in_(managers or [0]))
                .order_by(Expense.created_at.desc()).limit(500).all())
    self_approved = [{
        "id": e.id, "station": stations.get(e.station_id), "date": e.expense_date, "recorded_at": e.created_at,
        "category": e.category.name if e.category else None, "description": e.description, "amount": e.amount,
        "status": e.status, "manager": _who(names, e.entered_by)["name"],
    } for e in expenses]

    resolved = (Alert.query.filter(Alert.station_id.in_(ids), Alert.is_resolved.is_(True),
                                   Alert.resolved_by.isnot(None), Alert.alert_type.in_(MONEY_AND_STOCK_WARNINGS),
                                   Alert.resolved_at >= since, Alert.resolved_at <= until)
                .order_by(Alert.resolved_at.desc()).limit(500).all())
    resolved_by_hand = [dict(a.to_dict(), station=stations.get(a.station_id),
                             resolved_by_name=_who(names, a.resolved_by)["name"]) for a in resolved]

    logs = (AuditLog.query.filter(AuditLog.station_id.in_(ids), AuditLog.created_at >= since,
                                  AuditLog.created_at <= until)
            .filter(db.or_(AuditLog.action.in_(list(SENSITIVE_ACTIONS)),
                           *[AuditLog.action.startswith(p) for p in SENSITIVE_PREFIXES]))
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(_limit(500, 2000)).all())
    changes = [dict(r.to_dict(), what=_sensitive_label(r.action), station=stations.get(r.station_id),
                    user=_who(names, r.user_id)["name"]) for r in logs]

    to_check = (Alert.query.filter(Alert.station_id.in_(ids), Alert.alert_type.in_(director_checks.DIRECTOR_KINDS),
                                   Alert.is_resolved.is_(False)).order_by(Alert.created_at.desc()).limit(500).all())
    first = min(stations) if stations else None
    return jsonify({
        "since": since, "until": until,
        "to_check": [dict(a.to_dict(), station=stations.get(a.station_id)) for a in to_check],
        "check_amount": director_checks.check_amount(first) if first else director_checks.DEFAULT_AMOUNT,
        "self_approved_expenses": self_approved,
        "self_approved_total": sum((e.amount for e in expenses if e.status == "APPROVED"), 0),
        "warnings_resolved_by_hand": resolved_by_hand,
        "sensitive_changes": changes,
        "locations": [{"id": s.id, "name": s.name} for s in Station.query.order_by(Station.id)],
    })


@bp.get("/to-check")
@director_required
def to_check_count():
    """How many "To check" items are open (the red counter in the director's menu)."""
    return jsonify({"count": director_checks.open_count([s.id for s in Station.query])})


@bp.post("/alerts/<int:alert_id>/checked")
@director_required
def mark_checked(alert_id):
    """The director has looked into a "To check" item (an optional note says what was found)."""
    me = current_user()
    alert = get_or_404(Alert, alert_id, None, "Item")
    if alert.alert_type not in director_checks.DIRECTOR_KINDS:
        raise ApiError("Only the director's own items are marked as checked here; the manager resolves "
                       "station warnings", 409)
    if alert.is_resolved:
        raise ApiError("This item is already marked as checked", 409)
    note = optional_text(body(), "note", 500) or "Checked by the director"
    alert_service.resolve(alert, me.id, note)
    audit.log(alert.station_id, me.id, "DIRECTOR CHECKED", "alerts", alert.id,
              {"is_resolved": False}, {"is_resolved": True}, reason=note)
    db.session.commit()
    return jsonify({"alert": alert.to_dict()})


@bp.put("/check-amount")
@director_required
def change_check_amount():
    """The amount from which the director is told straight away (every location)."""
    me = current_user()
    amount = money(decimal_field(body(), "amount", "Amount", minimum=0))
    for station in Station.query.order_by(Station.id):
        old, new = set_setting(station.id, director_checks.SETTING, str(amount), me.id)
        if money(old) != amount:
            audit.log(station.id, me.id, "DIRECTOR CHANGED CHECK AMOUNT", "system_settings", None,
                      {director_checks.SETTING: old}, {director_checks.SETTING: new})
    db.session.commit()
    return jsonify({"check_amount": amount})


@bp.get("/audit-check")
@director_required
def audit_check():
    """Check every sealed audit log entry still matches its fingerprint (seals new ones first)."""
    audit_chain.seal_new()
    return jsonify(audit_chain.verify())


@bp.get("/alerts")
@director_required
def all_alerts():
    """Warnings of every location: open (urgent first) or resolved (with who and the note)."""
    stations = _stations()
    resolved = request.args.get("resolved", "0") == "1"
    q = Alert.query.filter(Alert.station_id.in_(list(stations) or [0]), Alert.is_resolved.is_(resolved))
    if request.args.get("type"):
        q = q.filter(Alert.alert_type == request.args["type"].upper())
    rows = q.order_by((Alert.resolved_at if resolved else Alert.created_at).desc()).limit(_limit()).all()
    if not resolved:
        order = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
        rows.sort(key=lambda a: (order.get(a.severity, 9), -a.id))
    names = _names()
    return jsonify({"alerts": [dict(a.to_dict(), station=stations.get(a.station_id),
                                    resolved_by_name=_who(names, a.resolved_by)["name"] if a.resolved_by else None)
                               for a in rows]})


@bp.get("/audit")
@director_required
def all_audit():
    """The audit log of one or every location (who did what, when, old and new values, why)."""
    stations, (since, until) = _stations(), _window()
    q = AuditLog.query.filter(AuditLog.station_id.in_(list(stations) or [0]), AuditLog.created_at >= since,
                              AuditLog.created_at <= until)
    if request.args.get("search"):
        q = q.filter(AuditLog.action.ilike(f"%{request.args['search'][:80]}%"))
    if request.args.get("user_id"):
        q = q.filter(AuditLog.user_id == request.args.get("user_id", type=int))
    rows = q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(_limit()).all()
    names = _names()
    return jsonify({"logs": [dict(r.to_dict(), station=stations.get(r.station_id), user=_who(names, r.user_id)["name"],
                                  role=_who(names, r.user_id)["role"]) for r in rows]})
