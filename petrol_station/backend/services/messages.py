"""Who may write to whom (routes/messages.py). Only active accounts, never yourself:

- Staff: colleagues at their own station, the managers who run it, and "Everyone at" their station.
- Managers: anyone at the stations they run (staff and other managers), the director, and
  "Everyone at" each of those stations.
- Director: the managers, one by one or "All managers".

A reply goes back to the sender, so it is allowed exactly when the sender is one of your contacts.
"""
from collections import defaultdict

from ..extensions import db
from ..models import Message, MessageRecipient, Station, User, UserStation
from .stations import accessible_station_ids

MANAGERS = "managers"


def _active(q):
    return q.filter(User.is_active.is_(True))


def _managers_of(station_ids):
    """Active managers who run any of these stations (user_stations; else their own station)."""
    wanted = set(station_ids)
    managers = _active(User.query.filter(User.role == "MANAGER")).all()
    links = defaultdict(set)
    for link in UserStation.query.filter(UserStation.user_id.in_([m.id for m in managers] or [0])):
        links[link.user_id].add(link.station_id)
    return [m for m in managers if (links[m.id] or {m.station_id}) & wanted]


def _staff_at(station_ids):
    return _active(User.query.filter(User.role == "STAFF", User.station_id.in_(list(station_ids) or [0]))).all()


def _groups_and_people(me):
    if me.role == "DIRECTOR":
        return {MANAGERS: _active(User.query.filter(User.role == "MANAGER")).all()}, \
            _active(User.query.filter(User.role == "MANAGER")).all()
    station_ids = [me.station_id] if me.role == "STAFF" else accessible_station_ids(me)
    groups = {f"station:{sid}": _staff_at([sid]) + _managers_of([sid]) for sid in station_ids}
    people = _staff_at(station_ids) + _managers_of(station_ids)
    if me.role == "MANAGER":
        people += _active(User.query.filter(User.role == "DIRECTOR")).all()
    return groups, people


def contacts(me):
    """{"people": [...], "groups": [...]} this person may write to."""
    groups, people = _groups_and_people(me)
    seen, unique = set(), []
    for person in people:
        if person.id != me.id and person.id not in seen:
            seen.add(person.id)
            unique.append(person)
    names = {s.id: s.name for s in Station.query}
    return {
        "people": [{"id": p.id, "full_name": p.full_name, "role": p.role,
                    "station_name": names.get(p.station_id) if p.role != "DIRECTOR" else None}
                   for p in sorted(unique, key=lambda p: ({"DIRECTOR": 0, "MANAGER": 1}.get(p.role, 2), p.full_name))],
        "groups": [{"key": key, "name": group_name(key, names)} for key in groups],
    }


def group_name(key, station_names=None):
    if key == MANAGERS:
        return "All managers"
    station_id = int(key.split(":", 1)[1])
    name = (station_names or {}).get(station_id) or (db.session.get(Station, station_id) or Station(name="?")).name
    return f"Everyone at {name}"


def recipients(me, to_ids, group):
    """The people a new message goes to, checked against this person's contacts. Raises ValueError."""
    groups, people = _groups_and_people(me)
    if group:
        if group not in groups:
            raise ValueError("You cannot write to that group")
        chosen = [p for p in groups[group] if p.id != me.id]
        if not chosen:
            raise ValueError("Nobody else is in that group yet")
        return chosen
    allowed = {p.id: p for p in people if p.id != me.id}
    wanted = set(to_ids)
    if not wanted:
        raise ValueError("Choose who the message is for")
    if wanted - set(allowed):
        raise ValueError("You cannot write to one of those people")
    return [allowed[i] for i in wanted]


def unread(me):
    return (db.session.query(db.func.count()).select_from(MessageRecipient)
            .filter(MessageRecipient.user_id == me.id, MessageRecipient.read_at.is_(None)).scalar() or 0)


def send(me, body, people, group=None):
    station_id = int(group.split(":", 1)[1]) if group and group.startswith("station:") else None
    message = Message(sender_id=me.id, body=body, to_station_id=station_id,
                      to_group=MANAGERS if group == MANAGERS else None)
    db.session.add(message)
    db.session.flush()
    db.session.add_all([MessageRecipient(message_id=message.id, user_id=p.id) for p in people])
    return message
