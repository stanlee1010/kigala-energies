"""Messages between people of a station (services/messages.py decides who may write to whom)."""
from ..extensions import db
from .base import utcnow


class Message(db.Model):
    """One message as written. Its recipients are in `message_recipients`, each with their own
    read time. Messages are private: no one else (not even the director) reads them."""

    __tablename__ = "messages"
    __table_args__ = (db.Index("ix_messages_sender", "sender_id", "created_at"),)

    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # Sent to everyone at a station ("Everyone at Mbezi") or to all managers ("managers"); else to people.
    to_station_id = db.Column(db.Integer, db.ForeignKey("stations.id"))
    to_group = db.Column(db.String(20))
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class MessageRecipient(db.Model):
    __tablename__ = "message_recipients"
    __table_args__ = (db.Index("ix_message_recipients_inbox", "user_id", "read_at"),)

    message_id = db.Column(db.Integer, db.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    read_at = db.Column(db.DateTime)
