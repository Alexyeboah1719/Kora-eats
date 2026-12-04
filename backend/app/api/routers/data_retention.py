"""Data retention API endpoints."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, require_roles
from app.core.errors import api_error
from app.core.rate_limit import rate_limit
from app.core.timeutil import utcnow
from app.models.user import User, UserRole
from app.services import audit_service
from app.services.data_retention import (
    cleanup_expired_retention_data,
    permanently_delete_user,
    soft_delete_user,
)

router = APIRouter()

RETENTION_MONTHS = 6
Admin = Depends(require_roles(UserRole.ADMIN))


@router.post("/account/request-deletion", dependencies=[Depends(rate_limit("account_delete", 5, 3600))])
def request_account_deletion(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Request account deletion. Data is retained for 6 months before permanent deletion."""
    if current_user.deleted_at is not None:
        raise api_error(400, "already_deleted", "This account is already marked for deletion.")

    soft_delete_user(db, str(current_user.id))
    audit_service.record(db, "account_deletion_requested", current_user.id, detail="retention=6mo")
    db.commit()

    return {
        "message": f"Your account has been marked for deletion. Your data will be permanently deleted after {RETENTION_MONTHS} months.",
        "retention_months": RETENTION_MONTHS,
        "deleted_at": utcnow().isoformat(),
    }


@router.post("/admin/cleanup-retention", dependencies=[Depends(rate_limit("retention_admin", 10, 3600))])
def cleanup_retention(
    admin: User = Admin,
    db: Session = Depends(get_db),
):
    """Admin endpoint to clean up expired retention data."""
    deleted_count = cleanup_expired_retention_data(db)
    audit_service.record(db, "retention_cleanup", admin.id, detail=f"deleted={deleted_count}")
    db.commit()

    return {
        "message": f"Cleaned up {deleted_count} expired retention records.",
        "deleted_count": deleted_count,
    }


@router.post("/admin/permanent-delete-user/{user_id}", dependencies=[Depends(rate_limit("retention_admin", 10, 3600))])
def permanent_delete_user_admin(
    user_id: str,
    admin: User = Admin,
    db: Session = Depends(get_db),
):
    """Admin endpoint to permanently delete a user immediately (GDPR right to be forgotten)."""
    permanently_delete_user(db, user_id)
    audit_service.record(db, "user_permanently_deleted", admin.id, detail=f"target={user_id}")
    db.commit()

    return {
        "message": f"User {user_id} has been marked for permanent deletion.",
    }
