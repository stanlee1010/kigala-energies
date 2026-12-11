"""Warnings and audit log (manager)."""
from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError

from ..auth import current_user, manager_required
from ..extensions import db
from ..models import Alert, AuditLog, User, WarningsRead
from ..services import alerts, audit, director_checks
from ..services.director_checks import DIRECTOR_KINDS
from .common import ApiError, body, date_field, get_or_404, limit_arg, optional_text

bp = Blueprint("alerts", __name__, url_prefix="/api")

SEVERITY_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}


def _read_upto(me):
    """Warnings up to this id are read by this manager at the station worked on now."""
    row = db.session.get(WarningsRead, (me.id, me.station_id))
    return row.upto_id if row else 0


def new_warnings(me):
    """(how many, any urgent) open warnings this manager has not read yet: the menu counter."""
    rows = (db.session.query(Alert.severity, db.func.count(Alert.id))
            .filter(Alert.station_id == me.station_id, Alert.is_resolved.is_(False),
                    Alert.alert_type.not_in(DIRECTOR_KINDS), Alert.id > _read_upto(me))
            .group_by(Alert.severity).all())
    return sum(n for _, n in rows), any(sev == "CRITICAL" for sev, _ in rows)


@bp.get("/alerts")
@manager_required
def list_alerts():
    me = current_user()
    # Items for the director (a manager's own expenses, warnings a manager closed) are not the manager's.
    q = Alert.query.filter_by(station_id=me.station_id).filter(Alert.alert_type.not_in(DIRECTOR_KINDS))
    resolved = request.args.get("resolved", "0")
    if resolved in ("0", "1"):
        q = q.filter_by(is_resolved=resolved == "1")
    if request.args.get("type"):
        q = q.filter_by(alert_type=request.args["type"].upper())
    rows = q.order_by(Alert.created_at.desc()).limit(300).all()
    if resolved == "0":
        rows.sort(key=lambda a: (SEVERITY_ORDER.get(a.severity, 9), -a.id))
    names = {u.id: u.full_name for u in User.query}
    counts = dict(db.session.query(Alert.alert_type, db.func.count(Alert.id))
                  .filter_by(station_id=me.station_id, is_resolved=False)
                  .filter(Alert.alert_type.not_in(DIRECTOR_KINDS)).group_by(Alert.alert_type).all())
    upto = _read_upto(me)
    listed = [dict(a.to_dict(), resolved_by_name=names.get(a.resolved_by), is_new=not a.is_resolved and a.id > upto)
              for a in rows]
    new, urgent = new_warnings(me)
    return jsonify({"alerts": listed, "open_counts": counts, "new_count": new, "new_urgent": urgent})


@bp.post("/alerts/read-all")
@manager_required
def read_all_warnings():
    """"Mark all read": every warning at this station so far is no longer new for this manager.
    Nothing is resolved: open warnings stay open (and listed) until fixed or resolved with a note."""
    me = current_user()
    top = db.session.query(db.func.max(Alert.id)).filter(Alert.station_id == me.station_id).scalar() or 0
    for _ in range(2):                    # two tabs at once: the second one finds the row the first added
        row = db.session.get(WarningsRead, (me.id, me.station_id))
        if row is None:
            row = WarningsRead(user_id=me.id, station_id=me.station_id, upto_id=0)
            db.session.add(row)
        row.upto_id = max(row.upto_id or 0, top)
        try:
            db.session.commit()
            break
        except IntegrityError:
            db.session.rollback()
    return jsonify({"ok": True, "new_count": 0})


@bp.get("/alerts/urgency")
@manager_required
def get_urgency():
    """Which kinds of warning are urgent at this station (Settings page)."""
    me = current_user()
    chosen = alerts.urgent_choices(me.station_id)
    return jsonify({"kinds": [{"type": kind, "name": name, "about": about, "usual": usual,
                               "urgent": chosen[kind], "always": kind in alerts.ALWAYS_URGENT}
                              for kind, name, about, usual in alerts.WARNING_KINDS]})


@bp.put("/alerts/urgency")
@manager_required
def set_urgency():
    """Save which warnings are urgent; warnings already open change too."""
    import json
    from ..services.settings import set_setting
    me = current_user()
    wanted = body().get("urgent")
    if not isinstance(wanted, dict):
        raise ApiError("Send the choices as {warning type: true/false}")
    known = {kind for kind, *_ in alerts.WARNING_KINDS}
    unknown = sorted(set(wanted) - known)
    if unknown:
        raise ApiError(f"Unknown warning type: {', '.join(unknown)}")
    before = alerts.urgent_choices(me.station_id)
    after = {kind: kind in alerts.ALWAYS_URGENT or bool(wanted.get(kind, before[kind])) for kind in before}
    set_setting(me.station_id, "urgent_warnings", json.dumps(after, sort_keys=True), me.id)
    changed = {kind: after[kind] for kind in after if after[kind] != before[kind]}
    for kind, urgent in changed.items():
        Alert.query.filter_by(station_id=me.station_id, alert_type=kind, is_resolved=False).update(
            {"severity": "CRITICAL" if urgent else "WARNING"}, synchronize_session=False)
    if changed:
        audit.log(me.station_id, me.id, "WARNING URGENCY CHANGED", "system_settings", None,
                  {k: before[k] for k in changed}, changed)
    db.session.commit()
    return get_urgency()


@bp.post("/alerts/<int:alert_id>/resolve")
@manager_required
def resolve_alert(alert_id):
    me = current_user()
    alert = get_or_404(Alert, alert_id, me.station_id, "Alert")
    if alert.alert_type in DIRECTOR_KINDS:
        raise ApiError("Alert not found", 404)                 # the director's item: not the manager's to close
    if alert.is_resolved:
        raise ApiError("This warning is already resolved", 409)
    if alert.alert_type in ("FUEL_PRICE_UPDATE_REQUIRED",):
        raise ApiError("Complete the fuel price review to clear this warning", 409)
    if alert.alert_type in ("GOVERNMENT_PAYMENT_DUE", "GOVERNMENT_PAYMENT_DEADLINE"):
        raise ApiError("Mark the payment as paid (or cancel it) on the Government Payments page to clear this "
                       "reminder", 409)
    note = optional_text(body(), "note", 500)
    if not note:
        raise ApiError("Please describe how the issue was resolved")
    alerts.resolve(alert, me.id, note)
    audit.log(me.station_id, me.id, "MANAGER RESOLVED WARNING", "alerts", alert.id,
              {"is_resolved": False}, {"is_resolved": True}, reason=note)
    director_checks.warning_resolved(alert, me, note)
    db.session.commit()
    return jsonify({"alert": alert.to_dict()})


@bp.get("/audit")
@manager_required
def audit_log():
    me = current_user()
    q = AuditLog.query.filter_by(station_id=me.station_id)
    if request.args.get("user_id"):
        q = q.filter_by(user_id=int(request.args["user_id"]))
    if request.args.get("table"):
        q = q.filter_by(table_name=request.args["table"])
    if request.args.get("search"):
        q = q.filter(AuditLog.action.ilike(f"%{request.args['search']}%"))
    start = date_field(request.args.get("start"), "Start", required=False)
    end = date_field(request.args.get("end"), "End", required=False)
    if start:
        q = q.filter(AuditLog.created_at >= start)
    if end:
        from datetime import timedelta
        q = q.filter(AuditLog.created_at < end + timedelta(days=1))
    limit = limit_arg(200, 1000)
    rows = q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).all()
    names = {u.id: u.full_name for u in User.query}
    return jsonify({"logs": [dict(r.to_dict(), user=names.get(r.user_id, "System")) for r in rows]})
