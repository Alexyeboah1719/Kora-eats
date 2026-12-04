"""Abuse & anomaly detection, run by the scheduler every cycle.

Scans the last WINDOW of audit/request logs for attack signatures and pings every
active admin (in-app + push) when something crosses a threshold. Each (kind, subject)
alert fires at most once per COOLDOWN — dedup is an `abuse_alert` audit row, so it
survives restarts and works across workers.

Detections:
  login_failures:<ip>   brute force / credential stuffing — many failed logins, or
                        many DISTINCT emails failing, from one IP
  error_spike           5xx storm — server errors above BOTH an absolute floor and a
                        share of traffic (avoids alerting on a quiet night)
  scraper:<ip>          one IP pulling far more requests than a human can
  scraper_path:<ip>:<path>  one IP hammering a single endpoint (targeted scraping)
"""
import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models.audit import AuditLog
from app.models.monitoring import RequestLog
from app.models.user import User, UserRole
from app.services import audit_service, notification_service as ns

logger = logging.getLogger(__name__)

WINDOW = timedelta(minutes=15)
COOLDOWN = timedelta(hours=6)

FAILED_LOGINS_PER_IP = 20        # total failed logins from one IP in the window
DISTINCT_EMAILS_PER_IP = 8       # ...or this many different accounts tried (stuffing)
SERVER_ERRORS = 20               # absolute floor before the ratio matters
SERVER_ERROR_RATIO = 0.05        # ...and this share of all requests in the window
REQUESTS_PER_IP = 800            # ~53/min sustained — far beyond human browsing
REQUESTS_PER_IP_PATH = 300       # one endpoint hammered by one IP


def _admins(db: Session) -> list:
    return list(db.scalars(select(User.id).where(User.role == UserRole.ADMIN, User.is_active.is_(True))))


def _alerted_recently(db: Session, key: str) -> bool:
    since = utcnow() - COOLDOWN
    prefix = key + " —"
    return any(d and d.startswith(prefix) for d in db.scalars(select(AuditLog.detail).where(
        AuditLog.action == "abuse_alert", AuditLog.created_at >= since)).all())


def _alert(db: Session, key: str, title: str, body: str) -> bool:
    """Record + notify once per cooldown. Returns True when an alert actually fired."""
    if _alerted_recently(db, key):
        return False
    audit_service.record(db, "abuse_alert", None, detail=f"{key} — {title}: {body}"[:255])
    for uid in _admins(db):
        ns.notify(db, uid, "security_alert", title, body, "/admin/dashboard.html#reports")
    logger.warning("abuse alert: %s — %s", key, body)
    return True


def _failed_login_bursts(db: Session) -> int:
    since = utcnow() - WINDOW
    rows = db.execute(select(AuditLog.ip_address, AuditLog.detail, func.count())
                      .where(AuditLog.action == "login_failed", AuditLog.ip_address.is_not(None),
                             AuditLog.created_at >= since)
                      .group_by(AuditLog.ip_address, AuditLog.detail)).all()
    per_ip: dict[str, list] = {}
    for ip, detail, n in rows:
        per_ip.setdefault(ip, []).append((detail or "", n))
    fired = 0
    for ip, items in per_ip.items():
        total = sum(n for _, n in items)
        distinct = len({d for d, _ in items if d})
        if total >= FAILED_LOGINS_PER_IP or distinct >= DISTINCT_EMAILS_PER_IP:
            fired += _alert(db, f"login_failures:{ip}", "Possible credential attack",
                            f"{ip} failed {total} logins across {distinct} accounts in {int(WINDOW.total_seconds() // 60)} min. "
                            "Check Reports & audit for the targeted emails.")
    return fired


def _traffic_anomalies(db: Session) -> int:
    since = utcnow() - WINDOW
    fired = 0

    total = db.scalar(select(func.count()).select_from(RequestLog).where(RequestLog.created_at >= since)) or 0
    errors = db.scalar(select(func.count()).select_from(RequestLog).where(
        RequestLog.created_at >= since, RequestLog.status_code >= 500)) or 0
    if total and errors >= SERVER_ERRORS and errors / total > SERVER_ERROR_RATIO:
        fired += _alert(db, "error_spike", "Error spike detected",
                        f"{errors} server errors out of {total} requests in {int(WINDOW.total_seconds() // 60)} min "
                        f"({errors / total:.0%}). Check Monitoring for the failing endpoints.")

    for ip, n in db.execute(select(RequestLog.ip_address, func.count())
                            .where(RequestLog.created_at >= since, RequestLog.ip_address.is_not(None))
                            .group_by(RequestLog.ip_address)).all():
        if n >= REQUESTS_PER_IP:
            fired += _alert(db, f"scraper:{ip}", "Unusual traffic volume",
                            f"{ip} made {n} API requests in {int(WINDOW.total_seconds() // 60)} min.")

    for ip, path, n in db.execute(select(RequestLog.ip_address, RequestLog.path, func.count())
                                    .where(RequestLog.created_at >= since, RequestLog.ip_address.is_not(None))
                                    .group_by(RequestLog.ip_address, RequestLog.path)).all():
        if n >= REQUESTS_PER_IP_PATH:
            fired += _alert(db, f"scraper_path:{ip}:{path}", "Endpoint being hammered",
                            f"{ip} hit {path} {n} times in {int(WINDOW.total_seconds() // 60)} min.")
    return fired


def scan(db: Session) -> int:
    """One detection pass. Returns the number of NEW alerts fired (for the scheduler log)."""
    try:
        fired = _failed_login_bursts(db) + _traffic_anomalies(db)
        if fired:
            db.commit()
        return fired
    except Exception:
        db.rollback()
        logger.exception("abuse scan failed")
        return 0
