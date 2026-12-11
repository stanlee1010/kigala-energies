"""Messages (routes/messages.py, services/messages.py): staff write to colleagues and managers of their
own station; managers to anyone at their stations and to the director; the director to managers.
Messages are private to the sender and the recipients."""
from backend.models import User

from .conftest import add_staff, login


def _ids(app):
    with app.app_context():
        return {u.username: u.id for u in User.query}


def _staff(app, manager, *names):
    for name in names:
        add_staff(app, manager, name.title(), name)
    return [login(app, name, "Temp@1234") for name in names]


def _second_station(app):
    """Kigala Mbezi, run by Neema, where Baraka works."""
    director = login(app, "director", "Director123!")
    second = director.post("/api/director/stations", json={"name": "Kigala Mbezi"}).json["station"]
    director.post("/api/director/managers", json={"full_name": "Neema", "username": "neema", "password": "Temp@1234",
                                                  "station_ids": [second["id"]]})
    neema = login(app, "neema", "Temp@1234")
    add_staff(app, neema, "Baraka", "baraka", station_id=second["id"])
    return director, neema, second


def _send(client, body="Habari", **to):
    return client.post("/api/messages", json={"body": body, **to})


def test_staff_write_to_colleagues_and_read_their_inbox(app, manager):
    asha, juma = _staff(app, manager, "asha", "juma")
    ids = _ids(app)
    contacts = asha.get("/api/messages/contacts").json
    assert {p["id"] for p in contacts["people"]} == {ids["juma"], ids["manager"]}
    assert [g["key"] for g in contacts["groups"]] == ["station:1"] and contacts["groups"][0]["name"].startswith("Everyone at ")

    assert _send(asha, "Pump 2 is slow\nPlease check", to=[ids["juma"]]).status_code == 201
    assert juma.get("/api/counts").json["messages"] == 1
    inbox = juma.get("/api/messages").json
    m = inbox["messages"][0]
    assert (m["sender_name"], m["to"], m["body"], m["is_new"], m["can_reply"]) == ("Asha", "you", "Pump 2 is slow\nPlease check", True, True)
    assert asha.get("/api/messages?box=sent").json["messages"][0]["read_by"] == 0
    assert juma.post(f"/api/messages/{m['id']}/read").json["unread"] == 0
    assert asha.get("/api/messages?box=sent").json["messages"][0]["read_by"] == 1
    assert _send(juma, "Sawa", to=[ids["asha"]]).status_code == 201                    # a reply
    assert asha.post("/api/messages/read-all").json["unread"] == 0


def test_a_message_to_the_whole_station(app, manager):
    asha, juma = _staff(app, manager, "asha", "juma")
    r = _send(asha, "Meeting at 6", group="station:1")
    assert r.status_code == 201 and r.json["message"]["recipients"] == 2              # Juma and the manager
    got = manager.get("/api/messages").json["messages"][0]
    assert got["to"].startswith("Everyone at ") and got["can_reply"] is True
    assert juma.get("/api/counts").json["messages"] == 1 and asha.get("/api/counts").json["messages"] == 0


def test_who_may_not_write_to_whom(app, manager):
    asha, = _staff(app, manager, "asha")
    director, neema, second = _second_station(app)
    ids = _ids(app)
    assert _send(asha, to=[ids["director"]]).status_code == 403          # staff: not the director
    assert _send(asha, to=[ids["baraka"]]).status_code == 403            # nor another station's staff
    assert _send(asha, to=[ids["neema"]]).status_code == 403             # nor its manager
    assert _send(asha, group=f"station:{second['id']}").status_code == 403
    assert _send(asha, group="managers").status_code == 403
    assert _send(director, to=[ids["asha"]]).status_code == 403          # the director writes to managers
    assert _send(manager, to=[ids["baraka"]]).status_code == 403         # a station this manager does not run
    assert _send(manager, to=[ids["director"]]).status_code == 201
    assert _send(director, to=[ids["manager"]]).status_code == 201
    r = _send(director, "Prices change on Monday", group="managers")
    assert r.status_code == 201 and r.json["message"]["recipients"] == 2  # both managers
    assert neema.get("/api/messages").json["messages"][0]["to"] == "All managers"
    assert _send(neema, to=[ids["baraka"]]).status_code == 201


def test_messages_are_private(app, manager):
    asha, juma, peter = _staff(app, manager, "asha", "juma", "peter")
    ids = _ids(app)
    mid = _send(asha, "Private", to=[ids["juma"]]).json["message"]["id"]
    assert peter.post(f"/api/messages/{mid}/read").status_code == 404
    assert manager.post(f"/api/messages/{mid}/read").status_code == 404
    for other in (peter, manager):
        assert all(m["id"] != mid for m in other.get("/api/messages").json["messages"])
        assert all(m["id"] != mid for m in other.get("/api/messages?box=sent").json["messages"])
    assert manager.get("/api/messages?box=other").status_code == 400


def test_message_text_and_recipients_are_checked(app, manager):
    asha, juma = _staff(app, manager, "asha", "juma")
    juma_id = _ids(app)["juma"]
    assert _send(asha, "   ", to=[juma_id]).status_code == 400
    assert _send(asha, "x" * 2001, to=[juma_id]).status_code == 400
    assert _send(asha, "x" * 2000, to=[juma_id]).status_code == 201
    assert _send(asha, "Hi‮\u0000 <b>there</b>", to=[juma_id]).status_code == 201
    assert juma.get("/api/messages").json["messages"][0]["body"] == "Hi <b>there</b>"   # shown as text
    assert _send(asha).status_code == 403                                 # nobody chosen
    assert _send(asha, to="everyone").status_code == 400
    assert _send(asha, to=["abc"]).status_code == 400
    assert _send(asha, to=list(range(60))).status_code == 400
    assert _send(asha, group=5).status_code == 400
    manager.post(f"/api/users/{juma_id}/disable", json={})
    assert _send(asha, to=[juma_id]).status_code == 403                   # disabled: no longer a contact
    assert juma_id not in {p["id"] for p in asha.get("/api/messages/contacts").json["people"]}


def test_sending_is_limited_per_person(app, manager):
    asha, juma = _staff(app, manager, "asha", "juma")
    juma_id = _ids(app)["juma"]
    answers = [_send(asha, f"Message {n}", to=[juma_id]).status_code for n in range(31)]
    assert answers[:30] == [201] * 30 and answers[30] == 429
    assert _send(juma, "Still fine", to=[_ids(app)["asha"]]).status_code == 201       # others are not affected
