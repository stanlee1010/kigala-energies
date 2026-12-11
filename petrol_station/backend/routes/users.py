"""STAFF MANAGEMENT (manager only).

A manager creates and manages STAFF at the stations they run and chooses each
worker's location. Managers themselves are added or removed by the director
(see routes/director.py).

Staff sign-in details are made here, never typed by the manager (services/accounts.py):
first.last@<STAFF_EMAIL_DOMAIN> and a temporary password, returned ONCE so the manager can
hand them over. The password is stored only as a hash; the person changes it at first login.
"""
from flask import Blueprint, jsonify

from ..auth import current_user, manager_required
from ..auth.routes import forget_failures
from ..extensions import db
from ..models import AuditLog, Shift, ShiftDefinition, ShiftStaff, Station, User
from ..services import accounts, audit, roster
from ..services.clock import today_local
from ..services.stations import accessible_station_ids
from .common import ApiError, body, get_or_404, limit_arg, optional_email, optional_phone, optional_text, require_text, validate_password

bp = Blueprint("users", __name__, url_prefix="/api/users")

OLD_PAGE = "The Staff page was updated: sign-in details are now made for you. Please reload the page."


def _refuse_typed_details(data):
    """A Staff page saved before this change still sends a typed username/password: refuse it, so a
    manager never ends up with an account whose password nobody was shown."""
    if "username" in data or "password" in data:
        raise ApiError(OLD_PAGE, 409)


def give_sign_in(user):
    """A new temporary password and, for an older typed username, the first.last@domain name.
    Ends the person's sessions (they change with the password). Returns the details to show once."""
    old = user.username
    if not accounts.is_sign_in_name(old):
        user.username = accounts.sign_in_name(user.full_name)
    password = accounts.temporary_password()
    user.set_password(validate_password(password, username=user.username))
    user.must_change_password = True
    user.failed_login_count = 0
    user.locked_until = None
    forget_failures(old)
    forget_failures(user.username)
    return {"username": user.username, "password": password}


def _user_row(user, today, types, stations):
    upcoming = (db.session.query(Shift)
                .join(ShiftStaff, ShiftStaff.shift_id == Shift.id)
                .filter(ShiftStaff.user_id == user.id, Shift.shift_date >= today, Shift.status != "CANCELLED")
                .order_by(Shift.shift_date, Shift.sequence).first())
    data = user.to_dict()
    data["assigned_shift"] = upcoming.label if upcoming else None
    data["assigned_shift_type"] = upcoming.shift_type if upcoming else None
    data["regular_shift"] = types.get(user.default_shift_definition_id)
    data["station_name"] = stations.get(user.station_id)
    data["old_sign_in"] = user.role == "STAFF" and not accounts.is_sign_in_name(user.username)
    return data


def _station_for(me, raw):
    """The location chosen for a worker: one of the manager's stations (default: the current one)."""
    station_id = int(raw) if raw not in (None, "", 0, "0") else me.station_id
    if station_id not in accessible_station_ids(me):
        raise ApiError("You can only add workers to the stations you manage", 403)
    station = db.session.get(Station, station_id)
    if station is None or not station.is_active:
        raise ApiError("That station is not active")
    return station


def _staff_member(me, user_id):
    """A staff member at one of this manager's stations (managers/directors are handled by the director)."""
    user = db.session.get(User, user_id)
    if user is None or user.station_id not in accessible_station_ids(me):
        raise ApiError("User not found", 404)
    if user.role != "STAFF" and user.id != me.id:
        raise ApiError("Managers are added and changed by the director", 403)
    return user


def _set_regular_shift(user, data):
    """Apply an optional shift_type_id (from the worker's own station); returns True if it changed."""
    if "shift_type_id" not in data:
        return False
    raw = data.get("shift_type_id")
    new_id = None
    if raw not in (None, "", 0, "0"):
        definition = get_or_404(ShiftDefinition, int(raw), user.station_id, "Shift type")
        if not definition.is_active:
            raise ApiError("That shift type is switched off")
        new_id = definition.id
    changed = new_id != user.default_shift_definition_id
    user.default_shift_definition_id = new_id
    return changed


@bp.get("")
@manager_required
def list_users():
    """Staff at every station this manager runs (plus the manager), with each person's location."""
    me = current_user()
    ids = accessible_station_ids(me)
    today = today_local(me.station_id)
    stations = {s.id: s.name for s in Station.query.filter(Station.id.in_(ids))}
    users = (User.query.filter(User.station_id.in_(ids), db.or_(User.role == "STAFF", User.id == me.id))
             .order_by(User.role.desc(), User.full_name).all())
    types = {d.id: d.name for d in ShiftDefinition.query.filter(ShiftDefinition.station_id.in_(ids))}
    return jsonify({"users": [_user_row(u, today, types, stations) for u in users],
                    "stations": [{"id": sid, "name": name} for sid, name in stations.items()],
                    "current_station_id": me.station_id, "sign_in_domain": accounts.domain()})


@bp.post("")
@manager_required
def create_user():
    me = current_user()
    data = body()
    _refuse_typed_details(data)
    if str(data.get("role") or "STAFF").upper() != "STAFF":
        raise ApiError("Managers are added by the director", 403)
    station = _station_for(me, data.get("station_id"))
    full_name = require_text(data, "full_name", "Full name")
    user = User(
        station_id=station.id, username=accounts.sign_in_name(full_name), full_name=full_name,
        phone=optional_phone(data), email=optional_email(data), role="STAFF",
        is_active=(data.get("status", "ACTIVE") != "DISABLED"), must_change_password=True, created_by=me.id,
        password_hash="-",
    )
    sign_in = give_sign_in(user)
    db.session.add(user)
    db.session.flush()
    if _set_regular_shift(user, data):
        roster.sync_user(user)
    audit.log(station.id, me.id, "MANAGER CREATED STAFF", "users", user.id,
              new=dict(audit.snapshot(user), station=station.name))
    reply = {"user": user.to_dict(), "sign_in": sign_in}       # built before the commit (invariant 11)
    db.session.commit()
    return jsonify(reply), 201


@bp.post("/new-sign-ins")
@manager_required
def new_sign_ins():
    """Every active staff member at this manager's stations who still signs in with an older typed
    username gets first.last@domain and a new temporary password (shown once, to hand over)."""
    me = current_user()
    ids = accessible_station_ids(me)
    stations = {s.id: s.name for s in Station.query.filter(Station.id.in_(ids))}
    people = (User.query.filter(User.station_id.in_(ids), User.role == "STAFF", User.is_active.is_(True))
              .order_by(User.station_id, User.full_name).all())
    given = []
    for user in people:
        if accounts.is_sign_in_name(user.username):
            continue
        old = user.username
        details = give_sign_in(user)
        audit.log(user.station_id, me.id, "MANAGER GAVE NEW SIGN-IN", "users", user.id,
                  {"username": old}, {"username": user.username})
        given.append(dict(details, id=user.id, full_name=user.full_name, station_name=stations.get(user.station_id)))
    db.session.commit()
    return jsonify({"sign_ins": given})


@bp.put("/<int:user_id>")
@manager_required
def update_user(user_id):
    me = current_user()
    user = _staff_member(me, user_id)
    data = body()
    before = audit.snapshot(user)
    if "full_name" in data:
        user.full_name = require_text(data, "full_name", "Full name")
    if "phone" in data:
        user.phone = optional_phone(data)
    if "email" in data:
        user.email = optional_email(data)
    if data.get("station_id") not in (None, "") and user.role == "STAFF":
        station = _station_for(me, data.get("station_id"))
        if station.id != user.station_id:
            # Moving to another location: off the old station's upcoming roster shifts first.
            user.default_shift_definition_id = None
            roster.sync_user(user)
            user.station_id = station.id
            # A regular shift chosen from the OLD station's shift types no longer applies.
            chosen = data.get("shift_type_id")
            if chosen not in (None, "", 0, "0") and not ShiftDefinition.query.filter_by(
                    id=int(chosen), station_id=station.id).first():
                data.pop("shift_type_id")
    if _set_regular_shift(user, data):
        roster.sync_user(user)
    old, new = audit.changed_fields(before, audit.snapshot(user))
    if new:
        audit.log(user.station_id, me.id, "MANAGER EDITED STAFF", "users", user.id, old, new)
    db.session.commit()
    return jsonify({"user": user.to_dict()})


@bp.post("/<int:user_id>/disable")
@manager_required
def disable_user(user_id):
    me = current_user()
    user = _staff_member(me, user_id)
    if user.id == me.id:
        raise ApiError("You cannot disable your own account")
    user.is_active = False
    roster.sync_user(user)  # taken off upcoming roster shifts
    audit.log(user.station_id, me.id, "MANAGER DISABLED USER", "users", user.id,
              {"is_active": True}, {"is_active": False}, reason=optional_text(body(), "reason"))
    db.session.commit()
    return jsonify({"user": user.to_dict()})


@bp.post("/<int:user_id>/enable")
@manager_required
def enable_user(user_id):
    me = current_user()
    user = _staff_member(me, user_id)
    user.is_active = True
    roster.sync_user(user)
    audit.log(user.station_id, me.id, "MANAGER ENABLED USER", "users", user.id, {"is_active": False}, {"is_active": True})
    db.session.commit()
    return jsonify({"user": user.to_dict()})


@bp.post("/<int:user_id>/reset-password")
@manager_required
def reset_password(user_id):
    me = current_user()
    user = _staff_member(me, user_id)
    if user.id == me.id:
        # Your own password changes on Change password, which asks for the current one first.
        raise ApiError("Use Change password for your own account (it asks for your current password)", 403)
    _refuse_typed_details(body())
    old = user.username
    sign_in = give_sign_in(user)
    audit.log(user.station_id, me.id, "MANAGER RESET PASSWORD", "users", user.id,
              {"username": old} if old != user.username else None,
              {"username": user.username} if old != user.username else None)
    db.session.commit()
    return jsonify({"ok": True, "sign_in": sign_in})


@bp.get("/<int:user_id>/activity")
@manager_required
def user_activity(user_id):
    me = current_user()
    user = _staff_member(me, user_id)
    limit = limit_arg(100, 500)
    logs = (AuditLog.query.filter(AuditLog.user_id == user.id, AuditLog.station_id.in_(accessible_station_ids(me)))
            .order_by(AuditLog.created_at.desc()).limit(limit).all())
    shifts = (db.session.query(Shift).join(ShiftStaff, ShiftStaff.shift_id == Shift.id)
              .filter(ShiftStaff.user_id == user.id).order_by(Shift.shift_date.desc()).limit(30).all())
    return jsonify({
        "user": user.to_dict(),
        "activity": [log.to_dict() for log in logs],
        "shifts": [dict(s.to_dict(), label=s.label) for s in shifts],
    })
