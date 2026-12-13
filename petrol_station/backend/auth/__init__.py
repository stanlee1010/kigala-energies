"""Session authentication and role-based access control."""
import secrets
from datetime import timedelta
from functools import wraps

from flask import current_app, g, jsonify, request, session

from ..extensions import db
from ..models import TwoStepLogin, User, UserSession, utcnow

# While a temporary password is in use (first login, or after a reset) only these work:
# exactly what the Change password page needs.
FIRST_LOGIN_ENDPOINTS = {"auth.me", "auth.change_password", "auth.logout",
                         "dashboard.server_time", "dashboard.get_station_settings"}
# While 2-step login is required but not yet turned on (REQUIRE_TWO_STEP), only these work: the
# Change password page, where it is turned on.
TWO_STEP_SETUP_ENDPOINTS = FIRST_LOGIN_ENDPOINTS | {"auth.two_step_status", "auth.two_step_setup",
                                                    "auth.two_step_confirm"}
TWO_STEP_ROLES = ("MANAGER", "DIRECTOR")
# Logged out after IDLE_MINUTES without use. Requests the page makes by itself (the clock, every
# 5 minutes; the station checks) do not count as use; the page reports typing and clicking (app.js).
IDLE_ROLES = ("MANAGER", "DIRECTOR")
BACKGROUND_ENDPOINTS = {"dashboard.server_time", "dashboard.run_station_checks", "messages.counts",
                        "batch.batch"}   # a batch's own check; its parts count (or not) one by one
NOTE_USE_EVERY = timedelta(seconds=60)


def two_step_required(user):
    """True while this manager/director still has to turn on 2-step login (REQUIRE_TWO_STEP)."""
    if not current_app.config.get("REQUIRE_TWO_STEP") or current_app.config.get("DEMO_MODE"):
        return False
    if user.role not in TWO_STEP_ROLES:
        return False
    row = db.session.get(TwoStepLogin, user.id)
    return not (row and row.enabled_at)


def current_user():
    if "user" in g:
        return g.user
    user = None
    user_id = session.get("user_id")
    if user_id:
        user = db.session.get(User, user_id)
        row = _open_session(session.get("sid"), user.id) if user is not None else None
        # Logged-out sessions, disabled accounts, changed passwords and removed stations end here.
        if (user is None or row is None or not user.is_active
                or session.get("stamp") != user.session_stamp or not station_in_use(user)):
            session.clear()
            user = None
        elif _left_idle(user, row):
            row.ended_at = utcnow()
            db.session.commit()
            session.clear()
            g.idle_logout = True
            user = None
    g.user = user
    return user


def _left_idle(user, row):
    """True when a manager or the director left the system unused for IDLE_MINUTES. Otherwise this
    request is noted as use (at most once a minute, so it costs almost nothing)."""
    minutes = current_app.config.get("IDLE_MINUTES") or 0
    if minutes <= 0 or user.role not in IDLE_ROLES or current_app.config.get("DEMO_MODE"):
        return False
    now = utcnow()
    last = row.last_seen_at or row.created_at
    if now - last > timedelta(minutes=minutes):
        return True
    if request.endpoint not in BACKGROUND_ENDPOINTS and now - last >= NOTE_USE_EVERY:
        row.last_seen_at = now
        db.session.commit()
    return False


def station_in_use(user):
    """False when the person's station was removed by the director (a manager is moved to another
    of their stations if they have one; the director is never blocked)."""
    from ..models import Station
    from ..services.stations import accessible_stations
    if user.is_director:
        return True
    station = db.session.get(Station, user.station_id)
    if station is not None and station.is_active:
        return True
    if user.is_manager:
        others = accessible_stations(user)
        if others:
            user.station_id = others[0].id
            db.session.commit()
            return True
    return False


def _open_session(sid, user_id):
    """This person's session row while it is still open (else None)."""
    if not sid:
        return None
    row = db.session.get(UserSession, sid)
    if (row is not None and row.user_id == user_id and row.ended_at is None
            and row.created_at > utcnow() - current_app.permanent_session_lifetime):
        return row
    return None


def login_user(user):
    """Start a session: a server-side record (ended at logout) named by the signed cookie."""
    now = utcnow()
    UserSession.query.filter(UserSession.user_id == user.id,       # tidy this person's old sessions
                             UserSession.created_at < now - current_app.permanent_session_lifetime - timedelta(days=1)
                             ).delete(synchronize_session=False)
    row = UserSession(id=secrets.token_urlsafe(32), user_id=user.id, created_at=now)
    db.session.add(row)
    db.session.commit()
    session.clear()
    session.permanent = True
    session["user_id"] = user.id
    session["sid"] = row.id
    session["stamp"] = user.session_stamp
    g.user = user


def end_session():
    """Log out: the session ends on the server too, so a copied cookie no longer works."""
    sid = session.get("sid")
    row = db.session.get(UserSession, sid) if sid else None
    if row is not None and row.ended_at is None:
        row.ended_at = utcnow()
        db.session.commit()
    session.clear()
    g.pop("user", None)


def _password_change_pending(user):
    return user.must_change_password and request.endpoint not in FIRST_LOGIN_ENDPOINTS


def _blocked(user):
    """A reply refusing the request while the account must first change its password or turn on
    2-step login (None when the request may go ahead)."""
    if _password_change_pending(user):
        return jsonify({"error": _CHANGE_FIRST, "must_change_password": True}), 403
    if request.endpoint not in TWO_STEP_SETUP_ENDPOINTS and two_step_required(user):
        return jsonify({"error": _TWO_STEP_FIRST, "must_set_up_two_step": True}), 403
    return None


_CHANGE_FIRST = "Set your own password first (Change password)."
_TWO_STEP_FIRST = "Turn on 2-step login first (Change password page): it is required for managers and the director."


def _deny(message, status):
    if status == 401 and g.get("idle_logout"):
        minutes = current_app.config.get("IDLE_MINUTES")
        return jsonify({"error": f"You were logged out after {minutes} minutes without use. Please log in again.",
                        "idle": True}), 401
    return jsonify({"error": message}), status


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return _deny("Please log in", 401)
        refused = _blocked(user)
        if refused:
            return refused
        return view(*args, **kwargs)
    return wrapper


def director_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return _deny("Please log in", 401)
        refused = _blocked(user)
        if refused:
            return refused
        if not user.is_director:
            return _deny("Only the director can do this", 403)
        return view(*args, **kwargs)
    return wrapper


def manager_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return _deny("Please log in", 401)
        refused = _blocked(user)
        if refused:
            return refused
        if not user.is_manager:
            return _deny("Only the manager can do this", 403)
        return view(*args, **kwargs)
    return wrapper
