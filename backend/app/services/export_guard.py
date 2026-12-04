"""Export monitoring: every bulk data export is audited with who/what/how-many rows,
and unusually heavy export behaviour raises an alert the admins can see."""
import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models.audit import AuditLog
from app.models.user import User, UserRole
from app.services import audit_service, notification_service as ns

logger = logging.getLogger(__name__)

HOURLY_EXPORT_LIMIT = 30     # one admin exporting more than this in an hour is unusual
LARGE_EXPORT_ROWS = 50_000   # a single export bigger than this is unusual


def record_export(db: Session, admin: User, kind: str, fmt: str, rows: int | None = None) -> None:
    """Audit one export, then check whether this admin's recent export volume is abnormal.
    The caller commits."""
    detail = f"{kind}.{fmt}" + (f" rows={rows}" if rows is not None else "")
    audit_service.record(db, "data_exported", admin.id, detail=detail[:255])
    db.flush()  # sessions run autoflush=False; the hourly count below must see this row

    since = utcnow() - timedelta(hours=1)
    hourly = db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.action == "data_exported", AuditLog.user_id == admin.id, AuditLog.created_at >= since)) or 0
    unusual = hourly > HOURLY_EXPORT_LIMIT or (rows is not None and rows > LARGE_EXPORT_ROWS)
    if unusual:
        audit_service.record(db, "export_volume_alert", admin.id,
                             detail=f"{admin.email} exported {hourly}x in 1h, last={detail[:150]}")
        for other in db.scalars(select(User.id).where(User.role == UserRole.ADMIN, User.is_active.is_(True))).all():
            ns.notify(db, other, "export_alert", "Unusual export activity",
                      f"{admin.email} has run {hourly} exports in the last hour"
                      + (f" (latest: {kind}.{fmt}, {rows:,} rows)." if rows else "."),
                      "/admin/dashboard.html#reports")
        logger.warning("unusual export volume: admin=%s hourly=%s kind=%s rows=%s", admin.email, hourly, kind, rows)
