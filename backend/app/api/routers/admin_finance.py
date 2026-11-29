"""Admin financial management: the Admin Payout Wallet, Paystack settlement
reconciliation, the unified transaction feed, CSV reports, commission debts and
cash reconciliation. Everything here is internal accounting on top of verified
payment records - it never pretends to be a Paystack balance.
"""
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.errors import api_error
from app.core.money import cedis
from app.core.rate_limit import rate_limit
from app.db.session import get_db
from app.models.finance import PaystackSettlement, SettlementStatus
from app.models.riders import DeliveryRider
from app.models.user import User, UserRole
from app.services import audit_service, debt_service, finance_service as fs

router = APIRouter(prefix="/admin/finance", tags=["admin"], dependencies=[Depends(require_roles(UserRole.ADMIN))])
Admin = Depends(require_roles(UserRole.ADMIN))


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    """The Admin Payout Wallet: every balance and obligation in one place."""
    return fs.overview(db)


@router.get("/transactions")
def transactions(kind: str | None = Query(None, pattern="^(PAYMENT|SETTLEMENT|WITHDRAWAL|REFUND|CASH_REMITTANCE)$"),
                 days: int = Query(30, ge=1, le=365), limit: int = Query(100, ge=1, le=500),
                 offset: int = Query(0, ge=0), db: Session = Depends(get_db)):
    return fs.transactions(db, kind=kind, days=days, limit=limit, offset=offset)


@router.get("/expected-settlement")
def expected_settlement(db: Session = Depends(get_db)):
    """Verified Paystack payments not yet covered by a settlement - what should arrive next."""
    return fs.expected_unsettled(db)


# ------------------------------------------------------------------ settlements
class SettlementIn(BaseModel):
    reference: str = Field(min_length=3, max_length=60)
    settlement_date: date
    actual_amount: Decimal = Field(ge=0, le=10_000_000, decimal_places=2)
    fees: Decimal = Field(default=Decimal("0"), ge=0, le=1_000_000, decimal_places=2)
    notes: str | None = Field(default=None, max_length=300)
    payment_ids: list[int] | None = None            # empty = all unreconciled payments up to the date


@router.get("/settlements")
def settlements(db: Session = Depends(get_db)):
    return [fs.settlement_out(s) for s in db.scalars(
        select(PaystackSettlement).order_by(PaystackSettlement.id.desc()).limit(200))]


@router.post("/settlements", status_code=201, dependencies=[Depends(rate_limit("fin_settlement", 20, 60))])
def create_settlement(data: SettlementIn, admin: User = Admin, db: Session = Depends(get_db)):
    s = fs.create_settlement(db, reference=data.reference, settlement_date=data.settlement_date,
                             actual_amount=data.actual_amount, fees=data.fees, notes=data.notes,
                             admin_id=admin.id, payment_ids=data.payment_ids)
    db.commit()
    return fs.settlement_out(s)


@router.get("/settlements/{settlement_id}")
def settlement_detail(settlement_id: int, db: Session = Depends(get_db)):
    s = db.get(PaystackSettlement, settlement_id)
    if s is None:
        raise api_error(404, "not_found", "Settlement not found.")
    out = fs.settlement_out(s)
    from app.models.finance import SettlementTransaction
    from app.models.payments import Payment
    out["payments"] = [{"payment_id": t.payment_id, "amount": float(t.amount),
                        "reference": p.reference if (p := db.get(Payment, t.payment_id)) else None}
                       for t in db.scalars(select(SettlementTransaction)
                                           .where(SettlementTransaction.settlement_id == s.id)
                                           .order_by(SettlementTransaction.id)).all()]
    return out


class SettlementStatusIn(BaseModel):
    status: str
    note: str | None = Field(default=None, max_length=300)


@router.post("/settlements/{settlement_id}/status", dependencies=[Depends(rate_limit("fin_settle_status", 30, 60))])
def settlement_status(settlement_id: int, data: SettlementStatusIn, admin: User = Admin,
                      db: Session = Depends(get_db)):
    s = db.get(PaystackSettlement, settlement_id)
    if s is None:
        raise api_error(404, "not_found", "Settlement not found.")
    try:
        st = SettlementStatus(data.status)
    except ValueError:
        raise api_error(422, "bad_status", "Status must be PENDING, SETTLED, PARTIALLY_SETTLED, RECONCILIATION_REQUIRED or DISPUTED.")
    fs.set_settlement_status(db, s, st, admin.id, data.note)
    db.commit()
    return fs.settlement_out(s)


# ------------------------------------------------------------------ debts & cash
@router.get("/debts")
def debts(db: Session = Depends(get_db)):
    """Commission debts (COD pickup) and COD cash still in riders' hands."""
    return {"commission_debts": fs.commission_debts(db), "rider_cash": fs.rider_cash(db)}


class RemitIn(BaseModel):
    rider_id: int
    amount: Decimal = Field(gt=0, le=1_000_000, decimal_places=2)
    reference: str = Field(min_length=3, max_length=60)
    note: str | None = Field(default=None, max_length=200)


@router.post("/cash-remittances", status_code=201, dependencies=[Depends(rate_limit("fin_remit", 30, 60))])
def record_remittance(data: RemitIn, admin: User = Admin, db: Session = Depends(get_db)):
    """Record cash / MoMo a rider physically handed over outside Paystack."""
    rider = db.get(DeliveryRider, data.rider_id)
    if rider is None:
        raise api_error(404, "not_found", "Rider not found.")
    rem = fs.record_cash_remittance(db, rider, data.amount, data.reference, admin.id, data.note)
    db.commit()
    return {"id": rem.id, "rider_id": rem.rider_id, "amount": float(rem.amount), "reference": rem.reference,
            "created_at": rem.created_at.isoformat()}


@router.get("/rider-cash/{rider_id}")
def rider_cash_detail(rider_id: int, db: Session = Depends(get_db)):
    """Order-level COD cash reconciliation for one rider: collected amounts, the
    food/delivery split, vendor earnings, rider gross/commission/net, what they must
    remit, what they already remitted, and the outstanding balance."""
    out = fs.rider_cash_detail(db, rider_id)
    if out is None:
        raise api_error(404, "not_found", "Rider not found.")
    return out


@router.get("/cash-remittances")
def remittances(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    from app.models.finance import CashRemittance
    out = []
    for c in db.scalars(select(CashRemittance).order_by(CashRemittance.id.desc()).limit(limit)):
        r = db.get(DeliveryRider, c.rider_id)
        out.append({"id": c.id, "rider_id": c.rider_id,
                    "rider_name": r.user.profile.full_name if r and r.user and r.user.profile else "?",
                    "amount": float(c.amount), "reference": c.reference, "method": c.method,
                    "note": c.note, "created_at": c.created_at.isoformat()})
    return out


# ------------------------------------------------------------------ customer no-show debts
@router.get("/customer-debts")
def customer_debts(db: Session = Depends(get_db)):
    """Money customers owe KORA EATS for orders that were never delivered (COD no-shows/refusals).
    Outstanding is a live sum; repayments show every payment that reduced it."""
    rows = debt_service.admin_list(db)
    outstanding = sum(r["outstanding"] for r in rows)
    repaid = sum(max(r["amount"] - r["outstanding"], 0.0) for r in rows)
    return {"total_outstanding": round(outstanding, 2), "total_repaid": round(repaid, 2),
            "customers_owing": len({r["customer_id"] for r in rows if r["outstanding"] > 0}),
            "debts": rows}


class DebtAdjustIn(BaseModel):
    new_amount: Decimal = Field(ge=0, le=100000, decimal_places=2)
    note: str = Field(min_length=3, max_length=200)


@router.post("/customer-debts/{debt_id}/adjust", dependencies=[Depends(rate_limit("fin_debt_adj", 20, 60))])
def customer_debt_adjust(debt_id: int, data: DebtAdjustIn, admin: User = Admin, db: Session = Depends(get_db)):
    """Correct or write off a customer debt (e.g. the customer did pay, or the claim was wrong)."""
    d = debt_service.admin_adjust(db, debt_id, admin.id, data.new_amount, data.note)
    audit_service.record(db, "customer_debt_adjusted", admin.id,
                         detail=f"debt={debt_id} order={d.order_code} new_total={d.amount} note={data.note[:80]}")
    db.commit()
    return {"id": d.id, "amount": float(d.amount), "outstanding": float(debt_service.outstanding_of(d))}


# ------------------------------------------------------------------ reports
@router.get("/reports/{kind}.csv")
def report(kind: str, days: int = Query(30, ge=1, le=3650), group: str = Query("day", pattern="^(day|week|month)$"),
           db: Session = Depends(get_db)):
    """CSV export built only from verified financial records."""
    csv_text = fs.report_csv(db, kind, days, group)
    audit_service.record(db, "finance_report_exported", None, detail=f"{kind} {days}d {group} csv")
    db.commit()
    return Response(csv_text, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="kora-{kind}-{days}d.csv"'})


@router.get("/reports/{kind}.xlsx")
def report_xlsx(kind: str, days: int = Query(30, ge=1, le=3650), group: str = Query("day", pattern="^(day|week|month)$"),
                db: Session = Depends(get_db)):
    """The same verified-records report as an Excel workbook."""
    data = fs.report_xlsx(db, kind, days, group)
    audit_service.record(db, "finance_report_exported", None, detail=f"{kind} {days}d {group} xlsx")
    db.commit()
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="kora-{kind}-{days}d.xlsx"'})
