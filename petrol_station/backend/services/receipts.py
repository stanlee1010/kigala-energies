"""Receipt files: cleaning photos, upload limits and removing uploads that were never used.

Security audit S-05: without limits, one login could upload 10 MB files without end and fill the
station computer's disk (stopping the system) or the online storage. Photos are re-saved without
their hidden details (phones store the GPS location where a photo was taken).
"""
import logging
import shutil
from datetime import timedelta
from io import BytesIO
from pathlib import Path

from flask import current_app
from sqlalchemy import func

from ..extensions import db
from ..models import Attachment, Expense, utcnow
from . import audit

log = logging.getLogger(__name__)

MAX_SIDE = 2400                # pixels: plenty to read a receipt
MAX_PIXELS = 50_000_000        # a "photo" bigger than this is refused (decompression bombs)
_SAVE = {"jpeg": ("JPEG", {"quality": 85, "optimize": True}), "png": ("PNG", {"optimize": True}),
         "webp": ("WEBP", {"quality": 85})}
# Saves made without internet are accepted for 3 days (routes/common.py); an unused upload is kept longer
# than that, so a receipt chosen offline is still there when its expense arrives.
UNUSED_AFTER = timedelta(days=4)


class ReceiptError(ValueError):
    """A receipt that cannot be accepted (the message is shown to the person)."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def _heic_reader():
    """Teach Pillow to read iPhone HEIC photos (pillow-heif). False when the package is missing."""
    try:
        from pillow_heif import register_heif_opener
    except ImportError:
        return False
    register_heif_opener()
    return True


def clean_photo(content, kind):
    """(content, kind) of a photo re-saved from its pixels only: turned the right way up, at most
    MAX_SIDE pixels, without location or other hidden details. iPhone HEIC photos become JPEG (the
    owner's choice, Dec 2026), so they open in every browser too. PDFs are kept as sent."""
    if kind == "heic":
        if not _heic_reader():
            raise ReceiptError("iPhone (HEIC) photos cannot be read here. Please send the receipt as a JPEG photo or PDF.")
        kind_out = "jpeg"
    elif kind in _SAVE:
        kind_out = kind
    else:
        return content, kind
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(BytesIO(content)) as img:
            if img.width * img.height > MAX_PIXELS:
                raise ReceiptError("That photo is far too large. Please take the photo again.")
            img = ImageOps.exif_transpose(img)
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            if kind_out == "jpeg" and img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            fmt, options = _SAVE[kind_out]
            out = BytesIO()
            img.save(out, fmt, **options)        # no exif/pnginfo passed on: hidden details are dropped
            return out.getvalue(), kind_out
    except ReceiptError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise ReceiptError("That photo could not be read. Please take the photo again.") from None


def check_limits(user, size):
    """Refuse an upload over the person's 24-hour limits, or when the station disk is nearly full."""
    cfg = current_app.config
    manager = user.is_manager or user.is_director
    most_files = cfg["MANAGER_UPLOADS_PER_DAY"] if manager else cfg["UPLOADS_PER_DAY"]
    most_mb = cfg["MANAGER_UPLOAD_MB_PER_DAY"] if manager else cfg["UPLOAD_MB_PER_DAY"]
    count, total = (db.session.query(func.count(Attachment.id), func.coalesce(func.sum(Attachment.size_bytes), 0))
                    .filter(Attachment.uploaded_by == user.id,
                            Attachment.created_at >= utcnow() - timedelta(hours=24)).one())
    if count >= most_files:
        raise ReceiptError(f"You have uploaded {count} files in the last 24 hours, the most allowed. "
                           "Save the expense without the photo, or try again later.", 429)
    if int(total) + size > most_mb * 1024 * 1024:
        raise ReceiptError(f"You have uploaded {most_mb} MB of files in the last 24 hours, the most allowed. "
                           "Save the expense without the photo, or try again later.", 429)
    if not cfg["VERCEL"]:
        folder = Path(cfg["UPLOAD_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free - size < cfg["MIN_FREE_DISK_MB"] * 1024 * 1024:
            log.error("Receipt refused: less than %s MB free on the upload disk", cfg["MIN_FREE_DISK_MB"])
            raise ReceiptError("The station computer is almost out of disk space, so the file was not saved. "
                               "Tell the manager.", 507)


def delete_file(stored_name):
    """Remove a stored receipt file (True when it is gone)."""
    try:
        if current_app.config["VERCEL"]:
            from vercel.blob import BlobNotFoundError, sync as blob
            try:
                blob.delete_blob(stored_name)
            except BlobNotFoundError:
                pass
        else:
            (Path(current_app.config["UPLOAD_DIR"]) / Path(stored_name).name).unlink(missing_ok=True)
        return True
    except Exception:
        log.exception("Could not delete unused receipt %s", stored_name)
        return False


def remove_unused(station_id, now=None, batch=200):
    """Delete uploads never attached to an expense (older than UNUSED_AFTER). Returns how many."""
    cutoff = (now or utcnow()) - UNUSED_AFTER
    used = db.session.query(Expense.receipt_attachment_id).filter(Expense.receipt_attachment_id.isnot(None))
    rows = (Attachment.query.filter(Attachment.station_id == station_id, Attachment.created_at < cutoff,
                                    Attachment.related_id.is_(None), Attachment.id.not_in(used))
            .order_by(Attachment.id).limit(batch).all())
    removed = 0
    for att in rows:
        if delete_file(att.stored_name):
            db.session.delete(att)
            removed += 1
    if removed:
        audit.log(station_id, None, "UNUSED RECEIPT UPLOADS REMOVED", "attachments", None, new={"files": removed},
                  reason=f"Uploaded more than {UNUSED_AFTER.days} days ago and never attached to an expense")
    return removed
