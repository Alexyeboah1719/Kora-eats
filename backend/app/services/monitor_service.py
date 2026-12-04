"""Request tracking + performance stats for the admin Monitoring dashboard.

Every API request is written to `request_logs` by the request-log middleware
(who, what endpoint, status, how long). The admin endpoints aggregate that table
and add host stats (CPU/memory/disk) via psutil when it's installed."""
import logging
import uuid
from datetime import timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.db import session as db_session
from app.models.monitoring import RequestLog
from app.models.user import User

logger = logging.getLogger(__name__)

SLOW_MS = 2000          # matches the middleware's slow-request warning
SERIES_MINUTES = 60


def record_request(*, request_id: str, user_id, role: str | None, method: str, path: str,
                   status_code: int, duration_ms: float, ip: str | None) -> None:
    """Persist one request row. Called from the middleware via asyncio.to_thread; never raises."""
    try:
        with db_session.SessionLocal() as db:
            db.add(RequestLog(request_id=request_id, user_id=user_id, role=role, method=method, path=path,
                              status_code=status_code, duration_ms=int(duration_ms), ip_address=ip))
            db.commit()
    except Exception:
        logger.warning("could not write request_logs row", exc_info=True)


def _scalar(db: Session, stmt) -> int:
    return int(db.scalar(stmt) or 0)


def request_log_page(db: Session, *, limit: int, offset: int, q: str | None, path: str | None,
                     status: str | None, user_id) -> tuple[list[dict], int]:
    """Recent requests, newest first, with the caller's email. `q` matches email or path."""
    stmt = select(RequestLog, User.email).outerjoin(User, User.id == RequestLog.user_id)
    count_stmt = select(func.count(RequestLog.id)).select_from(RequestLog).outerjoin(User, User.id == RequestLog.user_id)
    if q:
        like = f"%{q.strip()}%"
        cond = (User.email.ilike(like)) | (RequestLog.path.ilike(like))
        stmt, count_stmt = stmt.where(cond), count_stmt.where(cond)
    if path:
        stmt, count_stmt = stmt.where(RequestLog.path.ilike(f"%{path.strip()}%")), count_stmt.where(RequestLog.path.ilike(f"%{path.strip()}%"))
    if user_id:
        try:
            uid = uuid.UUID(str(user_id))
            stmt, count_stmt = stmt.where(RequestLog.user_id == uid), count_stmt.where(RequestLog.user_id == uid)
        except ValueError:
            pass
    if status:
        s = status.strip()
        if s.endswith("xx") and s[0] in "12345":
            lo, hi = int(s[0]) * 100, int(s[0]) * 100 + 99
            stmt, count_stmt = stmt.where(RequestLog.status_code.between(lo, hi)), count_stmt.where(RequestLog.status_code.between(lo, hi))
        elif s.isdigit():
            stmt, count_stmt = stmt.where(RequestLog.status_code == int(s)), count_stmt.where(RequestLog.status_code == int(s))
    total = _scalar(db, count_stmt)
    rows = db.execute(stmt.order_by(RequestLog.id.desc()).limit(limit).offset(offset)).all()
    return [{"id": r.id, "at": r.created_at.isoformat(), "request_id": r.request_id, "user": email, "role": r.role,
             "method": r.method, "path": r.path, "status": r.status_code, "ms": r.duration_ms, "ip": r.ip_address}
            for r, email in rows], total


def performance(db: Session, hours: int = 24) -> dict:
    since = utcnow() - timedelta(hours=max(1, min(hours, 24 * 30)))
    w = RequestLog.created_at >= since

    minute = func.date_trunc("minute", RequestLog.created_at)
    totals = db.execute(select(
        func.count(),
        func.avg(RequestLog.duration_ms),
        func.percentile_cont(0.95).within_group(RequestLog.duration_ms),
        func.max(RequestLog.duration_ms),
        func.coalesce(func.sum(case((RequestLog.status_code >= 500, 1), else_=0)), 0),
        func.coalesce(func.sum(case((RequestLog.status_code.between(400, 499), 1), else_=0)), 0),
        func.coalesce(func.sum(case((RequestLog.duration_ms > SLOW_MS, 1), else_=0)), 0),
    ).where(w)).one()

    series = db.execute(
        select(minute.label("minute"), func.count(),
               func.coalesce(func.sum(case((RequestLog.status_code >= 500, 1), else_=0)), 0))
        .where(RequestLog.created_at >= utcnow() - timedelta(minutes=SERIES_MINUTES))
        .group_by(minute).order_by(minute)
    ).all()

    top_paths = db.execute(
        select(RequestLog.method, RequestLog.path, func.count(), func.avg(RequestLog.duration_ms),
               func.coalesce(func.sum(case((RequestLog.status_code >= 500, 1), else_=0)), 0))
        .where(w).group_by(RequestLog.method, RequestLog.path)
        .order_by(func.count().desc()).limit(10)
    ).all()

    top_users = db.execute(
        select(User.email, func.count(), func.coalesce(func.sum(case((RequestLog.status_code >= 500, 1), else_=0)), 0))
        .join(RequestLog, RequestLog.user_id == User.id).where(w)
        .group_by(User.email).order_by(func.count().desc()).limit(10)
    ).all()

    unauthenticated = _scalar(db, select(func.count()).select_from(RequestLog).where(w, RequestLog.user_id.is_(None)))

    return {
        "window_hours": hours,
        "totals": {"requests": totals[0], "avg_ms": round(totals[1] or 0, 1), "p95_ms": round(float(totals[2] or 0), 1),
                   "max_ms": totals[3] or 0, "errors_5xx": totals[4], "errors_4xx": totals[5],
                   "slow_requests": totals[6], "anonymous": unauthenticated},
        "series": [{"minute": m.isoformat(), "count": c, "errors": e} for m, c, e in series],
        "top_paths": [{"method": m, "path": p, "count": c, "avg_ms": round(float(a or 0), 1), "errors": e}
                      for m, p, c, a, e in top_paths],
        "top_users": [{"email": em, "count": c, "errors": e} for em, c, e in top_users],
        "system": system_stats(),
    }


def prune_request_logs(db: Session, days: int = 30, batch: int = 10000) -> int:
    """request_logs grows with every API call — keep the newest `days` days, in batches."""
    cutoff = utcnow() - timedelta(days=days)
    ids = db.scalars(select(RequestLog.id).where(RequestLog.created_at < cutoff).limit(batch)).all()
    if ids:
        db.execute(delete(RequestLog).where(RequestLog.id.in_(ids)))
        db.commit()
    return len(ids)


def system_stats() -> dict | None:
    """Host/app resource usage. None when psutil isn't available."""
    try:
        import psutil
    except ImportError:
        return None
    try:
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        proc = psutil.Process()
        load = None
        try:
            load = [round(x, 2) for x in psutil.getloadavg()]
        except (AttributeError, OSError):
            pass
        return {"cpu_percent": psutil.cpu_percent(interval=0.2), "memory_percent": mem.percent,
                "memory_used_mb": round(mem.used / 1e6), "memory_total_mb": round(mem.total / 1e6),
                "disk_percent": disk.percent, "app_rss_mb": round(proc.memory_info().rss / 1e6, 1),
                "load_avg": load}
    except Exception:
        logger.warning("system stats failed", exc_info=True)
        return None
