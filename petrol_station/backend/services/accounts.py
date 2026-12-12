"""Sign-in details for staff, made by the system (the manager never types them).

A new staff member signs in with first.last@<STAFF_EMAIL_DOMAIN> (a sign-in name only: no mailbox
is needed) and a random temporary password. The manager sees the password once, to hand it over;
the server keeps only its hash, and the person must choose their own password at first login.
"""
import re
import secrets
import unicodedata

from flask import current_app

from ..extensions import db
from ..models import User

USERNAME_MAX = 60                              # users.username
_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"            # no I or O: easy to read out and type on a phone
_LOWER = "abcdefghijkmnpqrstuvwxyz"            # no l
_DIGITS = "23456789"                           # no 0 or 1


def domain():
    return current_app.config["STAFF_EMAIL_DOMAIN"]


def is_sign_in_name(username):
    """True for a name made here (first.last@domain); False for an older typed username."""
    return bool(username) and username.lower().endswith("@" + domain())


def _words(full_name):
    plain = unicodedata.normalize("NFKD", full_name or "").encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", plain)


def sign_in_name(full_name):
    """first.last@domain from the person's name (one name: name@domain), with 2, 3 ... added when
    another account already has it. Only letters a-z, digits and dots: nothing to escape."""
    words = _words(full_name)
    base = ".".join([words[0], words[-1]] if len(words) > 1 else words) or "staff"
    room = USERNAME_MAX - len(domain()) - 1 - 3            # room for "@domain" and a number
    base = base[:room].strip(".") or "staff"
    for n in range(1, 1000):
        name = f"{base}{n if n > 1 else ''}@{domain()}"
        if not User.query.filter(db.func.lower(User.username) == name).first():
            return name
    raise RuntimeError("no free sign-in name")         # 999 people with the same name


def temporary_password():
    """Like Kq7mx-4RpZt: 10 random characters (about 58 bits) in two groups, with a capital letter,
    a small letter and a number; the dash is the special character the password rules ask for."""
    pick = secrets.SystemRandom()
    while True:
        chars = [pick.choice(_UPPER + _LOWER + _DIGITS) for _ in range(10)]
        text = "".join(chars)
        if any(c in _UPPER for c in text) and any(c in _LOWER for c in text) and any(c in _DIGITS for c in text):
            return f"{text[:5]}-{text[5:]}"
