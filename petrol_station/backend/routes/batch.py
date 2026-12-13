"""One request for the data a page opens with: GET /api/batch?p=/api/a&p=/api/b%3Fday%3D2026-12-01

Every trip to the server takes time (online it is far away) and it answers only a few requests at
once, so a page that asked for its data one address at a time waited in line. The page now sends
the addresses together (app.js joins the ones asked for at the same moment) and gets every answer
back in one reply:  {"results": [{"status": 200, "body": {...}}, ...]}  in the order asked.

Each part is answered exactly as if it had been asked on its own: the same login check,
permissions, rate limits (each part counts, as before), idle log-out and error replies. Nothing is
kept on the server, so the figures are always fresh. The parts share the request's login session;
each gets its own database session and `g`. Online they are answered at the same time (they mostly
wait for the database, a trip over the network away), on SQLite one after another.
Only data reads: GET /api/... addresses that answer JSON (files such as attachments and report
downloads are refused here and asked for on their own). Only for someone logged in, like every data
address (addresses that work without logging in, e.g. /api/demo/info, are asked for on their own);
this check is not "use" for the idle log-out (BACKGROUND_ENDPOINTS): the parts that are use count.
"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from urllib.parse import unquote_to_bytes, urlsplit

from flask import Blueprint, current_app, jsonify, request, session
from flask.ctx import RequestContext

from ..auth import _deny, current_user
from ..extensions import db

bp = Blueprint("batch", __name__, url_prefix="/api")

MAX_PARTS = 12
# Parts answered at the same time online. Each holds a database connection (two while it counts
# towards the rate limit), within the pool of 5 + 10 extra that every copy of the app keeps.
AT_ONCE = 5
# Kept from the request for every part: who is asking (cookies, headers, address) and how.
KEPT = ("HTTP_", "SERVER_", "REMOTE_", "wsgi.")


def _refused(message):
    return {"status": 400, "body": {"error": message}}


def _environ(path, query):
    env = {k: v for k, v in request.environ.items() if k.startswith(KEPT) and k != "wsgi.input"}
    env.update({
        "REQUEST_METHOD": "GET",
        "SCRIPT_NAME": request.environ.get("SCRIPT_NAME", ""),
        # WSGI paths are the raw bytes read as latin-1 (as a server would pass them).
        "PATH_INFO": unquote_to_bytes(path).decode("latin-1"),
        "QUERY_STRING": query,
        "CONTENT_LENGTH": "0",
        "wsgi.input": BytesIO(b""),
    })
    return env


def _prepare(address):
    """(path, environ) for a part, or its refusal. Built here, with the request at hand."""
    parts = urlsplit(address)
    path = parts.path
    if (parts.scheme or parts.netloc or not path.startswith("/api/") or "//" in path
            or path.rstrip("/") == "/api/batch"):
        return _refused("Only this site's own data addresses can be asked for together.")
    return path, _environ(path, parts.query)


def _answer(app, shared_session, part):
    if isinstance(part, dict):
        return part                                   # refused above
    path, environ = part
    try:
        # A fresh application context: its own `g` and database session, as for a request of its own.
        with app.app_context():
            ctx = RequestContext(app, environ, session=shared_session)
            with ctx:
                response = app.full_dispatch_request()
                try:
                    if not response.is_json:
                        return _refused("This address must be asked for on its own.")
                    return {"status": response.status_code, "body": response.get_json()}
                finally:
                    response.close()
    except Exception:   # the part's own error handlers already answered everything they could
        app.logger.exception("A part of a batch failed: %s", path)
        return {"status": 500, "body": {"error": "Something went wrong on the server. The error has been logged."}}


def _at_the_same_time(app):
    """Online the database is a trip over the network away, and the parts mostly wait for it: they
    are answered at the same time (each with its own database connection). SQLite (the station
    computer, the tests) is on this computer: one after another. BATCH_AT_ONCE overrides."""
    setting = app.config.get("BATCH_AT_ONCE")
    if setting is not None:
        return bool(setting)
    return db.engine.url.get_backend_name() != "sqlite"


@bp.get("/batch")
def batch():
    if current_user() is None:      # not login_required: a temporary password still opens its own parts
        return _deny("Please log in", 401)
    addresses = request.args.getlist("p")
    if not addresses:
        return jsonify({"error": "Nothing was asked for."}), 400
    if len(addresses) > MAX_PARTS:
        return jsonify({"error": f"At most {MAX_PARTS} addresses at once."}), 400
    app = current_app._get_current_object()
    shared_session = session._get_current_object()
    parts = [_prepare(address) for address in addresses]
    if len(parts) > 1 and _at_the_same_time(app):
        with ThreadPoolExecutor(max_workers=min(AT_ONCE, len(parts))) as pool:
            results = list(pool.map(lambda part: _answer(app, shared_session, part), parts))
    else:
        results = [_answer(app, shared_session, part) for part in parts]
    return jsonify({"results": results})
