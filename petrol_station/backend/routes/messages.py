"""Messages between people of a station (who may write to whom: services/messages.py), and the
menu counters of the page shell (unread messages; a manager's new warnings).

Messages are private: only the sender and the recipients see one (not the audit log, not the
director). They are not business records, so they are not written to the audit log."""
from collections import defaultdict

from flask import Blueprint, jsonify, request

from ..auth import current_user, login_required
from ..extensions import db
from ..models import Message, MessageRecipient, User, utcnow
from ..services import messages, ratelimit
from .common import ApiError, body, require_text

bp = Blueprint("messages", __name__, url_prefix="/api")

MAX_BODY = 2000
MAX_PEOPLE = 50                 # people chosen one by one (a whole station is a group)
SEND_LIMIT = (30, 600)          # messages per person per 10 minutes
SHOWN = 200                     # newest messages listed per box


@bp.get("/counts")
@login_required
def counts():
    """The menu counters. The page asks for them on its own, so this is not use (BACKGROUND_ENDPOINTS)."""
    me = current_user()
    reply = {"messages": messages.unread(me)}
    if me.role == "MANAGER":
        from .alerts import new_warnings
        new, urgent = new_warnings(me)
        reply["warnings"] = {"new": new, "urgent": urgent}
    return jsonify(reply)


@bp.get("/messages/contacts")
@login_required
def message_contacts():
    return jsonify(messages.contacts(current_user()))


def _to_label(message, people, names, me):
    if message.to_group or message.to_station_id:
        return messages.group_name(messages.MANAGERS if message.to_group else f"station:{message.to_station_id}")
    shown = ["you" if uid == me.id else names.get(uid, "?") for uid in people]
    return ", ".join(shown[:3]) + (f" and {len(shown) - 3} more" if len(shown) > 3 else "")


@bp.get("/messages")
@login_required
def list_messages():
    me = current_user()
    box = request.args.get("box", "inbox")
    if box not in ("inbox", "sent"):
        raise ApiError("box must be inbox or sent")
    if box == "sent":
        rows = [(m, None) for m in Message.query.filter_by(sender_id=me.id).order_by(Message.id.desc()).limit(SHOWN)]
    else:
        rows = (db.session.query(Message, MessageRecipient.read_at)
                .join(MessageRecipient, MessageRecipient.message_id == Message.id)
                .filter(MessageRecipient.user_id == me.id)
                .order_by(Message.id.desc()).limit(SHOWN).all())
    ids = [m.id for m, _ in rows]
    people, read = defaultdict(list), defaultdict(int)
    for r in MessageRecipient.query.filter(MessageRecipient.message_id.in_(ids or [0])):
        people[r.message_id].append(r.user_id)
        read[r.message_id] += r.read_at is not None
    wanted = {m.sender_id for m, _ in rows} | {uid for uids in people.values() for uid in uids}
    names = {u.id: u.full_name for u in User.query.filter(User.id.in_(wanted or [0]))}
    can_reply = {p["id"] for p in messages.contacts(me)["people"]}
    return jsonify({"box": box, "messages": [{
        "id": m.id, "body": m.body, "created_at": m.created_at, "sender_id": m.sender_id,
        "sender_name": names.get(m.sender_id, "?"), "to": _to_label(m, people[m.id], names, me),
        "read_at": read_at, "is_new": box == "inbox" and read_at is None,
        "read_by": read[m.id] if box == "sent" else None, "recipients": len(people[m.id]),
        "can_reply": box == "inbox" and m.sender_id in can_reply,
    } for m, read_at in rows], "unread": messages.unread(me)})


@bp.post("/messages")
@login_required
def send_message():
    me = current_user()
    data = body()
    text = require_text(data, "body", "Message", MAX_BODY)
    group = data.get("group") or None
    raw = data.get("to") or []
    if group is not None and not isinstance(group, str):
        raise ApiError("group must be text")
    if not isinstance(raw, list) or len(raw) > MAX_PEOPLE:
        raise ApiError(f"Choose at most {MAX_PEOPLE} people (or a whole station)")
    try:
        to_ids = [int(x) for x in raw]
    except (TypeError, ValueError):
        raise ApiError("to must be a list of people") from None
    try:
        people = messages.recipients(me, to_ids, group)
    except ValueError as exc:
        raise ApiError(str(exc), 403) from None
    wait = ratelimit.hit(f"messages:{me.id}", *SEND_LIMIT)
    if wait:
        raise ApiError(f"Too many messages in a short time. Wait {wait} seconds.", 429)
    message = messages.send(me, text, people, group)
    reply = {"message": {"id": message.id, "recipients": len(people)}}
    db.session.commit()
    return jsonify(reply), 201


@bp.post("/messages/<int:message_id>/read")
@login_required
def read_message(message_id):
    me = current_user()
    row = db.session.get(MessageRecipient, (message_id, me.id))
    if row is None:
        raise ApiError("Message not found", 404)
    if row.read_at is None:
        row.read_at = utcnow()
        db.session.commit()
    return jsonify({"ok": True, "unread": messages.unread(me)})


@bp.post("/messages/read-all")
@login_required
def read_all_messages():
    me = current_user()
    (MessageRecipient.query.filter(MessageRecipient.user_id == me.id, MessageRecipient.read_at.is_(None))
     .update({"read_at": utcnow()}, synchronize_session=False))
    db.session.commit()
    return jsonify({"ok": True, "unread": 0})
