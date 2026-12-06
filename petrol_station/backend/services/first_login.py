"""Starting passwords of the first manager and director accounts (the owner's choice, Dec 2026).

A new install never uses a password written in the README (anyone who has read it could take the
account). Unless MANAGER_PASSWORD / DIRECTOR_PASSWORD are set, a random password is made, shown once
in the server window and kept in FIRST-LOGIN.txt next to the station database until it has been
changed (every new account must change its password at first login). The file is deleted by itself
once none of its passwords works any more.
"""
import logging
import re
import secrets
import string
from pathlib import Path

from flask import current_app

from ..extensions import db

log = logging.getLogger(__name__)
FILE_NAME = "FIRST-LOGIN.txt"
_LINE = re.compile(r"username:\s*(\S+)\s+password:\s*(\S+)")


def starting_password(config_key):
    """(password, made_here): the configured starting password, or a new random one."""
    configured = current_app.config.get(config_key) or ""
    if configured:
        return configured, False
    letters = string.ascii_letters + string.digits
    word = "".join(secrets.choice(letters) for _ in range(10))
    # 10 random letters/digits, then a dash, 2 digits and a capital: meets the manager password rules.
    return f"{word}-{secrets.randbelow(90) + 10}{secrets.choice(string.ascii_uppercase)}", True


def _file():
    """FIRST-LOGIN.txt next to the station's SQLite database (None for online databases)."""
    url = db.engine.url
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    return Path(url.database).resolve().parent / FILE_NAME


def announce(accounts):
    """Show new random starting passwords once: [(who, username, password)]."""
    if not accounts or current_app.config.get("DEMO_MODE"):        # practice accounts sign in by shift
        return
    lines = [f"  {who:<9} username: {username}   password: {password}" for who, username, password in accounts]
    text = ("FIRST LOGIN - Kigala Energies station system\n"
            "Each password must be changed at the first login. This file deletes itself once they are changed.\n"
            + "\n".join(lines) + "\n")
    print("\n" + "=" * 78 + "\n" + text + "=" * 78 + "\n", flush=True)
    log.warning("Starting password(s) made for %s: shown in the server window%s.",
                ", ".join(u for _, u, _ in accounts), "" if _file() is None else f" and in {FILE_NAME}")
    path = _file()
    if path is None or current_app.config.get("VERCEL"):
        return
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(existing + ("" if not existing else "\n") + text, encoding="utf-8")
    except OSError:
        log.exception("Could not write %s", path)


def forget_changed():
    """Delete FIRST-LOGIN.txt once none of the passwords in it works any more."""
    path = _file()
    if path is None or not path.exists():
        return
    from ..models import User
    try:
        entries = _LINE.findall(path.read_text(encoding="utf-8"))
    except OSError:
        return
    for username, password in entries:
        user = User.query.filter(db.func.lower(User.username) == username.lower()).first()
        if user is not None and user.check_password(password):
            return
    try:
        path.unlink()
        log.warning("%s deleted: every starting password in it has been changed.", FILE_NAME)
    except OSError:
        log.exception("Could not delete %s", path)
