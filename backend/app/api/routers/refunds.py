"""Customer refund requests (/refunds) and the admin refund desk (/admin/refunds).

Customers ask for money back on their own orders; admins review, approve (full or
partial), and either let Paystack return it to the original payment method or send it
by hand and record the reference. See app/services/refund_service.py for the rules.
"""
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.errors import api_error
from app.core.rate_limit import rate_limit
from app.core.uploads import private_dir, save_private_document
from app.db.session import get_db
from app.models.finance import REFUND_REASON_LABELS, RefundReason, RefundRequest, RefundStatus
from app.models.orders import Order
from app.models.user import User, UserRole
from app.services import refund_service as rs

router = APIRouter(prefix="/refunds", tags=["refunds"])
admin_router = APIRouter(prefix="/admin/refunds", tags=["admin"],
                         dependencies=[Depends(require_roles(UserRole.ADMIN))])
Admin = Depends(require_roles(UserRole.ADMIN))


@router.get("/reasons")
def reasons():
    return [{"id": k, "label": v} for k, v in REFUND_REASON_LABELS.items()]


@router.get("")
def mine(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return rs.my_requests(db, user)


@router.post("", status_code=201, dependencies=[Depends(rate_limit("refund_create", 10, 300))])
async def create(order_id: int = Form(...), reason: str = Form(...), explanation: str | None = Form(None),
                 amount: str | None = Form(None), payout_type: str | None = Form(None),
                 provider_code: str | None = Form(None), account_number: str | None = Form(None),
                 account_name: str | None = Form(None), provider_name: str | None = Form(None),
                 evidence: UploadFile | None = File(None),
                 background: BackgroundTasks = BackgroundTasks(),
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Ask for a refund. For cash orders `payout_*` fields say where to send the money."""
    evidence_name = None
    if evidence is not None and evidence.filename:
        stored, _original = save_private_document(evidence)
        evidence_name = stored
    payout = None
    if account_number:
        payout = {"type": payout_type or "MOBILE_MONEY", "provider_code": provider_code or "",
                  "provider_name": provider_name or "", "account_number": account_number,
                  "account_name": account_name or ""}
    try:
        amt = Decimal(amount) if amount else None
    except Exception:
        raise api_error(422, "bad_amount", "Enter a valid amount.")
    r = rs.create_request(db, user, order_id=order_id, reason=reason, explanation=explanation,
                          amount=amt, payout=payout, evidence_name=evidence_name, background=background)
    db.commit()
    return rs.request_out(r)


@router.get("/{refund_id}")
def detail(refund_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return rs.request_out(rs.get_mine(db, user, refund_id))


@router.post("/{refund_id}/cancel", dependencies=[Depends(rate_limit("refund_cancel", 20, 300))])
def cancel(refund_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    r = rs.cancel(db, rs.get_mine(db, user, refund_id), user)
    db.commit()
    return rs.request_out(r)


# ------------------------------------------------------------------ admin desk
@admin_router.get("")
def admin_list(status: str | None = None, reason: str | None = None, days: int = 30,
               db: Session = Depends(get_db)):
    from app.core.timeutil import utcnow
    from datetime import timedelta
    q = select(RefundRequest).order_by(RefundRequest.id.desc()).limit(200)
    if status:
        try:
            q = q.where(RefundRequest.status == RefundStatus(status))
        except ValueError:
            pass
    if reason:
        try:
            q = q.where(RefundRequest.reason == RefundReason(reason))
        except ValueError:
            pass
    since = utcnow() - timedelta(days=min(max(days, 1), 365))
    q = q.where(RefundRequest.created_at >= since)
    return [rs.admin_out(db, r) for r in db.scalars(q)]


@admin_router.get("/{refund_id}")
def admin_detail(refund_id: int, db: Session = Depends(get_db)):
    r = db.get(RefundRequest, refund_id)
    if r is None:
        raise api_error(404, "not_found", "Refund request not found.")
    return rs.admin_out(db, r)


@admin_router.get("/{refund_id}/evidence")
def evidence(refund_id: int, db: Session = Depends(get_db)):
    r = db.get(RefundRequest, refund_id)
    if r is None or not r.evidence_name or not (private_dir() / r.evidence_name).is_file():
        raise api_error(404, "not_found", "No evidence uploaded.")
    return FileResponse(private_dir() / r.evidence_name, filename=r.evidence_name)


class ApproveIn(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, le=1_000_000, decimal_places=2)


@admin_router.post("/{refund_id}/approve", dependencies=[Depends(rate_limit("rf_approve", 30, 60))])
def approve(refund_id: int, data: ApproveIn | None = None, background: BackgroundTasks = BackgroundTasks(),
            admin: User = Admin, db: Session = Depends(get_db)):
    r = rs.approve(db, db.get(RefundRequest, refund_id) or _nf(), admin, data.amount if data else None, background)
    db.commit()
    return rs.admin_out(db, r)


def _nf():
    raise api_error(404, "not_found", "Refund request not found.")


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@admin_router.post("/{refund_id}/reject", dependencies=[Depends(rate_limit("rf_reject", 30, 60))])
def reject(refund_id: int, data: ReasonIn, background: BackgroundTasks = BackgroundTasks(),
           admin: User = Admin, db: Session = Depends(get_db)):
    r = db.get(RefundRequest, refund_id) or _nf()
    r = rs.reject(db, r, admin, data.reason, background)
    db.commit()
    return rs.admin_out(db, r)


class PaidIn(BaseModel):
    external_reference: str = Field(min_length=3, max_length=80)
    proof_url: str | None = Field(default=None, max_length=500)


@admin_router.post("/{refund_id}/manual-paid", dependencies=[Depends(rate_limit("rf_manual_paid", 30, 60))])
def manual_paid(refund_id: int, data: PaidIn, background: BackgroundTasks = BackgroundTasks(),
                admin: User = Admin, db: Session = Depends(get_db)):
    """Confirm a MANUAL refund was actually sent (reference required)."""
    r = db.get(RefundRequest, refund_id) or _nf()
    r = rs.mark_manual_paid(db, r, admin, data.external_reference, data.proof_url, background)
    db.commit()
    return rs.admin_out(db, r)


class FailIn(BaseModel):
    reason: str = Field(default="", max_length=300)


@admin_router.post("/{refund_id}/fail", dependencies=[Depends(rate_limit("rf_fail", 30, 60))])
def fail(refund_id: int, data: FailIn, background: BackgroundTasks = BackgroundTasks(),
         admin: User = Admin, db: Session = Depends(get_db)):
    r = db.get(RefundRequest, refund_id) or _nf()
    r = rs.mark_failed(db, r, admin, data.reason, background)
    db.commit()
    return rs.admin_out(db, r)


class SwitchIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@admin_router.post("/{refund_id}/switch-manual", dependencies=[Depends(rate_limit("rf_switch", 20, 60))])
def switch_manual(refund_id: int, data: SwitchIn, background: BackgroundTasks = BackgroundTasks(),
                  admin: User = Admin, db: Session = Depends(get_db)):
    """Paystack could not complete the refund: pay it by hand instead (verified first)."""
    r = db.get(RefundRequest, refund_id) or _nf()
    r = rs.switch_to_manual(db, r, admin, data.reason, background)
    db.commit()
    return rs.admin_out(db, r)
