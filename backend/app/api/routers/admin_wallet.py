"""Admin: the platform's revenue, what is owed to vendors and riders, and payout controls."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.errors import api_error
from app.core.rate_limit import rate_limit
from app.core.timeutil import utcnow
from app.core.uploads import private_dir, save_private_document
from app.db.session import get_db
from app.models.catalog import Vendor
from app.models.orders import Order, OrderStatus as S
from app.models.payments import Payment, PaymentPurpose, PaymentStatus
from app.models.riders import DeliveryRider
from app.models.user import User, UserRole
from app.models.wallet import LedgerEntry, LedgerKind as K, PayoutAccount, WalletAccount, WalletOwner, Withdrawal, WithdrawalStatus as W
from app.services import audit_service, finance_service as fs, payout_service as ps, wallet_service as ws
from app.services.payment_providers import get_provider

router = APIRouter(prefix="/admin/wallets", tags=["admin"], dependencies=[Depends(require_roles(UserRole.ADMIN))])
Admin = Depends(require_roles(UserRole.ADMIN))


def _sum(db: Session, *where) -> Decimal:
    return Decimal(db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(*where)))


@router.get("/overview")
def overview(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db)):
    """Where the money is. 'Platform' = your revenue; 'owed' = what vendors and riders have earned but not withdrawn."""
    now, since = utcnow(), utcnow() - __import__("datetime").timedelta(days=days)
    p = ws.platform_account(db)
    by_kind = {k.value: float(v) for k, v in db.execute(select(LedgerEntry.kind, func.sum(LedgerEntry.amount)).where(LedgerEntry.account_id == p.id, LedgerEntry.created_at >= since)
                                                         .group_by(LedgerEntry.kind))}
    revenue = {"vendor_commission": by_kind.get("ORDER_COMMISSION", 0.0), "rider_deduction": by_kind.get("DELIVERY_COMMISSION", 0.0),
               "withdrawal_fees": by_kind.get("WITHDRAWAL_FEE", 0.0), "coupons_funded_by_platform": by_kind.get("PLATFORM_DISCOUNT", 0.0),
               "cash_refusal_losses": by_kind.get("COD_REFUSED_LOSS", 0.0), "refund_clawbacks": by_kind.get("REFUND_REVERSAL", 0.0), "adjustments": by_kind.get("ADJUSTMENT", 0.0)}
    revenue["net_revenue"] = round(sum(revenue.values()), 2)
    owed = {}
    for owner in (WalletOwner.VENDOR, WalletOwner.RIDER):
        ids = [a for (a,) in db.execute(select(WalletAccount.id).where(WalletAccount.owner_type == owner))]
        bal = [ws.balances(db, i, now) for i in ids]
        owed[owner.value.lower() + "s"] = {"accounts": len(ids), "available": float(sum((b["available"] for b in bal if b["available"] > 0), Decimal(0))),
                                           "pending": float(sum((b["pending"] for b in bal if b["pending"] > 0), Decimal(0))),
                                           "owed_to_platform": float(sum((-b["total"] for b in bal if b["total"] < 0), Decimal(0)))}
    wd = {s.value: {"count": c, "amount": float(a)} for s, c, a in db.execute(select(Withdrawal.status, func.count(), func.coalesce(func.sum(Withdrawal.amount), 0)).group_by(Withdrawal.status))}
    cash = db.execute(select(WalletAccount.id, WalletAccount.rider_id).where(WalletAccount.owner_type == WalletOwner.RIDER)).all()
    holders = []
    for aid, rid in cash:
        c = ws.balances(db, aid, now)["cash_in_hand"]
        if c > 0:
            holders.append({"rider_id": rid, "name": db.get(DeliveryRider, rid).user.profile.full_name, "cash_in_hand": float(c)})
    active = [S.PAID, S.CONFIRMED, S.PREPARING, S.READY_FOR_PICKUP, S.RIDER_ASSIGNED, S.PICKED_UP, S.OUT_FOR_DELIVERY, S.RIDER_ARRIVED,
              S.RETURNED, S.ACCEPTED_RETURN, S.RETURN_DECLINED, S.RETURNED_TO_VENDOR]
    # What Paystack actually holds for orders still in progress: the verified payment amounts — a
    # payment can include an outstanding balance on top of the order total, so sum payments, not Order.total.
    in_progress = Decimal(db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).join(Order, Order.id == Payment.order_id)
                                               .where(Payment.status == PaymentStatus.SUCCESS, Order.payment_mode == "ONLINE",
                                                      Order.earnings_posted_at.is_(None), Order.status.in_(active))))
    # COD orders are settled in cash, never through Paystack: their ledger entries must not count
    # toward the expected Paystack balance (adjustments/withdrawals have order_id NULL: they still count).
    cod_orders = select(Order.id).where(Order.payment_mode == "COD")
    ledger_total = _sum(db, or_(LedgerEntry.order_id.is_(None), LedgerEntry.order_id.not_in(cod_orders)))
    # Money that reached Paystack outside completed-order earnings: standalone debt payments, and the
    # debt portion of order payments (the order.total part is already inside the ledger once completed).
    debt_collected = Decimal(db.scalar(select(func.coalesce(func.sum(Payment.amount), 0))
                                     .where(Payment.purpose == PaymentPurpose.DEBT, Payment.status == PaymentStatus.SUCCESS)))
    order_debt = Decimal(db.scalar(select(func.coalesce(func.sum(Payment.debt_amount), 0)).join(Order, Order.id == Payment.order_id)
                                                 .where(Payment.purpose == PaymentPurpose.ORDER, Payment.status == PaymentStatus.SUCCESS,
                                                        Order.payment_mode == "ONLINE", Order.earnings_posted_at.is_not(None),
                                                        Order.status != S.REFUNDED)))
    recent = db.execute(select(Order.id, Order.code, func.sum(LedgerEntry.amount)).join(LedgerEntry, LedgerEntry.order_id == Order.id).where(LedgerEntry.account_id == p.id)
                        .group_by(Order.id, Order.code).order_by(Order.id.desc()).limit(20)).all()
    try:
        paystack_available = float(get_provider().balance(db))
    except Exception:
        paystack_available = None                                   # Paystack unreachable: show liabilities only
    float_liab = ps.payout_liabilities(db)
    return {"days": days, "revenue": revenue, "owed": owed, "withdrawals": wd, "cash_with_riders": {"total": float(sum(h["cash_in_hand"] for h in holders)), "riders": holders},
            "paystack_float": {"available_balance": paystack_available,
                               **{k: float(v) for k, v in float_liab.items()},
                               "shortfall": float(max(float_liab["required"] - Decimal(str(paystack_available or 0)), 0)) if paystack_available is not None else None},
            "reconciliation": {"ledger_balance": float(ledger_total), "paid_orders_in_progress": float(in_progress),
                               "debt_payments_received": float(debt_collected + order_debt),
                               "expected_paystack_balance": float(ledger_total + in_progress + debt_collected + order_debt),
                               "note": "Roughly what your Paystack balance should be: completed online-order earnings still held in the system, paid orders not yet completed, and debt repayments received. Cash-on-delivery orders are settled in cash and aren't counted. Refunds paid out of Paystack, and Paystack's own fees, are not included."},
            "recent_orders": [{"order_id": i, "code": c, "platform_net": float(n)} for i, c, n in recent]}


def _owner_view(db: Session, acct: WalletAccount) -> dict:
    """Who is being paid: name, role, phone, and what they still owe the platform."""
    owner, user_id, _ = ps.owner_of(db, acct)
    u = db.get(User, user_id) if user_id else None
    if acct.owner_type == WalletOwner.VENDOR:
        name, phone = (owner.name if owner else "?"), (owner.phone if owner else None)
    else:
        name = owner.user.profile.full_name if owner and owner.user and owner.user.profile else "?"
        phone = owner.phone if owner else None
    bal = ws.balances(db, acct.id)
    owed = max(Decimal("0"), -bal["total"])
    return {"name": name, "role": acct.owner_type.value, "phone": phone,
            "email": u.email if u else None,
            "balance_before": float(bal["available"]),
            "owed_to_platform": float(owed), "cash_in_hand": float(bal["cash_in_hand"])}


@router.get("/withdrawals")
def withdrawals(status: str | None = None, owner_type: str | None = None,
               date_from: date | None = None, date_to: date | None = None,
               min_amount: Decimal | None = Query(None, ge=0), max_amount: Decimal | None = Query(None, ge=0),
               db: Session = Depends(get_db)):
    """Every vendor/rider payout request, filterable - the Withdrawal Management desk."""
    q_ = select(Withdrawal, WalletAccount).join(WalletAccount, WalletAccount.id == Withdrawal.account_id) \
        .where(Withdrawal.deleted_at.is_(None)).order_by(Withdrawal.id.desc()).limit(300)
    if status and status in W.__members__:
        q_ = q_.where(Withdrawal.status == W(status))
    if owner_type and owner_type.upper() in WalletOwner.__members__:
        q_ = q_.where(WalletAccount.owner_type == WalletOwner(owner_type.upper()))
    if date_from:
        q_ = q_.where(Withdrawal.requested_at >= datetime.combine(date_from, time.min, tzinfo=utcnow().tzinfo))
    if date_to:
        q_ = q_.where(Withdrawal.requested_at < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=utcnow().tzinfo))
    if min_amount is not None:
        q_ = q_.where(Withdrawal.amount >= min_amount)
    if max_amount is not None:
        q_ = q_.where(Withdrawal.amount <= max_amount)
    out, seen = [], {}
    for w, acct in db.execute(q_):
        if acct.id not in seen:
            seen[acct.id] = _owner_view(db, acct)
        ov = seen[acct.id]
        pa = db.get(PayoutAccount, w.payout_account_id)
        out.append({**ps.withdrawal_out(w),
                    "request_id": w.id, "owner": ov["name"], "owner_type": ov["role"], "phone": ov["phone"],
                    "balance_before": float(w.balance_before) if w.balance_before is not None else ov["balance_before"],
                    "owed_to_platform": ov["owed_to_platform"], "cash_in_hand": ov["cash_in_hand"],
                    "sends_to": f"{pa.provider_name or pa.provider_code} {ps.mask(pa.account_number)} ({pa.account_name})",
                    "payout_provider": pa.provider_name or pa.provider_code,
                    "payout_account_name": pa.account_name, "payout_account_masked": ps.mask(pa.account_number)})
    return out


@router.get("/withdrawals/{withdrawal_id}")
def withdrawal_detail(withdrawal_id: int, db: Session = Depends(get_db)):
    """Full detail for one request - including the UNMASKED payout destination the admin pays into."""
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    acct = db.get(WalletAccount, w.account_id)
    ov = _owner_view(db, acct)
    pa = db.get(PayoutAccount, w.payout_account_id)
    out = {**ps.withdrawal_out(w), **ov,
           "balance_before": float(w.balance_before) if w.balance_before is not None else ov["balance_before"],
           "admin_note": w.admin_note,
           "funds_available": float(fs.available_for_payouts(db, exclude_withdrawal_id=w.id)),
           "payout": {"type": pa.type.value, "provider_code": pa.provider_code, "provider_name": pa.provider_name,
                      "account_number": pa.account_number, "account_name": pa.account_name},
           "approved_by": _user_name(db, w.approved_by), "paid_by": _user_name(db, w.paid_by)}
    return out


def _user_name(db: Session, user_id) -> str | None:
    if user_id is None:
        return None
    u = db.get(User, user_id)
    return u.profile.full_name if u and u.profile else (u.email if u else None)


@router.post("/withdrawals/{withdrawal_id}/proof", dependencies=[Depends(rate_limit("wd_proof", 10, 300))])
async def withdrawal_proof(withdrawal_id: int, file: UploadFile = File(...), admin: User = Admin,
                           db: Session = Depends(get_db)):
    """Attach the MoMo/bank receipt for a manual payout (private file, admins only)."""
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    stored, _original = save_private_document(file)
    w.proof_url = f"upload:{stored}"
    audit_service.record(db, "withdrawal_proof_uploaded", admin.id, detail=f"{w.reference} {stored}")
    db.commit()
    return {"proof_url": w.proof_url}


@router.get("/withdrawals/{withdrawal_id}/proof-file")
def withdrawal_proof_file(withdrawal_id: int, db: Session = Depends(get_db)):
    w = db.get(Withdrawal, withdrawal_id)
    name = (w.proof_url or "")[7:] if w and (w.proof_url or "").startswith("upload:") else None
    path = private_dir() / name if name else None
    if path is None or not path.is_file():
        raise api_error(404, "not_found", "No receipt uploaded.")
    return FileResponse(path, filename=name)


class RejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/withdrawals/{withdrawal_id}/approve", dependencies=[Depends(rate_limit("wd_approve", 30, 60))])
def approve(withdrawal_id: int, background: BackgroundTasks, admin: User = Admin, db: Session = Depends(get_db)):
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    if ps.manual_mode():
        w = ps.review_approve(db, w, admin.id, background)      # manual: approved, admin still has to send the money
    else:
        w = ps.approve(db, w, admin.id, background)            # transfers: Paystack sends it
    db.commit()
    return ps.withdrawal_out(w)


class PaidIn(BaseModel):
    external_reference: str = Field(min_length=3, max_length=80)
    proof_url: str | None = Field(default=None, max_length=500)


@router.post("/withdrawals/{withdrawal_id}/processing", dependencies=[Depends(rate_limit("wd_processing", 30, 60))])
def processing(withdrawal_id: int, admin: User = Admin, db: Session = Depends(get_db)):
    """Manual payouts: the admin has started sending the money."""
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    w = ps.begin_processing(db, w, admin.id)
    db.commit()
    return ps.withdrawal_out(w)


@router.post("/withdrawals/{withdrawal_id}/paid", dependencies=[Depends(rate_limit("wd_paid", 30, 60))])
def paid(withdrawal_id: int, data: PaidIn, background: BackgroundTasks, admin: User = Admin, db: Session = Depends(get_db)):
    """Manual payouts: confirm the money ACTUALLY left the external account (reference required)."""
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    w = ps.confirm_paid(db, w, admin.id, data.external_reference, data.proof_url, background)
    db.commit()
    return ps.withdrawal_out(w)


class FailIn(BaseModel):
    reason: str = Field(default="", max_length=300)


@router.post("/withdrawals/{withdrawal_id}/fail", dependencies=[Depends(rate_limit("wd_fail", 30, 60))])
def fail(withdrawal_id: int, data: FailIn, background: BackgroundTasks, admin: User = Admin, db: Session = Depends(get_db)):
    """Manual payouts: the send failed - the reserved amount returns to the wallet."""
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    w = ps.mark_failed(db, w, admin.id, data.reason, background)
    db.commit()
    return ps.withdrawal_out(w)


@router.post("/withdrawals/{withdrawal_id}/reject", dependencies=[Depends(rate_limit("wd_reject", 30, 60))])
def reject(withdrawal_id: int, data: RejectIn, background: BackgroundTasks, admin: User = Admin, db: Session = Depends(get_db)):
    w = db.get(Withdrawal, withdrawal_id)
    if w is None:
        raise api_error(404, "not_found", "Withdrawal not found.")
    w = ps.reject(db, w, admin.id, data.reason, background)
    db.commit()
    return ps.withdrawal_out(w)


class AdjustIn(BaseModel):
    amount: Decimal = Field(decimal_places=2, ge=-100000, le=100000)
    reason: str = Field(min_length=5, max_length=200)


@router.post("/accounts/{account_id}/adjust", dependencies=[Depends(rate_limit("wd_adjust", 20, 60))])
def adjust(account_id: int, data: AdjustIn, admin: User = Admin, db: Session = Depends(get_db)):
    """A correction. Always needs a reason and is recorded in the audit log. (The only way to change a balance by hand.)"""
    a = db.get(WalletAccount, account_id)
    if a is None or a.owner_type == WalletOwner.PLATFORM or data.amount == 0:
        raise api_error(404, "not_found", "Wallet not found, or the amount is zero.")
    db.add(LedgerEntry(account_id=a.id, kind=K.ADJUSTMENT, amount=ws.q(data.amount), available_at=utcnow(), note=f"Admin adjustment: {data.reason}"[:200], meta={"admin": str(admin.id)}))
    audit_service.record(db, "wallet_adjusted", admin.id, detail=f"wallet={a.id} {data.amount} {data.reason[:100]}")
    db.commit()
    return {"account_id": a.id, "balance": {k: float(v) for k, v in ws.balances(db, a.id).items()}}
