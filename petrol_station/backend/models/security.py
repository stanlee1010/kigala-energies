"""Shared attack-protection state, used when the app runs as several copies (Vercel).

The station computer runs one process and keeps these counts in memory instead
(see services/ratelimit.py, SHARED_RATE_LIMITS).
"""
from ..extensions import db


class RateCounter(db.Model):
    """How many requests one key (e.g. "api:<ip>") made in one fixed time window."""

    __tablename__ = "rate_counters"

    key = db.Column(db.String(120), primary_key=True)
    window_start = db.Column(db.BigInteger, primary_key=True)    # unix seconds, start of the window
    count = db.Column(db.Integer, nullable=False, default=0)


class IpBlock(db.Model):
    """A device (IP address) refused on every API request until blocked_until."""

    __tablename__ = "ip_blocks"

    ip = db.Column(db.String(64), primary_key=True)
    blocked_until = db.Column(db.BigInteger, nullable=False)     # unix seconds
    reason = db.Column(db.String(255), nullable=False)


class ProcessedRequest(db.Model):
    """A save the device marked with a unique Idempotency-Key and the server has applied.

    Saved in the same transaction as the change itself, so a save is applied exactly once
    even if the device sends it again (e.g. the reply was lost on a weak connection).
    Kept per person: "<user id>:<SHA-256 of the key>" (app.py::save_once_key). Keys saved before
    Dec 2026 are kept as sent, until they are forgotten after 60 days.
    """

    __tablename__ = "processed_requests"

    key = db.Column(db.String(64), primary_key=True)
    created_at = db.Column(db.BigInteger, nullable=False)        # unix seconds


class LoginFailure(db.Model):
    """Wrong passwords for one username from one device (ip), or from all devices (ip = "*").

    Kept by USERNAME, whether or not such an account exists, so a made-up username behaves
    exactly like a real one (the answers never reveal which usernames exist), and one
    device guessing a password cannot lock the real person out on their own device.
    """

    __tablename__ = "login_failures"

    username = db.Column(db.String(60), primary_key=True)
    ip = db.Column(db.String(64), primary_key=True)
    count = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)                       # UTC
    updated_at = db.Column(db.DateTime, nullable=False)          # UTC


class UserSession(db.Model):
    """One login on one device. The session cookie names it; logging out ends it on the server,
    so a copy of the cookie stops working too."""

    __tablename__ = "user_sessions"

    id = db.Column(db.String(64), primary_key=True)              # random, unguessable
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False)          # UTC
    ended_at = db.Column(db.DateTime)                            # UTC; set at logout
    last_seen_at = db.Column(db.DateTime)                        # UTC; last time the person used the system


class TwoStepLogin(db.Model):
    """A manager's or the director's authenticator-app key (2-step login).

    enabled_at is empty while being set up (until a first correct code is typed).
    last_step: the time step of the last code used, so no code works twice.
    """

    __tablename__ = "two_step_logins"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret = db.Column(db.String(255), nullable=False)          # encrypted with TWO_STEP_KEY when set
    enabled_at = db.Column(db.DateTime)                          # UTC
    last_step = db.Column(db.BigInteger)


class RememberedDevice(db.Model):
    """A phone or computer where a manager or the director typed a 2-step code. The code is not asked
    there again until REMEMBER_DAYS (auth/routes.py) pass without a sign-in there; the password is
    always asked.

    device_hash: SHA-256 of the random key kept in that browser's cookie (never the key itself).
    stamp: the person's session stamp then, so changing the password forgets every device. A device
    remembered before 2-step login was last turned on (enabled_at) does not count either.
    """

    __tablename__ = "remembered_devices"

    device_hash = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    stamp = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False)          # UTC, when the code was typed there
    last_used_at = db.Column(db.DateTime, nullable=False)        # UTC, the last sign-in there
