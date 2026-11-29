"""The Admin Payout Wallet and settlement reconciliation - the internal accounting layer
that sits on top of the wallet ledger.

IMPORTANT DISTINCTION (Paystack Starter Business account):
  * Paystack COLLECTS customer payments and AUTO-SETTLES them into the admin's external
    bank / mobile money payout account. There is no Paystack balance to manage and the
    Transfers API is not available on this account tier.
  * PaystackSettlement rows record what actually arrived in that external account.
  * Money owed to vendors/riders/customers is paid BY HAND by the admin from that same
    external account; each payment is recorded (reference + proof) before it counts.

So "available funds" here means: verified settlements received, minus money already sent
out, minus obligations already committed - never just "orders marked paid".
"""
import csv
import io
import logging
import secrets
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import api_error
from app.core.money import cedis
from app.core.timeutil import utcnow
from app.models.catalog import Vendor
from app.models.finance import (CashRemittance, PaystackSettlement, SettlementStatus, SettlementTransaction)
from app.models.orders import FulfillmentType, Order
from app.models.payments import Payment, PaymentStatus
from app.models.riders import Delivery, DeliveryRider
from app.models.user import User, UserProfile, UserRole
from app.models.wallet import (LedgerEntry, LedgerKind as K, WalletAccount, WalletOwner, Withdrawal, WithdrawalStatus as W)
from app.services import audit_service, notification_service as ns, wallet_service as ws

logger = logging.getLogger(__name__)

SETTLED_STATUSES = (SettlementStatus.SETTLED, SettlementStatus.PARTIALLY_SETTLED)
# Providers whose money actually went through Paystack (the dev simulator stands in for
# it in tests and is refused in production by config).
PAYSTACK_PROVIDERS = ("paystack", "dev")
# COD cash collected by RIDERS is recorded as provider='cash' payments. It never touched
# Paystack, but the rider owes it back - so it counts toward what can be paid out once
# collected, and a settlement/remittance covers it once the admin holds it.
# Cash collected by VENDORS at pickup is provider='vendor_cash': an accounting record
# only. The vendor keeps the food money and owes just the commission, so it is never
# settleable and never counts as platform funds.
CASH_PROVIDER = "cash"
SETTLEABLE_PROVIDERS = PAYSTACK_PROVIDERS + (CASH_PROVIDER,)


def _settleable():
    return Payment.provider.in_(SETTLEABLE_PROVIDERS)


def _paystack_only():
    return Payment.provider.in_(PAYSTACK_PROVIDERS)
# Obligations that will draw on the settlement account soon: approved/in-flight payouts
# and manual refunds already approved but not yet marked paid.
COMMITTED_WITHDRAWAL = (W.PENDING_ADMIN_REVIEW, W.PENDING_APPROVAL, W.APPROVED, W.PROCESSING)


def q(x) -> Decimal:
    return ws.q(x)


def manual_mode() -> bool:
    """True while PAYOUT_MODE=manual (the Starter Business account flow). Transfers are never used."""
    return get_settings().payout_mode == "manual"


# ------------------------------------------------------------------ the money-in side
def settlements_received(db: Session) -> Decimal:
    """What Paystack actually settled into the external payout account (verified by the admin)."""
    return Decimal(db.scalar(select(func.coalesce(func.sum(PaystackSettlement.actual_amount), 0))
                             .where(PaystackSettlement.status.in_(SETTLED_STATUSES))) or 0)


def expected_unsettled(db: Session) -> dict:
    """Verified customer payments not yet covered by any settlement - what the NEXT
    settlement should contain. Only provider-verified SUCCESS payments count."""
    covered = select(SettlementTransaction.payment_id)
    rows = db.execute(select(Payment.amount, func.count()).where(
        Payment.status == PaymentStatus.SUCCESS, _settleable(),
        Payment.id.not_in(covered)).group_by(Payment.amount)).all()
    total = Decimal("0")
    count = 0
    for amount, n in rows:
        total += Decimal(amount) * n
        count += n
    return {"amount": q(total), "count": count}


def settlement_fees(db: Session) -> Decimal:
    return Decimal(db.scalar(select(func.coalesce(func.sum(PaystackSettlement.fees), 0))
                             .where(PaystackSettlement.status.in_(SETTLED_STATUSES))) or 0)


# ------------------------------------------------------------------ the money-out side
def payouts_paid(db: Session) -> Decimal:
    """Withdrawals confirmed sent (SUCCESS). In manual mode these left the settlement account."""
    return Decimal(db.scalar(select(func.coalesce(func.sum(Withdrawal.amount), 0))
                             .where(Withdrawal.status == W.SUCCESS, Withdrawal.deleted_at.is_(None))) or 0)


def manual_refunds_paid(db: Session) -> Decimal:
    from app.models.finance import RefundRequest, RefundRoute, RefundStatus
    return Decimal(db.scalar(select(func.coalesce(func.sum(RefundRequest.approved_amount), 0))
                             .where(RefundRequest.route == RefundRoute.MANUAL, RefundRequest.status == RefundStatus.SUCCESSFUL)) or 0)


def committed_obligations(db: Session, exclude_withdrawal_id: int | None = None,
                          exclude_refund_id: int | None = None) -> dict:
    """Money promised but not yet sent: in-flight withdrawals + approved manual refunds.
    `exclude_*` lets a payout check ignore the very obligation it is about to pay."""
    from app.models.finance import RefundRequest, RefundRoute, RefundStatus
    wd_q = select(func.coalesce(func.sum(Withdrawal.amount), 0)).where(
        Withdrawal.status.in_(COMMITTED_WITHDRAWAL), Withdrawal.deleted_at.is_(None))
    if exclude_withdrawal_id is not None:
        wd_q = wd_q.where(Withdrawal.id != exclude_withdrawal_id)
    wd = Decimal(db.scalar(wd_q) or 0)
    rf_q = select(func.coalesce(func.sum(RefundRequest.approved_amount), 0)).where(
        RefundRequest.route == RefundRoute.MANUAL,
        RefundRequest.status.in_([RefundStatus.APPROVED, RefundStatus.PROCESSING]))
    if exclude_refund_id is not None:
        rf_q = rf_q.where(RefundRequest.id != exclude_refund_id)
    rf = Decimal(db.scalar(rf_q) or 0)
    return {"withdrawals": q(wd), "refunds": q(rf), "total": q(wd + rf)}


def cash_in_circulation(db: Session) -> Decimal:
    """COD cash verified as collected but not yet covered by a recorded settlement.
    The vendor/rider physically holds it, but the platform can direct them to hand it
    over - so it counts as money available for payouts and refunds."""
    covered = select(SettlementTransaction.payment_id)
    return Decimal(db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.provider == CASH_PROVIDER, Payment.status == PaymentStatus.SUCCESS,
        Payment.deleted_at.is_(None), Payment.id.not_in(covered))) or 0)


def unsettled_paystack(db: Session) -> Decimal:
    """Verified Paystack collections not yet covered by a settlement. This money is
    still with the provider, and it is already owed to the wallets it created - so it
    is RESERVED: it can never be paid out before it settles."""
    covered = select(SettlementTransaction.payment_id)
    return Decimal(db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.status == PaymentStatus.SUCCESS, _paystack_only(),
        Payment.deleted_at.is_(None), Payment.id.not_in(covered))) or 0)


def admin_adjustments(db: Session) -> Decimal:
    """Net ADJUSTMENT ledger entries on vendor/rider wallets. An admin adjustment is the
    admin attesting that money exists outside Paystack (e.g. an offline collection or a
    correction backed by real cash), so it counts toward what can be paid out."""
    return Decimal(db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount), 0))
        .join(WalletAccount, WalletAccount.id == LedgerEntry.account_id)
        .where(LedgerEntry.kind == K.ADJUSTMENT,
               WalletAccount.owner_type.in_([WalletOwner.VENDOR, WalletOwner.RIDER]),
               WalletAccount.deleted_at.is_(None))) or 0)


def available_for_payouts(db: Session, exclude_withdrawal_id: int | None = None,
                          exclude_refund_id: int | None = None,
                          settled_only: bool = False) -> Decimal:
    """What the admin may safely pay out by hand right now.

    settlements received + admin-attested adjustments + (unless settled_only) COD cash
    still in circulation - already paid out - already committed. Pending/unreconciled
    Paystack settlements are NOT counted: they have not arrived in the external account,
    and neither has unsettled Paystack money (it is still with the provider).
    `settled_only=True` is used at the moment money actually leaves: only recorded
    settlements and admin adjustments count then - cash must be recorded as received first.
    Unsettled Paystack collections are always subtracted: they are still with the provider
    and already owed to the wallets they created.
    """
    base = settlements_received(db) + admin_adjustments(db)
    if not settled_only:
        base += cash_in_circulation(db)
    return q(base - payouts_paid(db) - manual_refunds_paid(db)
            - committed_obligations(db, exclude_withdrawal_id, exclude_refund_id)["total"]
            - unsettled_paystack(db))


def assert_payout_funds(db: Session, amount: Decimal, what: str = "payout",
                        exclude_withdrawal_id: int | None = None,
                        exclude_refund_id: int | None = None,
                        settled_only: bool = False) -> None:
    """Block a manual payout that the reconciled funds cannot cover."""
    available = available_for_payouts(db, exclude_withdrawal_id, exclude_refund_id, settled_only)
    if amount > available:
        raise api_error(409, "insufficient_settled_funds",
                        f"Not enough reconciled funds for this {what}: {cedis(available)} available "
                        f"(settlements received, admin adjustments and collected COD cash, minus payouts "
                        "and committed obligations). Record the settlement / cash receipt first.")


# ------------------------------------------------------------------ settlements
def create_settlement(db: Session, *, reference: str, settlement_date: date, actual_amount: Decimal,
                      fees: Decimal = Decimal("0"), notes: str | None = None, proof_url: str | None = None,
                      admin_id=None, payment_ids: list[int] | None = None) -> PaystackSettlement:
    """Record money that arrived from Paystack and link the verified payments it covers.

    By default it covers EVERY unreconciled successful Paystack payment (oldest first).
    `payment_ids` narrows that to a specific set. A payment can only ever be settled once.
    """
    reference = reference.strip()
    if not reference:
        raise api_error(422, "bad_reference", "Enter the settlement / bank reference.")
    if db.scalar(select(PaystackSettlement.id).where(PaystackSettlement.reference == reference)):
        raise api_error(409, "duplicate_settlement", "A settlement with that reference already exists.")

    q_payments = select(Payment).where(Payment.status == PaymentStatus.SUCCESS, _settleable(),
                                       ~Payment.id.in_(select(SettlementTransaction.payment_id)))
    if payment_ids:
        q_payments = q_payments.where(Payment.id.in_(payment_ids))
    else:
        # default: everything verified on or before the settlement date (end of day, UTC)
        cutoff = datetime.combine(settlement_date, time.max, tzinfo=utcnow().tzinfo)
        q_payments = q_payments.where(or_(Payment.verified_at.is_(None), Payment.verified_at <= cutoff))
    payments = db.scalars(q_payments.order_by(Payment.id)).all()
    if not payments:
        raise api_error(409, "nothing_to_settle", "There are no unreconciled Paystack payments to include.")

    expected = q(sum((p.amount for p in payments), Decimal("0")))
    s = PaystackSettlement(reference=reference[:60], settlement_date=settlement_date, expected_amount=expected,
                           actual_amount=q(actual_amount), fees=q(fees), transaction_count=len(payments),
                           status=_settlement_status(expected, q(actual_amount)), proof_url=proof_url,
                           notes=(notes or "")[:300] or None, created_by=admin_id)
    db.add(s)
    db.flush()
    for p in payments:
        db.add(SettlementTransaction(settlement_id=s.id, payment_id=p.id, amount=p.amount))
    audit_service.record(db, "settlement_recorded", admin_id,
                         detail=f"{reference}: expected={expected} actual={s.actual_amount} txns={len(payments)}")
    db.flush()
    return s


def _settlement_status(expected: Decimal, actual: Decimal) -> SettlementStatus:
    if actual <= 0:
        return SettlementStatus.PENDING
    if actual == expected:
        return SettlementStatus.SETTLED
    if actual < expected:
        return SettlementStatus.PARTIALLY_SETTLED
    return SettlementStatus.RECONCILIATION_REQUIRED          # more arrived than we expected: investigate


def recalc_settlement(db: Session, s: PaystackSettlement) -> None:
    """Recompute expected/count from linked payments (after links change or amounts corrected)."""
    total = Decimal(db.scalar(select(func.coalesce(func.sum(SettlementTransaction.amount), 0))
                              .where(SettlementTransaction.settlement_id == s.id)) or 0)
    count = db.scalar(select(func.count()).select_from(SettlementTransaction)
                      .where(SettlementTransaction.settlement_id == s.id)) or 0
    s.expected_amount, s.transaction_count = q(total), count
    if s.status not in (SettlementStatus.DISPUTED,):       # a manual DISPUTED flag is never auto-cleared
        s.status = _settlement_status(s.expected_amount, s.actual_amount)


def set_settlement_status(db: Session, s: PaystackSettlement, status: SettlementStatus, admin_id, note: str | None = None) -> None:
    if status not in SettlementStatus:
        raise api_error(422, "bad_status", "Unknown settlement status.")
    s.status = status
    if note:
        s.notes = ((s.notes or "") + f" | {note}")[:300]
    audit_service.record(db, "settlement_status", admin_id, detail=f"{s.reference} -> {status.value}")


def settlement_out(s: PaystackSettlement) -> dict:
    diff = q(s.actual_amount - s.expected_amount)
    return {"id": s.id, "reference": s.reference, "settlement_date": s.settlement_date.isoformat(),
            "expected_amount": float(s.expected_amount), "actual_amount": float(s.actual_amount),
            "fees": float(s.fees), "transaction_count": s.transaction_count, "status": s.status.value,
            "difference": float(diff), "proof_url": s.proof_url, "notes": s.notes,
            "created_at": s.created_at.isoformat()}


# ------------------------------------------------------------------ overview (Admin Payout Wallet)
def _platform_commission(db: Session) -> dict:
    p = ws.platform_account(db)
    by_kind = {k.value: Decimal(v or 0) for k, v in db.execute(
        select(LedgerEntry.kind, func.sum(LedgerEntry.amount)).where(LedgerEntry.account_id == p.id)
        .group_by(LedgerEntry.kind)).all()}
    return {"vendor_commission": by_kind.get(K.ORDER_COMMISSION.value, Decimal("0")),
            "rider_commission": by_kind.get(K.DELIVERY_COMMISSION.value, Decimal("0")),
            "platform_discounts": by_kind.get(K.PLATFORM_DISCOUNT.value, Decimal("0")),
            "adjustments": by_kind.get(K.ADJUSTMENT.value, Decimal("0"))}


def commission_debts(db: Session) -> dict:
    """Money marketplace participants owe KORA EATS: negative wallet balances
    (COD-pickup vendor commission, unremitted COD) shown per owner."""
    out = {"vendors": [], "riders": []}
    totals = (select(LedgerEntry.account_id, func.sum(LedgerEntry.amount).label("t"))
              .group_by(LedgerEntry.account_id).subquery())
    rows = db.execute(select(WalletAccount, totals.c.t).join(totals, totals.c.account_id == WalletAccount.id)
                      .where(WalletAccount.deleted_at.is_(None), totals.c.t < 0)).all()
    for acct, bal in rows:
        bal = -Decimal(bal)
        if acct.owner_type == WalletOwner.VENDOR:
            v = db.get(Vendor, acct.vendor_id)
            out["vendors"].append({"account_id": acct.id, "vendor_id": acct.vendor_id, "name": v.name if v else "?",
                                   "amount": float(bal)})
        elif acct.owner_type == WalletOwner.RIDER:
            r = db.get(DeliveryRider, acct.rider_id)
            name = r.user.profile.full_name if r and r.user else "?"
            out["riders"].append({"account_id": acct.id, "rider_id": acct.rider_id, "name": name, "amount": float(bal)})
    out["vendor_total"] = float(sum(Decimal(str(x["amount"])) for x in out["vendors"]))
    out["rider_total"] = float(sum(Decimal(str(x["amount"])) for x in out["riders"]))
    return out


def _cod_orders_for_rider(db: Session, rider_id: int, limit: int = 300) -> list[Order]:
    """Completed COD delivery orders this rider handled - the cash they physically collected."""
    return list(db.scalars(select(Order).join(Delivery, Delivery.order_id == Order.id)
                           .where(Delivery.rider_id == rider_id, Order.payment_mode == "COD",
                                  Order.fulfillment_type == FulfillmentType.DELIVERY,
                                  Order.earnings_posted_at.is_not(None))
                           .order_by(Order.id.desc()).limit(limit)))


def _rider_kept(db: Session, account_id: int, order_ids) -> Decimal:
    """What the rider actually keeps from those orders (DELIVERY_PAY ledger entries)."""
    if not order_ids:
        return Decimal("0")
    return Decimal(db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0))
                             .where(LedgerEntry.account_id == account_id, LedgerEntry.kind == K.DELIVERY_PAY,
                                    LedgerEntry.order_id.in_(order_ids))) or 0)


def rider_cash(db: Session) -> list[dict]:
    """COD cash still in riders' hands, per rider, with the full reconciliation breakdown
    (what was collected, the food/delivery split, what they keep, what they owe back) and
    recorded remittances."""
    out = []
    for acct in db.scalars(select(WalletAccount).where(WalletAccount.owner_type == WalletOwner.RIDER,
                                                      WalletAccount.deleted_at.is_(None))):
        cash = ws.balances(db, acct.id)["cash_in_hand"]
        if cash <= 0:
            continue
        r = db.get(DeliveryRider, acct.rider_id)
        remitted = db.scalar(select(func.coalesce(func.sum(CashRemittance.amount), 0))
                             .where(CashRemittance.rider_id == acct.rider_id, CashRemittance.status == "RECORDED")) or Decimal("0")
        orders = _cod_orders_for_rider(db, acct.rider_id)
        collected = q(sum((o.total for o in orders), Decimal("0")))
        fees = q(sum((o.delivery_fee or Decimal("0") for o in orders), Decimal("0")))
        kept = _rider_kept(db, acct.id, [o.id for o in orders])
        out.append({"rider_id": acct.rider_id, "account_id": acct.id,
                    "name": r.user.profile.full_name if r and r.user else "?",
                    "cash_in_hand": float(cash), "remitted_recorded": float(remitted),
                    "collected": float(collected), "food_collected": float(collected - fees),
                    "delivery_fees": float(fees), "rider_net_kept": float(kept),
                    "to_remit": float(collected - kept)})
    return out


def rider_cash_detail(db: Session, rider_id: int) -> dict | None:
    """Order-level COD cash reconciliation for one rider: every cash order, what was
    collected, the food/delivery split, vendor earnings, rider gross/commission/net,
    what they must remit - plus their recorded remittances."""
    r = db.get(DeliveryRider, rider_id)
    if r is None:
        return None
    acct = db.scalar(select(WalletAccount).where(WalletAccount.owner_type == WalletOwner.RIDER,
                                               WalletAccount.rider_id == rider_id,
                                               WalletAccount.deleted_at.is_(None)))
    orders = _cod_orders_for_rider(db, rider_id)
    ids = [o.id for o in orders]
    kept = {}
    if acct is not None and ids:
        kept = {oid: amt for oid, amt in db.execute(select(LedgerEntry.order_id, func.sum(LedgerEntry.amount))
                                                  .where(LedgerEntry.account_id == acct.id,
                                                         LedgerEntry.kind == K.DELIVERY_PAY,
                                                         LedgerEntry.order_id.in_(ids))
                                                  .group_by(LedgerEntry.order_id)).all()}
    vend = {}
    if ids:
        for oid, amt in db.execute(select(LedgerEntry.order_id, func.sum(LedgerEntry.amount))
                                   .join(WalletAccount, WalletAccount.id == LedgerEntry.account_id)
                                   .where(LedgerEntry.order_id.in_(ids),
                                          WalletAccount.owner_type == WalletOwner.VENDOR,
                                          LedgerEntry.kind.in_([K.ORDER_SALE, K.ORDER_COMMISSION, K.DISCOUNT_FUNDING]))
                                   .group_by(LedgerEntry.order_id)).all():
            vend[oid] = amt
    rows = []
    for o in orders:
        net = kept.get(o.id) or Decimal("0")
        fee = o.delivery_fee or Decimal("0")
        rows.append({"order_id": o.id, "code": o.code, "status": o.status.value,
                     "collected": float(o.total), "food": float(o.total - fee), "delivery_fee": float(fee),
                     "vendor_earnings": float(vend.get(o.id) or 0), "rider_gross": float(fee),
                     "rider_commission": float(fee - net), "rider_net": float(net),
                     "to_remit": float(o.total - net)})
    cash = ws.balances(db, acct.id)["cash_in_hand"] if acct else Decimal("0")
    remitted = db.scalar(select(func.coalesce(func.sum(CashRemittance.amount), 0))
                         .where(CashRemittance.rider_id == rider_id, CashRemittance.status == "RECORDED")) or Decimal("0")
    remits = [{"id": c.id, "amount": float(c.amount), "reference": c.reference, "method": c.method,
               "note": c.note, "created_at": c.created_at.isoformat()}
              for c in db.scalars(select(CashRemittance).where(CashRemittance.rider_id == rider_id)
                                  .order_by(CashRemittance.id.desc()).limit(50))]
    totals = {"collected": float(sum((o.total for o in orders), Decimal("0"))),
              "food": float(sum((o.total - (o.delivery_fee or Decimal("0")) for o in orders), Decimal("0"))),
              "delivery_fees": float(sum((o.delivery_fee or Decimal("0") for o in orders), Decimal("0"))),
              "vendor_earnings": float(sum((Decimal(str(vend.get(o.id) or 0)) for o in orders), Decimal("0"))),
              "rider_gross": float(sum((o.delivery_fee or Decimal("0") for o in orders), Decimal("0"))),
              "rider_net": float(sum((Decimal(str(kept.get(o.id) or 0)) for o in orders), Decimal("0"))),
              "to_remit": float(sum((o.total - (kept.get(o.id) or Decimal("0")) for o in orders), Decimal("0"))),
              "remitted": float(remitted),
              "outstanding": float(max(Decimal("0"), sum((o.total - (kept.get(o.id) or Decimal("0")) for o in orders), Decimal("0")) - remitted))}
    totals["rider_commission"] = round(totals["rider_gross"] - totals["rider_net"], 2)
    return {"rider_id": rider_id, "name": r.user.profile.full_name if r.user and r.user.profile else "?",
            "totals": totals, "orders": rows, "remittances": remits}


def overview(db: Session) -> dict:
    """Every number the Admin Payout Wallet screen needs (spec section 4)."""
    from app.models.finance import RefundRequest, RefundRoute, RefundStatus
    comm = _platform_commission(db)
    platform_rev = comm["vendor_commission"] + comm["rider_commission"] + comm["adjustments"]

    # verified Paystack collections (money in through the payment provider; COD cash is separate)
    collected = Decimal(db.scalar(select(func.coalesce(func.sum(Payment.amount), 0))
                                  .where(Payment.status == PaymentStatus.SUCCESS, _paystack_only())) or 0)

    # withdrawal totals split by owner type and by whether they still need paying
    wd_rows = db.execute(select(WalletAccount.owner_type, Withdrawal.status, func.count(),
                                func.coalesce(func.sum(Withdrawal.amount), 0))
                         .join(WalletAccount, WalletAccount.id == Withdrawal.account_id)
                         .where(Withdrawal.deleted_at.is_(None))
                         .group_by(WalletAccount.owner_type, Withdrawal.status)).all()
    wd_by_owner = {}
    for owner_type, st, c, a in wd_rows:
        d = wd_by_owner.setdefault(owner_type.value, {})
        d[st.value] = {"count": c, "amount": float(a)}
    # per-status totals across owners (legacy map the wallets screen already uses)
    wd_status = {}
    for owner_type, st, c, a in wd_rows:
        d = wd_status.setdefault(st.value, {"count": 0, "amount": 0.0})
        d["count"] += c
        d["amount"] += float(a)
    wd = wd_status

    def _wd_totals(owner: str, statuses) -> dict:
        out = {"count": 0, "amount": 0.0}
        for st in statuses:
            cell = wd_by_owner.get(owner, {}).get(st)
            if cell:
                out["count"] += cell["count"]
                out["amount"] += cell["amount"]
        return out

    awaiting_statuses = [s.value for s in COMMITTED_WITHDRAWAL]
    wd_vendors_awaiting = _wd_totals("VENDOR", awaiting_statuses)
    wd_riders_awaiting = _wd_totals("RIDER", awaiting_statuses)
    wd_vendors_paid = _wd_totals("VENDOR", [W.SUCCESS.value])
    wd_riders_paid = _wd_totals("RIDER", [W.SUCCESS.value])

    rf_rows = db.execute(select(RefundRequest.status, func.count(), func.coalesce(func.sum(RefundRequest.approved_amount), 0))
                         .group_by(RefundRequest.status)).all()
    refunds = {s.value: {"count": c, "amount": float(a or 0)} for s, c, a in rf_rows}
    # requests not yet approved have approved_amount NULL: fall back to requested for "awaiting" totals
    pending_req = Decimal(db.scalar(select(func.coalesce(func.sum(RefundRequest.requested_amount), 0))
                                    .where(RefundRequest.status == RefundStatus.PENDING_ADMIN_REVIEW)) or 0)
    refunds_completed = Decimal(db.scalar(select(func.coalesce(func.sum(RefundRequest.approved_amount), 0))
                                          .where(RefundRequest.status == RefundStatus.SUCCESSFUL)) or 0)

    committed = committed_obligations(db)
    debts = commission_debts(db)
    unsettled = expected_unsettled(db)
    received = settlements_received(db)
    # money Paystack has been verified to have collected but has not yet settled to the
    # external account, plus any shortfall between what settlements expected and received
    settlement_gap = Decimal(db.scalar(select(func.coalesce(func.sum(PaystackSettlement.expected_amount
                                                                       - PaystackSettlement.actual_amount), 0))) or 0)

    return {
        "collected_verified_paystack": float(q(collected)),
        "cash_in_circulation": float(cash_in_circulation(db)),
        "admin_adjustments": float(admin_adjustments(db)),
        "unsettled_paystack_reserved": float(unsettled_paystack(db)),
        "settlements_received": float(received),
        "available_for_payouts": float(available_for_payouts(db)),
        "withdrawals_awaiting": float(committed["withdrawals"]),
        "refunds_awaiting_manual": float(committed["refunds"]),
        "refunds_pending_review": float(pending_req),
        # spec §4 breakdowns: awaiting vs paid, split by owner type where it matters
        "vendor_withdrawals_awaiting": wd_vendors_awaiting,
        "rider_withdrawals_awaiting": wd_riders_awaiting,
        "vendor_withdrawals_paid": wd_vendors_paid,
        "rider_withdrawals_paid": wd_riders_paid,
        "refunds_awaiting_payment": float(committed["refunds"] + pending_req),
        "refunds_completed_total": float(refunds_completed),
        "pending_financial_obligations": float(committed["total"] + pending_req),
        "withdrawals": wd,
        "refunds": refunds,
        "withdrawals_paid_total": float(payouts_paid(db)),
        "manual_refunds_paid_total": float(manual_refunds_paid(db)),
        "platform_commission_earned": float(q(platform_rev)),
        "commission_breakdown": {k: float(v) for k, v in comm.items()},
        "paystack_fees_recorded": float(settlement_fees(db)),
        "vendor_commission_debt": debts["vendor_total"],
        "rider_commission_debt": debts["rider_total"],
        "commission_debts": debts,
        "rider_cash_outstanding": float(sum(Decimal(str(c["cash_in_hand"])) for c in rider_cash(db))),
        "riders_with_cash": rider_cash(db),
        "expected_unsettled_payments": {"amount": float(unsettled["amount"]), "count": unsettled["count"]},
        "unreconciled_difference": float(q(settlement_gap + unsettled["amount"])),
        "payout_mode": get_settings().payout_mode,
        "settlement_status_counts": _settlement_counts(db),
    }


def _settlement_counts(db: Session) -> dict:
    return {s.value: c for s, c in db.execute(select(PaystackSettlement.status, func.count())
                                              .group_by(PaystackSettlement.status)).all()}


# ------------------------------------------------------------------ unified transaction feed
def transactions(db: Session, *, kind: str | None = None, days: int = 30, limit: int = 100,
                 offset: int = 0) -> list[dict]:
    """One feed of every financial event: verified payments, settlements, withdrawals,
    refunds and cash remittances - the Admin Payout Wallet's transaction history."""
    since = utcnow() - timedelta(days=min(max(days, 1), 365))
    feed: list[dict] = []
    names: dict = {}

    def actor_name(user_id) -> str | None:
        """Display name of the admin/user who performed the action (None for system/customer events)."""
        if user_id is None:
            return None
        if user_id not in names:
            u = db.get(User, user_id)
            names[user_id] = u.profile.full_name if u and u.profile else (u.email if u else None)
        return names[user_id]

    if kind in (None, "PAYMENT"):
        rows = db.execute(select(Payment, Order.code, UserProfile.full_name)
                          .outerjoin(Order, Order.id == Payment.order_id)
                          .outerjoin(User, User.id == Payment.customer_id)
                          .outerjoin(UserProfile, UserProfile.user_id == User.id)
                          .where(Payment.status == PaymentStatus.SUCCESS, Payment.created_at >= since)
                          .order_by(Payment.id.desc()).limit(limit)).all()
        settled_ids = set(db.scalars(select(SettlementTransaction.payment_id)
                                     .join(PaystackSettlement, PaystackSettlement.id == SettlementTransaction.settlement_id)
                                     .where(PaystackSettlement.settlement_date >= since.date())))
        for p, code, name in rows:
            feed.append({"type": "PAYMENT", "id": p.id, "at": p.verified_at or p.created_at,
                         "reference": p.reference, "order_id": p.order_id, "order_code": code, "user": name,
                         "actor": None, "amount": float(p.amount), "currency": p.currency,
                         "status": ("SETTLED" if p.id in settled_ids else "UNSETTLED") if p.provider in SETTLEABLE_PROVIDERS else "OFFLINE",
                         "description": f"Customer payment ({p.method.lower().replace('_', ' ')})"
                                        + (f" + balance" if p.purpose.value == "DEBT" else ""),
                         "channel": p.channel})

    if kind in (None, "SETTLEMENT"):
        for s in db.scalars(select(PaystackSettlement).where(PaystackSettlement.created_at >= since)
                            .order_by(PaystackSettlement.id.desc()).limit(limit)):
            feed.append({"type": "SETTLEMENT", "id": s.id, "at": s.created_at, "reference": s.reference,
                         "order_id": None, "user": None, "actor": actor_name(s.created_by),
                         "amount": float(s.actual_amount), "currency": "GHS",
                         "status": s.status.value,
                         "description": f"Paystack settlement ({s.transaction_count} payments, expected {cedis(s.expected_amount)})",
                         "settlement_date": s.settlement_date.isoformat(), "difference": float(q(s.actual_amount - s.expected_amount))})

    if kind in (None, "WITHDRAWAL"):
        for w in db.scalars(select(Withdrawal).where(Withdrawal.requested_at >= since,
                                                    Withdrawal.deleted_at.is_(None))
                            .order_by(Withdrawal.id.desc()).limit(limit)):
            from app.services import payout_service as ps
            acct = db.get(WalletAccount, w.account_id)
            owner, _, _ = ps.owner_of(db, acct)
            if acct.owner_type == WalletOwner.VENDOR:
                name = owner.name if owner else "?"
            else:
                name = owner.user.profile.full_name if owner and owner.user and owner.user.profile else "?"
            feed.append({"type": "WITHDRAWAL", "id": w.id, "at": w.requested_at, "reference": w.reference,
                         "order_id": None, "user": name, "actor": actor_name(w.paid_by or w.approved_by),
                         "amount": float(w.amount), "currency": "GHS", "status": w.status.value,
                         "description": f"{acct.owner_type.value.lower()} payout"
                                        + (f" · ref {w.external_reference}" if w.external_reference else "")})

    if kind in (None, "REFUND"):
        from app.models.finance import RefundRequest
        for r in db.scalars(select(RefundRequest).where(RefundRequest.created_at >= since)
                            .order_by(RefundRequest.id.desc()).limit(limit)):
            cust = db.scalar(select(UserProfile.full_name).where(UserProfile.user_id == r.customer_id))
            feed.append({"type": "REFUND", "id": r.id, "at": r.created_at, "reference": r.reference,
                         "order_id": r.order_id, "user": cust, "actor": actor_name(r.reviewed_by),
                         "amount": float(r.approved_amount or r.requested_amount), "currency": "GHS",
                         "status": r.status.value,
                         "description": f"Refund ({r.route.value if r.route else 'pending review'})"
                                        + (f" · ref {r.external_reference}" if r.external_reference else "")})

    if kind in (None, "CASH_REMITTANCE"):
        for c in db.scalars(select(CashRemittance).where(CashRemittance.created_at >= since)
                            .order_by(CashRemittance.id.desc()).limit(limit)):
            r = db.get(DeliveryRider, c.rider_id)
            name = r.user.profile.full_name if r and r.user else "?"
            feed.append({"type": "CASH_REMITTANCE", "id": c.id, "at": c.created_at, "reference": c.reference,
                         "order_id": None, "user": name, "actor": actor_name(c.recorded_by),
                         "amount": float(c.amount), "currency": "GHS", "status": c.status,
                         "description": f"COD cash remitted ({c.method.lower()})" + (f" · {c.note}" if c.note else "")})

    feed.sort(key=lambda x: x["at"], reverse=True)
    return feed[offset:offset + limit]


# ------------------------------------------------------------------ reports (CSV / XLSX)
def _period_start(days: int) -> datetime:
    return utcnow() - timedelta(days=max(days, 1))


def _paystack_collections(db: Session, since: datetime | None = None) -> Decimal:
    q = select(func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.status == PaymentStatus.SUCCESS, _paystack_only(), Payment.deleted_at.is_(None))
    if since is not None:
        q = q.where(Payment.created_at >= since)
    return Decimal(db.scalar(q) or 0)


def _settlements_received(db: Session, since: datetime | None = None) -> Decimal:
    q = select(func.coalesce(func.sum(PaystackSettlement.actual_amount), 0)).where(
        PaystackSettlement.status.in_(SETTLED_STATUSES))
    if since is not None:
        q = q.where(PaystackSettlement.settlement_date >= since.date())
    return Decimal(db.scalar(q) or 0)


def _cash_collections(db: Session, provider: str, since: datetime | None = None) -> Decimal:
    q = select(func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.provider == provider, Payment.status == PaymentStatus.SUCCESS, Payment.deleted_at.is_(None))
    if since is not None:
        q = q.where(Payment.created_at >= since)
    return Decimal(db.scalar(q) or 0)


def _withdrawals_paid(db: Session, owner_type: WalletOwner | None, since: datetime | None = None) -> Decimal:
    q = (select(func.coalesce(func.sum(Withdrawal.amount), 0))
         .join(WalletAccount, WalletAccount.id == Withdrawal.account_id)
         .where(Withdrawal.status == W.SUCCESS, Withdrawal.deleted_at.is_(None)))
    if owner_type is not None:
        q = q.where(WalletAccount.owner_type == owner_type)
    if since is not None:
        q = q.where(Withdrawal.processed_at >= since)
    return Decimal(db.scalar(q) or 0)


def _refunds_completed(db: Session, since: datetime | None = None) -> Decimal:
    from app.models.finance import RefundRequest, RefundStatus
    q = select(func.coalesce(func.sum(func.coalesce(RefundRequest.approved_amount, RefundRequest.requested_amount)), 0)).where(
        RefundRequest.status == RefundStatus.SUCCESSFUL)
    if since is not None:
        q = q.where(RefundRequest.paid_at >= since)
    return Decimal(db.scalar(q) or 0)


def _ledger_sum(db: Session, kinds, owner_type: WalletOwner | None = None,
                since: datetime | None = None) -> Decimal:
    q = (select(func.coalesce(func.sum(LedgerEntry.amount), 0))
         .join(WalletAccount, WalletAccount.id == LedgerEntry.account_id)
         .where(LedgerEntry.kind.in_(kinds), WalletAccount.deleted_at.is_(None)))
    if owner_type is not None:
        q = q.where(WalletAccount.owner_type == owner_type)
    if since is not None:
        q = q.where(LedgerEntry.created_at >= since)
    return Decimal(db.scalar(q) or 0)


def _owner_earnings(db: Session, owner_type: WalletOwner, kinds, since: datetime | None = None) -> Decimal:
    """Gross earnings credited to vendors/riders (positive ledger kinds only)."""
    return _ledger_sum(db, kinds, owner_type, since)


def _summary_rows(db: Session, days: int) -> list[list]:
    """Every headline number the spec asks for, for the period and all-time."""
    since = _period_start(days)
    comm = _platform_commission(db)
    comm_p = _platform_commission_since(db, since)
    debts = commission_debts(db)
    rider_out = sum(r["to_remit"] - r["remitted_recorded"] for r in rider_cash(db))

    def row(metric, period_fn, all_fn):
        return [metric, float(period_fn()), float(all_fn())]

    vendor_kinds = (K.ORDER_SALE,)
    rider_kinds = (K.DELIVERY_PAY,)
    return [
        row("total_paystack_collections", lambda: _paystack_collections(db, since), lambda: _paystack_collections(db)),
        row("settlements_received", lambda: _settlements_received(db, since), lambda: _settlements_received(db)),
        row("paystack_fees_recorded", lambda: _fees(db, since), lambda: _fees(db)),
        row("vendor_commission", lambda: comm_p["vendor_commission"], lambda: comm["vendor_commission"]),
        row("rider_commission", lambda: comm_p["rider_commission"], lambda: comm["rider_commission"]),
        row("vendor_earnings_gross", lambda: _owner_earnings(db, WalletOwner.VENDOR, vendor_kinds, since),
            lambda: _owner_earnings(db, WalletOwner.VENDOR, vendor_kinds)),
        row("rider_earnings_gross", lambda: _owner_earnings(db, WalletOwner.RIDER, rider_kinds, since),
            lambda: _owner_earnings(db, WalletOwner.RIDER, rider_kinds)),
        row("vendor_withdrawals_paid", lambda: _withdrawals_paid(db, WalletOwner.VENDOR, since),
            lambda: _withdrawals_paid(db, WalletOwner.VENDOR)),
        row("rider_withdrawals_paid", lambda: _withdrawals_paid(db, WalletOwner.RIDER, since),
            lambda: _withdrawals_paid(db, WalletOwner.RIDER)),
        row("refunds_completed", lambda: _refunds_completed(db, since), lambda: _refunds_completed(db)),
        row("outstanding_vendor_commission_debt", lambda: 0.0, lambda: debts["vendor_total"]),
        row("outstanding_rider_cash", lambda: 0.0, lambda: rider_out),
        row("cod_cash_collected", lambda: _cash_collections(db, CASH_PROVIDER, since),
            lambda: _cash_collections(db, CASH_PROVIDER)),
        row("cash_on_pickup_sales", lambda: _cash_collections(db, "vendor_cash", since),
            lambda: _cash_collections(db, "vendor_cash")),
        row("platform_net_revenue", lambda: _platform_net(db, since), lambda: _platform_net(db)),
        row("available_for_payouts", lambda: float(available_for_payouts(db)), lambda: float(available_for_payouts(db))),
    ]


def _platform_commission_since(db: Session, since: datetime) -> dict:
    p = ws.platform_account(db)
    by_kind = {k.value: Decimal(v or 0) for k, v in db.execute(
        select(LedgerEntry.kind, func.sum(LedgerEntry.amount)).where(
            LedgerEntry.account_id == p.id, LedgerEntry.created_at >= since)
        .group_by(LedgerEntry.kind)).all()}
    return {"vendor_commission": by_kind.get(K.ORDER_COMMISSION.value, Decimal("0")),
            "rider_commission": by_kind.get(K.DELIVERY_COMMISSION.value, Decimal("0")),
            "platform_discounts": by_kind.get(K.PLATFORM_DISCOUNT.value, Decimal("0")),
            "adjustments": by_kind.get(K.ADJUSTMENT.value, Decimal("0"))}


def _fees(db: Session, since: datetime | None = None) -> Decimal:
    q = select(func.coalesce(func.sum(PaystackSettlement.fees), 0)).where(
        PaystackSettlement.status.in_(SETTLED_STATUSES))
    if since is not None:
        q = q.where(PaystackSettlement.settlement_date >= since.date())
    return Decimal(db.scalar(q) or 0)


def _platform_net(db: Session, since: datetime | None = None) -> Decimal:
    """Platform revenue = vendor commission + rider commission + adjustments - platform-funded discounts."""
    comm = _platform_commission_since(db, since) if since else _platform_commission(db)
    return comm["vendor_commission"] + comm["rider_commission"] + comm["adjustments"] + comm["platform_discounts"]


def _bucket_start(dt: datetime, group: str) -> datetime:
    d = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if group == "month":
        return d.replace(day=1)
    if group == "week":
        return d - timedelta(days=d.weekday())
    return d


def _next_bucket(b: datetime, group: str) -> datetime:
    if group == "month":
        return (b.replace(day=28) + timedelta(days=4)).replace(day=1)
    return b + timedelta(days=7 if group == "week" else 1)


def _revenue_rows(db: Session, days: int, group: str = "day") -> list[list]:
    """Revenue per day/week/month, built only from verified payments, settlements,
    refunds, paid withdrawals and commission ledger entries."""
    from app.models.finance import RefundRequest, RefundStatus
    now = utcnow()
    start = _bucket_start(now - timedelta(days=max(days, 1)), group)
    buckets = []
    cur = start
    while cur <= now:
        buckets.append(cur)
        cur = _next_bucket(cur, group)
    idx = {b: i for i, b in enumerate(buckets)}
    n = len(buckets)
    series = {"collected": [Decimal("0")] * n, "settled": [Decimal("0")] * n,
              "refunds": [Decimal("0")] * n, "payouts": [Decimal("0")] * n,
              "vcomm": [Decimal("0")] * n, "rcomm": [Decimal("0")] * n,
              "pdisc": [Decimal("0")] * n, "cod": [Decimal("0")] * n, "pickup": [Decimal("0")] * n}

    def put(key, dt, amount):
        b = idx.get(_bucket_start(dt, group))
        if b is not None:
            series[key][b] += amount

    for prov, amount, created in db.execute(select(Payment.provider, Payment.amount, Payment.created_at).where(
            Payment.status == PaymentStatus.SUCCESS, Payment.deleted_at.is_(None),
            Payment.created_at >= start)):
        if prov in PAYSTACK_PROVIDERS:
            put("collected", created, amount)
        elif prov == CASH_PROVIDER:
            put("cod", created, amount)
        elif prov == "vendor_cash":
            put("pickup", created, amount)
    for actual, sdate in db.execute(select(PaystackSettlement.actual_amount, PaystackSettlement.settlement_date).where(
            PaystackSettlement.status.in_(SETTLED_STATUSES), PaystackSettlement.settlement_date >= start.date())):
        b = idx.get(_bucket_start(datetime.combine(sdate, time.min), group))
        if b is not None:
            series["settled"][b] += actual
    for amt, paid in db.execute(select(func.coalesce(RefundRequest.approved_amount, RefundRequest.requested_amount),
                                       RefundRequest.paid_at).where(
            RefundRequest.status == RefundStatus.SUCCESSFUL, RefundRequest.paid_at.is_not(None),
            RefundRequest.paid_at >= start)):
        put("refunds", paid, amt)
    for amount, proc in db.execute(select(Withdrawal.amount, Withdrawal.processed_at).join(
            WalletAccount, WalletAccount.id == Withdrawal.account_id).where(
            Withdrawal.status == W.SUCCESS, Withdrawal.deleted_at.is_(None),
            Withdrawal.processed_at.is_not(None), Withdrawal.processed_at >= start)):
        put("payouts", proc, amount)
    p = ws.platform_account(db)
    for kind, amount, created in db.execute(select(LedgerEntry.kind, LedgerEntry.amount, LedgerEntry.created_at).where(
            LedgerEntry.account_id == p.id, LedgerEntry.created_at >= start)):
        key = {K.ORDER_COMMISSION: "vcomm", K.DELIVERY_COMMISSION: "rcomm", K.PLATFORM_DISCOUNT: "pdisc"}.get(kind)
        if key:
            put(key, created, amount)

    rows = []
    for i, b in enumerate(buckets):
        net = series["vcomm"][i] + series["rcomm"][i] + series["pdisc"][i]
        rows.append([b.date().isoformat(), float(series["collected"][i]), float(series["settled"][i]),
                     float(series["refunds"][i]), float(series["payouts"][i]), float(series["vcomm"][i]),
                     float(series["rcomm"][i]), float(series["pdisc"][i]), float(series["cod"][i]),
                     float(series["pickup"][i]), float(net)])
    return rows


def _earnings_rows(db: Session) -> list[list]:
    """Ledger totals grouped by owner type and entry kind - who earned what, ever."""
    q = (select(WalletAccount.owner_type, LedgerEntry.kind, func.count(), func.sum(LedgerEntry.amount))
         .join(WalletAccount, WalletAccount.id == LedgerEntry.account_id)
         .where(WalletAccount.deleted_at.is_(None))
         .group_by(WalletAccount.owner_type, LedgerEntry.kind)
         .order_by(WalletAccount.owner_type, LedgerEntry.kind))
    return [[o.value, k.value, int(c), float(a or 0)] for o, k, c, a in db.execute(q).all()]


def _cod_rows(db: Session) -> list[list]:
    """Rider COD cash reconciliation (the §13 breakdown) as a report."""
    rows = []
    for r in rider_cash(db):
        rows.append([r["name"], float(r["cash_in_hand"]), float(r["collected"]), float(r["food_collected"]),
                     float(r["delivery_fees"]), float(r["rider_net_kept"]), float(r["to_remit"]),
                     float(r["remitted_recorded"]), round(float(r["to_remit"]) - float(r["remitted_recorded"]), 2)])
    return rows


def _debts_rows(db: Session) -> list[list]:
    """Everything anyone owes: vendor commission debt, customer no-show debts, rider cash outstanding."""
    from app.services import debt_service
    rows = []
    cd = commission_debts(db)
    for v in cd["vendors"]:
        rows.append(["vendor_commission_debt", v["name"], f"wallet={v['account_id']}", float(v["amount"]), float(v["amount"])])
    for r in cd["riders"]:
        rows.append(["rider_cash_owed", r["name"], f"wallet={r['account_id']}", float(r["amount"]), float(r["amount"])])
    for d in debt_service.admin_list(db):
        if d["outstanding"] > 0:
            rows.append(["customer_debt", d.get("name") or d.get("customer_id"), d.get("order_code") or "",
                         float(d["amount"]), float(d["outstanding"])])
    return rows


def report_table(db: Session, kind: str, days: int = 30, group: str = "day") -> tuple[list[str], list[list]]:
    """Every downloadable financial report as (headers, rows). Built ONLY from verified
    financial records: payments marked SUCCESS, recorded settlements, paid withdrawals,
    successful refunds and ledger entries - never from orders merely placed or marked paid."""
    if kind == "transactions":
        return (["type", "at", "reference", "user", "order", "amount", "currency", "status", "description"],
                [[t["type"], t["at"].isoformat() if hasattr(t["at"], "isoformat") else t["at"], t["reference"],
                  t.get("user"), t.get("order_code"), t["amount"], t["currency"], t["status"], t["description"]]
                 for t in transactions(db, days=days, limit=5000)])
    if kind == "settlements":
        return (["reference", "date", "expected", "actual", "fees", "transactions", "status", "difference"],
                [[s.reference, s.settlement_date.isoformat(), s.expected_amount, s.actual_amount,
                  s.fees, s.transaction_count, s.status.value, q(s.actual_amount - s.expected_amount)]
                 for s in db.scalars(select(PaystackSettlement).order_by(PaystackSettlement.id.desc()).limit(5000))])
    if kind == "refunds":
        from app.models.finance import RefundRequest
        return (["reference", "created", "customer", "order", "reason", "requested", "approved", "route", "status",
                 "external_reference"],
                [[r.reference, r.created_at.date().isoformat(),
                  db.scalar(select(User.email).where(User.id == r.customer_id)),
                  (o := db.get(Order, r.order_id)).code if o else r.order_id,
                  r.reason.value, r.requested_amount, r.approved_amount,
                  r.route.value if r.route else "", r.status.value, r.external_reference or ""]
                 for r in db.scalars(select(RefundRequest).order_by(RefundRequest.id.desc()).limit(5000))])
    if kind == "withdrawals":
        from app.services import payout_service as ps
        out = []
        for x in db.scalars(select(Withdrawal).where(Withdrawal.deleted_at.is_(None))
                            .order_by(Withdrawal.id.desc()).limit(5000)):
            acct = db.get(WalletAccount, x.account_id)
            owner, _, _ = ps.owner_of(db, acct)
            if acct.owner_type == WalletOwner.VENDOR:
                name = owner.name if owner else "?"
            else:
                prof = owner.user.profile if owner and owner.user else None
                name = prof.full_name if prof else "?"
            out.append([x.reference, x.requested_at.isoformat(), acct.owner_type.value, name, x.amount, x.fee,
                        x.status.value, x.external_reference or "",
                        x.processed_at.isoformat() if x.processed_at else ""])
        return (["reference", "requested", "owner_type", "owner", "amount", "fee", "status",
                 "external_reference", "processed_at"], out)
    if kind == "summary":
        return (["metric", f"last_{days}_days", "all_time"], _summary_rows(db, days))
    if kind == "revenue":
        group = group if group in ("day", "week", "month") else "day"
        return (["period", "paystack_collected", "settlements_received", "refunds_completed",
                 "withdrawals_paid", "vendor_commission", "rider_commission", "platform_discounts",
                 "cod_cash_collected", "cash_on_pickup_sales", "platform_net_revenue"],
                _revenue_rows(db, days, group))
    if kind == "earnings":
        return (["owner_type", "kind", "entries", "amount"], _earnings_rows(db))
    if kind == "cod":
        return (["rider", "cash_in_hand", "collected", "food_collected", "delivery_fees",
                 "rider_net_kept", "to_remit", "remitted", "outstanding"], _cod_rows(db))
    if kind == "debts":
        return (["section", "owner", "reference", "amount", "outstanding"], _debts_rows(db))
    raise api_error(422, "bad_report", "Unknown report. Use transactions, settlements, refunds, withdrawals, "
                                       "summary, revenue, earnings, cod or debts.")


def report_csv(db: Session, kind: str, days: int = 30, group: str = "day") -> str:
    """CSV export of a financial report (verified records only)."""
    headers, rows = report_table(db, kind, days, group)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for row in rows:
        w.writerow([float(x) if isinstance(x, Decimal) else x for x in row])
    return buf.getvalue()


def report_xlsx(db: Session, kind: str, days: int = 30, group: str = "day") -> bytes:
    """The same report as an Excel workbook (openpyxl)."""
    from openpyxl import Workbook
    headers, rows = report_table(db, kind, days, group)
    wb = Workbook()
    ws = wb.active
    ws.title = kind[:31]
    ws.append(headers)
    for row in rows:
        ws.append([float(x) if isinstance(x, Decimal) else x for x in row])
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue()


# ------------------------------------------------------------------ cash remittances (manual COD settlement)
def record_cash_remittance(db: Session, rider: DeliveryRider, amount: Decimal, reference: str,
                           admin_id, note: str | None = None, method: str = "MANUAL") -> CashRemittance:
    """Cash a rider handed over outside Paystack (physical MoMo / cash drop-off).

    Recording one settles the rider's COD_CASH_COLLECTED ledger entries through the same
    commission logic as a Paystack remittance - the only difference is no online payment.
    `method` is MANUAL when an admin records it on the rider's behalf, SELF when the rider
    declares the hand-in themselves."""
    from app.services import payout_service as ps, wallet_service as ws2
    amount = q(amount)
    if amount <= 0:
        raise api_error(422, "bad_amount", "Enter the amount received.")
    reference = (reference or "").strip()
    if not reference:
        raise api_error(422, "bad_reference", "Enter a reference for this remittance (e.g. the MoMo transaction ID).")
    if db.scalar(select(CashRemittance.id).where(CashRemittance.reference == reference)):
        raise api_error(409, "duplicate", "A remittance with that reference was already recorded.")
    acct = ws2.rider_account(db, rider.id)
    cash = ws2.balances(db, acct.id)["cash_in_hand"]
    if amount > cash:
        raise api_error(409, "too_much", f"{rider.user.profile.full_name} only owes {cedis(cash)} in unremitted COD cash.")
    # apply the normal COD settlement: COD_REMITTANCE + commission split, exactly like a Paystack remittance
    total, _net = ws2.process_cod_remittance(db, rider.id, amount, reference)
    rem = CashRemittance(rider_id=rider.id, amount=total or amount, reference=reference[:60], method=method,
                         note=(note or "")[:200] or None, recorded_by=admin_id)
    db.add(rem)
    db.flush()
    audit_service.record(db, "cash_remittance_recorded", admin_id,
                         detail=f"rider={rider.id} amount={total or amount} ref={reference[:40]}")
    if rider.user_id:
        if method == "SELF":
            body = (f"You recorded handing in {cedis(total or amount)} (ref {reference[:30]}). "
                    "Our team will confirm it arrived; your COD balance is updated.")
        else:
            body = (f"We recorded your remittance of {cedis(total or amount)} (ref {reference[:30]}). "
                    "Your COD balance has been updated.")
        ns.notify(db, rider.user_id, "cash_remittance", "Cash remittance recorded", body,
                  "/rider/dashboard.html#wallet")
    return rem
