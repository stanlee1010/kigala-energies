from ..extensions import db
from .base import MONEY, SerializerMixin, TimestampMixin

GOVERNMENT_PAYMENT_STATUSES = ("DUE", "PAID", "CANCELLED")


class GovernmentPayment(TimestampMixin, SerializerMixin, db.Model):
    """A tax, levy, licence or fee owed to the government, with its deadline.

    The manager gets a first reminder `first_reminder_days` before the deadline, a final reminder
    `final_reminder_days` before it, and an overdue warning after it, until it is marked PAID
    (calculations/deadlines.py, services/government.py). A repeating payment creates the next one
    when it is paid. Never deleted: a payment that is no longer owed is CANCELLED with a reason.
    """

    __tablename__ = "government_payments"
    __table_args__ = (
        db.CheckConstraint("amount IS NULL OR amount >= 0", name="ck_gov_payment_amount"),
        db.CheckConstraint("paid_amount IS NULL OR paid_amount > 0", name="ck_gov_payment_paid_amount"),
        db.CheckConstraint("status IN ('DUE','PAID','CANCELLED')", name="ck_gov_payment_status"),
        db.CheckConstraint("repeat_every IN ('NONE','MONTHLY','QUARTERLY','YEARLY')", name="ck_gov_payment_repeat"),
        db.CheckConstraint("final_reminder_days >= 0 AND first_reminder_days > final_reminder_days",
                           name="ck_gov_payment_reminders"),
        db.Index("ix_gov_payments_due", "station_id", "status", "due_date"),
    )

    id = db.Column(db.Integer, primary_key=True)
    station_id = db.Column(db.Integer, db.ForeignKey("stations.id"), nullable=False)
    name = db.Column(db.String(100), nullable=False)            # e.g. "VAT return", "EWURA levy"
    authority = db.Column(db.String(120))                       # who is paid, e.g. TRA, EWURA, council
    reference = db.Column(db.String(80))                        # control number / account number
    amount = db.Column(MONEY)                                   # blank while not known yet
    due_date = db.Column(db.Date, nullable=False)               # the deadline (station-local date)
    repeat_every = db.Column(db.String(10), nullable=False, default="NONE")
    repeat_day = db.Column(db.Integer)                          # day of the month the deadline falls on
    first_reminder_days = db.Column(db.Integer, nullable=False, default=7)
    final_reminder_days = db.Column(db.Integer, nullable=False, default=2)
    note = db.Column(db.String(255))
    status = db.Column(db.String(10), nullable=False, default="DUE")
    paid_on = db.Column(db.Date)
    paid_amount = db.Column(MONEY)
    payment_reference = db.Column(db.String(80))                # receipt number
    paid_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    paid_at = db.Column(db.DateTime)
    cancel_reason = db.Column(db.String(255))
    cancelled_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    cancelled_at = db.Column(db.DateTime)
    previous_id = db.Column(db.Integer, db.ForeignKey("government_payments.id"))   # the payment it repeats
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
