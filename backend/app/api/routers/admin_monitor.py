"""Admin monitoring: request tracking and app/system performance."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.db.session import get_db
from app.models.user import User, UserRole
from app.services import monitor_service

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_roles(UserRole.ADMIN))])


@router.get("/performance")
def performance(hours: int = Query(24, ge=1, le=720), db: Session = Depends(get_db)):
    """Traffic, latency and error stats for the window, plus host CPU/memory/disk."""
    return monitor_service.performance(db, hours)


@router.get("/request-logs")
def request_logs(limit: int = Query(100, le=500), offset: int = Query(0, ge=0),
                 q: str | None = Query(None, max_length=120), path: str | None = Query(None, max_length=120),
                 status: str | None = Query(None, max_length=8), user_id: str | None = Query(None, max_length=40),
                 db: Session = Depends(get_db)):
    """Every API request: who (user/role), which endpoint, status, duration, IP, when."""
    rows, total = monitor_service.request_log_page(db, limit=limit, offset=offset, q=q, path=path,
                                                   status=status, user_id=user_id)
    return {"rows": rows, "total": total}
