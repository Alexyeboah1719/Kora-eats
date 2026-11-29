"""Wallet and payouts for vendors and riders (same screens, two owners)."""
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.routers.payments import KEY_RE
from app.api.routers.rider import require_rider
from app.api.routers.vendor import require_vendor
from app.core.errors import api_error
from app.core.rate_limit import rate_limit
from app.db.session import get_db
from app.models.catalog import Vendor
from app.models.riders import DeliveryRider
from app.models.wallet import WalletAccount, Withdrawal, WithdrawalStatus as W
from app.services import payout_service as ps, wallet_service as ws
from app.services.payment_providers import MOMO_PROVIDERS, ProviderError, get_provider


class PayoutAccountIn(BaseModel):
    type: Literal["MOBILE_MONEY", "BANK"]
    provider_code: str = Field(min_length=1, max_length=20)          # MTN / VOD / ATL, or a bank code
    account_number: str = Field(min_length=6, max_length=32)
    account_name: str = Field(min_length=2, max_length=100)


class WithdrawIn(BaseModel):
    amount: Decimal = Field(gt=0, le=1_000_000, decimal_places=2)


class CashRemitIn(BaseModel):
    amount: Decimal = Field(gt=0, le=1_000_000, decimal_places=2)
    reference: str | None = Field(default=None, max_length=60)
    note: str | None = Field(default=None, max_length=200)


def vendor_wallet(v: Vendor = Depends(require_vendor), db: Session = Depends(get_db)) -> WalletAccount:
    return ws.vendor_account(db, v.id)


def rider_wallet(r: DeliveryRider = Depends(require_rider), db: Session = Depends(get_db)) -> WalletAccount:
    return ws.rider_account(db, r.id)


def build(prefix: str, tag: str, account_dep, owner: str, cash_remit: bool = False) -> APIRouter:
    r = APIRouter(prefix=prefix, tags=[tag])

    @r.get("/wallet")
    def summary(a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
        """Balance, what the platform deducts, payout account, and exactly what stands in the way of a withdrawal (if anything)."""
        vp, keep = ws.rates()
        b = ws.balances(db, a.id)
        rates = {"commission_percent": float(vp)} if owner == "vendor" else {"deduction_percent": float(100 - keep)}
        recent = db.scalars(select(Withdrawal).where(Withdrawal.account_id == a.id).order_by(Withdrawal.id.desc()).limit(5)).all()
        total_withdrawn = Decimal(db.scalar(select(func.coalesce(func.sum(Withdrawal.amount), 0))
                                             .where(Withdrawal.account_id == a.id, Withdrawal.status == W.SUCCESS,
                                                    Withdrawal.deleted_at.is_(None))) or 0)
        return {"owner": owner, "balance": {k: float(v) for k, v in b.items()}, "rates": rates, "payout_account": ps.payout_out(ps.active_payout(db, a.id)),
                "total_withdrawn": float(total_withdrawn), "owed_to_platform": float(max(Decimal("0"), -b["total"])),
                "eligibility": ps.eligibility(db, a), "recent_withdrawals": [ps.withdrawal_out(w) for w in recent],
                "explain": ("You keep your food sales minus a {:.0f}% KORA EATS commission and any discount you chose to fund.".format(vp) if owner == "vendor" else
                            "You keep the delivery fee minus a {:.0f}% KORA EATS deduction.".format(100 - keep))}

    @r.get("/wallet/statement")
    def statement(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0), a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
        return {"orders": ws.statement(db, a, limit, offset)}

    @r.get("/wallet/upcoming")
    def upcoming(a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
        return {"orders": ws.upcoming(db, vendor_id=a.vendor_id, rider_id=a.rider_id)}

    @r.get("/wallet/withdrawals")
    def withdrawals(a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
        return [ps.withdrawal_out(w) for w in db.scalars(select(Withdrawal).where(Withdrawal.account_id == a.id).order_by(Withdrawal.id.desc()).limit(50))]

    @r.get("/wallet/banks")
    def banks(a: WalletAccount = Depends(account_dep)):
        try:
            banks = get_provider().list_banks()
        except ProviderError:
            banks = []
        return {"mobile_money": [{"code": k, "name": v} for k, v in MOMO_PROVIDERS.items()], "banks": banks}

    @r.put("/wallet/payout-account", dependencies=[Depends(rate_limit("payout_account", 10, 300))])
    def payout_account(data: PayoutAccountIn, a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
        """Where your money is sent. Changing it pauses withdrawals for a short safety period."""
        p = ps.set_payout_account(db, a, kind=data.type, provider_code=data.provider_code, account_number=data.account_number, account_name=data.account_name)
        db.commit()
        return ps.payout_out(p)

    @r.post("/wallet/withdrawals/{withdrawal_id}/cancel")
    def cancel_withdrawal(withdrawal_id: int, a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
        """Cancel a request that is still waiting for admin review (money returns to the wallet)."""
        w = db.scalar(select(Withdrawal).where(Withdrawal.id == withdrawal_id, Withdrawal.account_id == a.id))
        if w is None:
            raise api_error(404, "not_found", "Withdrawal not found.")
        _, user_id, _ = ps.owner_of(db, a)
        w = ps.cancel(db, w, user_id)
        db.commit()
        return ps.withdrawal_out(w)

    @r.post("/wallet/withdrawals", status_code=201, dependencies=[Depends(rate_limit("wd_request", 10, 300))])
    def withdraw(data: WithdrawIn, background: BackgroundTasks, a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db),
                 idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
        if not idempotency_key or not KEY_RE.match(idempotency_key):
            raise api_error(400, "idempotency_key_required", "Send an Idempotency-Key header (8-64 letters, digits, - or _).")
        w = ps.request_withdrawal(db, a, data.amount, idempotency_key, background)
        db.commit()
        return ps.withdrawal_out(w)

    if cash_remit:
        @r.post("/wallet/cash-remittance", status_code=201,
                dependencies=[Depends(rate_limit("cash_remit", 10, 300))])
        def remit_cash(data: CashRemitIn, a: WalletAccount = Depends(account_dep), db: Session = Depends(get_db)):
            """Rider declares they handed COD cash to KORA EATS. Recorded automatically —
            cash stays separate from Paystack money and the admin doesn't have to enter it."""
            import secrets
            from app.core.money import cedis
            from app.core.timeutil import utcnow
            from app.models.riders import DeliveryRider
            from app.models.user import User, UserRole
            from app.services import finance_service as fs, notification_service as ns
            rider = db.get(DeliveryRider, a.rider_id)
            if rider is None:
                raise api_error(404, "not_found", "Rider profile not found.")
            reference = (data.reference or "").strip() or f"R{rider.id}-{utcnow():%Y%m%d}-{secrets.token_hex(3).upper()}"
            rem = fs.record_cash_remittance(db, rider, data.amount, reference, rider.user_id,
                                            data.note, method="SELF")
            db.commit()
            name = rider.user.profile.full_name if rider.user and rider.user.profile else "A rider"
            for admin_id in db.scalars(select(User.id).where(User.role == UserRole.ADMIN, User.is_active.is_(True))).all():
                ns.notify(db, admin_id, "cash_remittance", "Rider handed in cash",
                          f"{name} recorded handing in {cedis(rem.amount)} (ref {rem.reference}). "
                          "Confirm it actually arrived.", "/admin/dashboard.html#finance")
            db.commit()
            return {"id": rem.id, "amount": float(rem.amount), "reference": rem.reference,
                    "created_at": rem.created_at.isoformat()}

    return r


vendor_router = build("/vendor", "vendor-wallet", vendor_wallet, "vendor")
rider_router = build("/rider", "rider-wallet", rider_wallet, "rider", cash_remit=True)
