"""Fingerprints that show whether the audit log was changed behind the system's back (security review S-01).

Each audit log entry gets a fingerprint (SHA-256) made from the entry itself and the fingerprint of
the entry before it, kept in the add-only table `audit_seals`. If anyone later edits or deletes log
entries directly in the database (for example with a SQLite tool on the station computer), the
director's "Check the audit log" on the Oversight page shows which entries no longer match.

  * Entries are sealed in order by the background checks once they are a minute old, so entries
    still being saved by other requests are never skipped.
  * Seals are never changed: online, a database guard (trigger) refuses UPDATE, DELETE and
    TRUNCATE on audit_logs and audit_seals (SECURITY-AUDIT.md, "Online audit log guard").
  * Limits: someone who knows this method could recompute every fingerprint after an edit; and
    removing the newest entries together with their seals leaves no trace, which is why the
    check shows the last sealed entry and when it was made.
"""
import hashlib
import json
from datetime import timedelta

from sqlalchemy import exists
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import AuditLog, AuditSeal, utcnow

SETTLE = timedelta(minutes=1)
SHOW_AT_MOST = 50


def _content(row):
    created = row.created_at.isoformat(timespec="microseconds") if row.created_at else None
    return json.dumps([row.id, row.station_id, row.user_id, row.action, row.table_name, row.record_id,
                       row.old_values, row.new_values, row.reason, row.ip_address, created],
                      separators=(",", ":"), ensure_ascii=False)


def fingerprint(previous, row):
    return hashlib.sha256(f"{previous or ''}\n{_content(row)}".encode("utf-8")).hexdigest()


def seal_new(now=None, batch=1000):
    """Seal the next entries (oldest first) that are at least SETTLE old. Returns how many."""
    cutoff = (now or utcnow()) - SETTLE
    last = AuditSeal.query.order_by(AuditSeal.audit_id.desc()).first()
    q = AuditLog.query
    if last is not None:
        q = q.filter(AuditLog.id > last.audit_id)
    previous_id, previous = (last.audit_id, last.fingerprint) if last else (None, None)
    sealed = 0
    for row in q.order_by(AuditLog.id).limit(batch).all():
        if row.created_at >= cutoff:
            break                         # newer entries wait, so the order is never broken
        fp = fingerprint(previous, row)
        db.session.add(AuditSeal(audit_id=row.id, previous_id=previous_id, fingerprint=fp, sealed_at=utcnow()))
        previous_id, previous = row.id, fp
        sealed += 1
    if sealed:
        try:
            db.session.commit()
        except IntegrityError:            # another copy of the app sealed the same entries at the same moment
            db.session.rollback()
            return 0
    return sealed


def verify(batch=2000):
    """Check every sealed entry against its fingerprint.

    Returns {"ok", "checked", "changed": [entry ids], "deleted": [entry ids], "chain_broken": [entry ids],
    "unsealed_older": n, "waiting": n, "last_sealed": {"id", "at"} or None}.
    """
    changed, deleted, broken = [], [], []
    checked, previous_id, previous = 0, None, None
    rows = (db.session.query(AuditSeal, AuditLog).outerjoin(AuditLog, AuditLog.id == AuditSeal.audit_id)
            .order_by(AuditSeal.audit_id).yield_per(batch))
    last = None
    for seal, entry in rows:
        checked += 1
        if seal.previous_id != previous_id:
            broken.append(seal.audit_id)          # a seal (and its entry) was taken out of the chain
        if entry is None:
            deleted.append(seal.audit_id)
        elif fingerprint(previous, entry) != seal.fingerprint:
            changed.append(seal.audit_id)
        previous_id, previous, last = seal.audit_id, seal.fingerprint, seal
    if last is not None:
        not_sealed = ~exists().where(AuditSeal.audit_id == AuditLog.id)
        unsealed_older = AuditLog.query.filter(AuditLog.id < last.audit_id, not_sealed).count()
        waiting = AuditLog.query.filter(AuditLog.id > last.audit_id).count()
    else:
        unsealed_older, waiting = 0, AuditLog.query.count()
    return {
        "ok": not (changed or deleted or broken or unsealed_older),
        "checked": checked,
        "changed": changed[:SHOW_AT_MOST], "deleted": deleted[:SHOW_AT_MOST], "chain_broken": broken[:SHOW_AT_MOST],
        "problems": len(changed) + len(deleted) + len(broken) + unsealed_older,
        "unsealed_older": unsealed_older,          # entries slipped in among sealed ones (or their seal removed)
        "waiting": waiting,                         # newest entries, sealed within a few minutes
        "last_sealed": {"id": last.audit_id, "at": last.sealed_at} if last else None,
    }
