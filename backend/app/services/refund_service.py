"""Customer refund requests - the full workflow, not just the no-show food refund.

Money-back rules (Paystack Starter Business account):
  * ONLINE orders: an approved refund first tries the Paystack Refunds API on the
    ORIGINAL transaction (money returns through the original payment route). We never
    mark it successful just because the API accepted it - verify_refund / webhooks decide.
    Paystack refunds draw from pending payouts; on a Starter account that balance is
    usually empty, so NEEDS_ATTENTION is a normal state the admin must resolve.
  * COD orders (cash on delivery / cash on pickup): there is no Paystack payment to
    reverse. The admin refunds by hand and records the external reference + proof.
  * If a Paystack refund definitively fails, the admin may switch the request to MANUAL
    after confirming no successful Paystack refund exists for the same money.

Duplicate protection: one open request per order, amount caps against what was actually
paid and what earlier refunds already returned.
"""
import logging
import secrets
from decimal import Decimal

from fastapi import BackgroundTasks
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.core.money import cedis
from app.core.redact import mask_sensitive
from app.core.timeutil import utcnow
from app.models.finance import REFUND_REASON_LABELS, RefundRequest, RefundReason, RefundRoute, RefundStatus
from app.models.orders import Order, OrderStatus as S
from app.models.payments import Payment, PaymentStatus
from app.models.user import User, UserRole
from app.services import audit_service, notification_service as ns, order_service, payment_providers, wallet_service
from app.services.payment_providers import ProviderError, ProviderRefundStatus, ProviderUnreachable, get_provider

logger = logging.getLogger(__name__)

OPEN = (RefundStatus.PENDING_ADMIN_REVIEW, RefundStatus.APPROVED, RefundStatus.PROCESSING, RefundStatus.NEEDS_ATTENTION)
# Orders a customer may ask a refund on: the food/payment story is settled one way or another.
ELIGIBLE_ORDER_STATES = (S.DELIVERED, S.COLLECTED, S.CANCELLED, S.RETURNED_TO_VENDOR, S.RETURN_DECLINED,
                         S.PAID, S.CONFIRMED, S.PREPARING, S.READY_FOR_PICKUP, S.RIDER_ASSIGNED,
                         S.PICKED_UP, S.OUT_FOR_DELIVERY, S.RIDER_ARRIVED, S.RETURNED, S.ACCEPTED_RETURN)
COMMITTED_REFUND = (RefundStatus.APPROVED, RefundStatus.PROCESSING, RefundStatus.NEEDS_ATTENTION, RefundStatus.SUCCESSFUL)


def q(x) -> Decimal:
    return wallet_service.q(x)


def _order_payment(db: Session, order: Order) -> Payment | None:
    return db.scalar(select(Payment).where(Payment.order_id == order.id, Payment.status == PaymentStatus.SUCCESS)
                     .order_by(Payment.id.desc()).limit(1))


def already_refunded(db: Session, order: Order) -> Decimal:
    """What earlier refund requests already committed or paid back on this order."""
    total = Decimal(db.scalar(select(func.coalesce(func.sum(RefundRequest.approved_amount), 0))
                              .where(RefundRequest.order_id == order.id,
                                     RefundRequest.status.in_(COMMITTED_REFUND))) or 0)
    # the narrow no-show food refund lives on the order itself, not in refund_requests
    if order.food_refund_reference or order.food_refunded_at:
        from app.services import return_service
        total += return_service.refund_amount(order)
    return q(total)


def paid_amount(db: Session, order: Order) -> Decimal:
    """What the customer actually paid for this order: the verified payment for online
    orders, the order total for cash orders."""
    if order.payment_mode == "COD":
        return q(order.total)
    p = _order_payment(db, order)
    return q(p.amount) if p else Decimal("0")


def refundable_amount(db: Session, order: Order) -> Decimal:
    """The most a new refund request on this order could still return."""
    return max(Decimal("0"), q(paid_amount(db, order) - already_refunded(db, order)))


def request_out(r: RefundRequest) -> dict:
    return {"id": r.id, "reference": r.reference, "order_id": r.order_id, "reason": r.reason.value,
            "reason_label": REFUND_REASON_LABELS.get(r.reason.value, r.reason.value),
            "explanation": r.explanation, "requested_amount": float(r.requested_amount),
            "approved_amount": float(r.approved_amount) if r.approved_amount is not None else None,
            "status": r.status.value, "route": r.route.value if r.route else None,
            "external_reference": r.external_reference, "admin_note": r.admin_note,
            "payout": ({"type": r.payout_type, "provider_code": r.payout_provider_code,
                        "provider_name": r.payout_provider_name, "account_number": r.payout_account_number,
                        "account_name": r.payout_account_name} if r.payout_type else None),
            "created_at": r.created_at.isoformat(), "paid_at": r.paid_at.isoformat() if r.paid_at else None}


def admin_out(db: Session, r: RefundRequest) -> dict:
    out = request_out(r)
    o = db.get(Order, r.order_id)
    cust = db.get(User, r.customer_id)
    p = _order_payment(db, o) if o else None
    out.update({"customer_name": cust.profile.full_name if cust and cust.profile else (cust.email if cust else "?"),
                "customer_email": cust.email if cust else None,
                "customer_phone": o.customer_phone if o else None,
                "order_code": o.code if o else None, "order_status": o.status.value if o else None,
                "payment_mode": o.payment_mode if o else None,
                "payment_reference": p.reference if p else None,
                "payment_amount": float(p.amount) if p else None,
                "payment_method": p.method if p else None,
                "already_refunded": float(already_refunded(db, o)) if o else 0,
                "refundable_remaining": float(refundable_amount(db, o)) if o else 0,
                "evidence_name": r.evidence_name, "provider_refund_id": r.provider_refund_id,
                "provider_status": r.provider_status, "paystack_failure_reason": r.paystack_failure_reason,
                "proof_url": r.proof_url, "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None})
    from app.services import finance_service
    out["funds_available"] = float(finance_service.available_for_payouts(db, exclude_refund_id=r.id))
    return out


# ------------------------------------------------------------------ customer side
def create_request(db: Session, customer: User, *, order_id: int, reason: str, explanation: str | None,
                   amount: Decimal | None, payout: dict | None, evidence_name: str | None,
                   background: BackgroundTasks | None = None) -> RefundRequest:
    order = order_service.lock_order(db, order_id)
    if order is None or order.customer_id != customer.id:
        raise api_error(404, "not_found", "Order not found.")
    if order.status not in ELIGIBLE_ORDER_STATES:
        raise api_error(409, "not_refundable", "This order isn't eligible for a refund right now.")
    if order.status == S.REFUNDED:
        raise api_error(409, "already_refunded", "This order was already refunded.")
    try:
        reason_enum = RefundReason(reason)
    except ValueError:
        raise api_error(422, "bad_reason", "Choose a valid refund reason.")
    if db.scalar(select(RefundRequest.id).where(RefundRequest.order_id == order.id,
                                              RefundRequest.status.in_(OPEN))):
        raise api_error(409, "refund_exists", "A refund request is already open for this order.")

    remaining = refundable_amount(db, order)
    if remaining <= 0:
        raise api_error(409, "nothing_to_refund", "There is nothing left to refund on this order.")
    requested = q(amount) if amount is not None else remaining
    if requested <= 0 or requested > remaining:
        raise api_error(422, "bad_amount", f"The refund amount must be between GH₵0.01 and {cedis(remaining)}.")

    if order.payment_mode == "COD":
        # Cash orders are never refunded: the customer paid the rider or the vendor directly, so there is
        # no platform-held money to return. Undelivered COD orders become a customer DEBT instead
        # (see return_service / debt_service); delivered-order disputes go through support.
        raise api_error(409, "cod_not_refundable",
                        "Cash orders can't be refunded — the payment went straight to the restaurant or rider. "
                        "If your order never arrived, it is handled as an account balance instead. Contact support.")

    r = RefundRequest(reference="KER-" + secrets.token_hex(8), customer_id=customer.id, order_id=order.id,
                      reason=reason_enum, explanation=(explanation or "")[:500] or None,
                      evidence_name=evidence_name, requested_amount=requested, status=RefundStatus.PENDING_ADMIN_REVIEW)
    if payout:
        r.payout_type = payout.get("type")
        r.payout_provider_code = (payout.get("provider_code") or "")[:20] or None
        r.payout_provider_name = (payout.get("provider_name") or "")[:80] or None
        r.payout_account_number = (payout.get("account_number") or "")[:32]
        r.payout_account_name = (payout.get("account_name") or "")[:100]
    db.add(r)
    db.flush()
    audit_service.record(db, "refund_requested", customer.id, detail=f"order={order.code} {requested} {reason}")
    for admin_id in db.scalars(select(User.id).where(User.role == UserRole.ADMIN, User.is_active.is_(True))).all():
        ns.notify(db, admin_id, "refund_request", "New refund request",
                  f"Order {order.code}: {customer.profile.full_name if customer.profile else customer.email} asked for "
                  f"{cedis(requested)} ({reason}). Review it under Admin → Refunds.", "/admin/dashboard.html#refunds",
                  background=background)
    ns.notify(db, customer.id, "refund_request", "Refund request received",
              f"We received your refund request for order {order.code} ({cedis(requested)}). We'll review it shortly.",
              f"/order.html?id={order.id}", background=background)
    return r


def my_requests(db: Session, customer: User, limit: int = 50) -> list[dict]:
    rows = db.scalars(select(RefundRequest).where(RefundRequest.customer_id == customer.id)
                      .order_by(RefundRequest.id.desc()).limit(limit)).all()
    return [request_out(r) for r in rows]


def get_mine(db: Session, customer: User, refund_id: int) -> RefundRequest:
    r = db.get(RefundRequest, refund_id)
    if r is None or r.customer_id != customer.id:
        raise api_error(404, "not_found", "Refund request not found.")
    return r


def cancel(db: Session, r: RefundRequest, customer: User) -> RefundRequest:
    if r.customer_id != customer.id:
        raise api_error(404, "not_found", "Refund request not found.")
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.status != RefundStatus.PENDING_ADMIN_REVIEW:
        raise api_error(409, "too_late", "This refund request is already being processed.")
    r.status = RefundStatus.CANCELLED
    audit_service.record(db, "refund_cancelled", customer.id, detail=f"{r.reference}")
    return r


# ------------------------------------------------------------------ admin review
def approve(db: Session, r: RefundRequest, admin: User, amount: Decimal | None = None,
            background: BackgroundTasks | None = None) -> RefundRequest:
    """Approve a refund (full or partial). Online orders try Paystack first; a failed or
    unreachable Paystack refund can be switched to the manual route. Cash orders are never
    refundable - reject any COD request instead."""
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.status != RefundStatus.PENDING_ADMIN_REVIEW:
        raise api_error(409, "not_pending", "This refund request isn't waiting for review.")
    order = db.get(Order, r.order_id)
    if order.payment_mode == "COD":
        raise api_error(409, "cod_not_refundable", "Cash orders can't be refunded - the customer paid the restaurant or rider directly.")
    approved = q(amount) if amount is not None else r.requested_amount
    if approved <= 0 or approved > r.requested_amount:
        raise api_error(422, "bad_amount", f"Approve an amount up to the requested {cedis(r.requested_amount)}.")
    if approved > refundable_amount(db, order):
        raise api_error(409, "exceeds_refundable",
                        f"Only {cedis(refundable_amount(db, order))} is still refundable on this order.")

    r.approved_amount, r.reviewed_by, r.reviewed_at = approved, admin.id, utcnow()
    audit_service.record(db, "refund_approved", admin.id, detail=f"{r.reference} {approved}")

    # online order: try the Paystack Refunds API on the original transaction first
    r.route = RefundRoute.PAYSTACK
    try:
        _send_paystack_refund(db, r, order, background)
    except ProviderUnreachable as e:
        logger.warning("refund %s: Paystack unreachable: %s", r.reference, e)
        r.status = RefundStatus.NEEDS_ATTENTION
        r.paystack_failure_reason = "Could not reach Paystack to start the refund. Try again or switch to a manual refund."
    except ProviderError as e:
        logger.error("refund %s refused by Paystack: %s", r.reference, e)
        r.status = RefundStatus.FAILED
        r.paystack_failure_reason = mask_sensitive(e)[:300]
    db.flush()
    return r


def _send_paystack_refund(db: Session, r: RefundRequest, order: Order, background=None) -> None:
    p = _order_payment(db, order)
    if p is None:
        raise ProviderError("No successful payment found for this order")
    result = get_provider(p.provider).refund(db, reference=p.reference, amount=r.approved_amount,
                                              currency=p.currency, reason=f"KORA EATS refund {r.reference} order {order.code}")
    r.provider_refund_id = (result.refund_reference or "")[:60] or None
    if result.status == "FAILED":
        r.status, r.paystack_failure_reason = RefundStatus.FAILED, (result.reason or "Paystack refused the refund")[:300]
        _notify_admins_refund_issue(db, r, order, background)
        return
    # accepted (pending/processing): only a later verify/webhook can call it successful
    r.provider_status = "pending"
    r.status = RefundStatus.PROCESSING
    _notify_customer(db, r, order, "refund_processing",
                     f"Your refund of {cedis(r.approved_amount)} for order {order.code} was approved and is being "
                     "sent back to your original payment method.", background)


def apply_provider_status(db: Session, r: RefundRequest, res: ProviderRefundStatus,
                          background: BackgroundTasks | None = None) -> bool:
    """Move a Paystack refund to its real state. Returns True if anything changed."""
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.route != RefundRoute.PAYSTACK or r.status in (RefundStatus.SUCCESSFUL, RefundStatus.FAILED,
                                                     RefundStatus.CANCELLED, RefundStatus.REJECTED):
        return False
    order = db.get(Order, r.order_id)
    changed = False
    if res.status == "SUCCESSFUL":
        r.status, r.provider_status, r.paid_at = RefundStatus.SUCCESSFUL, "processed", utcnow()
        r.paystack_failure_reason = None
        audit_service.record(db, "refund_successful_paystack", None, detail=f"{r.reference} {r.approved_amount}")
        _maybe_close_order(db, r, order, background)
        changed = True
    elif res.status == "NEEDS_ATTENTION":
        if r.status != RefundStatus.NEEDS_ATTENTION:
            r.status = RefundStatus.NEEDS_ATTENTION
            _notify_admins_refund_issue(db, r, order, background)
            changed = True
        r.provider_status = "needs-attention"
    elif res.status == "FAILED":
        r.status, r.provider_status = RefundStatus.FAILED, "failed"
        r.paystack_failure_reason = (res.reason or "Paystack reported the refund as failed")[:300]
        _notify_admins_refund_issue(db, r, order, background)
        _notify_customer(db, r, order, "refund_failed",
                         f"Your refund for order {order.code if order else ''} could not be completed automatically. "
                         "Our team will contact you about an alternative.", background)
        changed = True
    else:                                            # PROCESSING / still pending
        if r.status != RefundStatus.PROCESSING:
            r.status = RefundStatus.PROCESSING
            changed = True
        r.provider_status = "processing"
    db.flush()
    return changed


def _maybe_close_order(db: Session, r: RefundRequest, order: Order, background) -> None:
    """A refund that returns EVERYTHING still refundable on the order closes it as REFUNDED
    (which reverses the posted earnings exactly once). Partial refunds leave earnings alone."""
    if order is None or order.status == S.REFUNDED:
        return
    # recompute what remains refundable AFTER this success: earlier committed amounts already counted
    remaining_after = refundable_amount(db, order)
    if remaining_after <= Decimal("0.01") and order.status in (S.DELIVERED, S.COLLECTED, S.CANCELLED,
                                                             S.RETURNED_TO_VENDOR, S.RETURN_DECLINED):
        order_service.change_status(db, order, S.REFUNDED, "admin", None, f"Refund {r.reference} paid", background)


def verify_open_refunds(db: Session, limit: int = 50) -> int:
    """Scheduler: ask Paystack for the real status of every in-flight Paystack refund."""
    n = 0
    rows = db.scalars(select(RefundRequest).where(RefundRequest.route == RefundRoute.PAYSTACK,
                                                RefundRequest.status.in_([RefundStatus.PROCESSING,
                                                                          RefundStatus.NEEDS_ATTENTION,
                                                                          RefundStatus.APPROVED]),
                                                RefundRequest.provider_refund_id.is_not(None))
                      .order_by(RefundRequest.id).limit(limit)).all()
    for r in rows:
        try:
            res = get_provider().verify_refund(db, r.provider_refund_id)
            if apply_provider_status(db, r, res):
                n += 1
        except ProviderError as e:
            logger.warning("could not verify refund %s: %s", r.reference, e)
    db.commit()
    return n


def handle_refund_webhook(db: Session, background: BackgroundTasks | None = None) -> int:
    """A refund.* webhook arrived (signature already checked). We never trust the body:
    re-verify every open Paystack refund directly."""
    return verify_open_refunds(db)


# ------------------------------------------------------------------ manual refunds & admin actions
def mark_manual_paid(db: Session, r: RefundRequest, admin: User, external_reference: str,
                     proof_url: str | None = None, background: BackgroundTasks | None = None) -> RefundRequest:
    """The admin confirms they actually sent a MANUAL refund (cash orders, or a Paystack
    refund that could not complete). Requires the external transaction reference."""
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.route != RefundRoute.MANUAL:
        raise api_error(409, "not_manual", "This refund isn't on the manual route.")
    if r.status not in (RefundStatus.PROCESSING, RefundStatus.NEEDS_ATTENTION, RefundStatus.APPROVED):
        raise api_error(409, "not_payable", "This refund isn't waiting to be paid.")
    ref = (external_reference or "").strip()
    if not ref:
        raise api_error(422, "reference_required", "Enter the transaction reference from your bank / MoMo send.")
    if not r.payout_account_number:
        raise api_error(409, "no_destination", "The customer hasn't provided a refund destination.")
    from app.services import finance_service
    finance_service.assert_payout_funds(db, r.approved_amount or r.requested_amount, "refund",
                                        exclude_refund_id=r.id, settled_only=True)
    r.status, r.external_reference, r.proof_url, r.paid_at = RefundStatus.SUCCESSFUL, ref[:80], (proof_url or None), utcnow()
    audit_service.record(db, "refund_paid_manual", admin.id, detail=f"{r.reference} {r.approved_amount} ext={ref[:40]}")
    order = db.get(Order, r.order_id)
    _maybe_close_order(db, r, order, background)
    _notify_customer(db, r, order, "refund_successful",
                     f"Your refund of {cedis(r.approved_amount or r.requested_amount)} for order {order.code if order else ''} "
                     f"was sent (ref {ref[:30]}).", background)
    return r


def mark_failed(db: Session, r: RefundRequest, admin: User, reason: str,
                background: BackgroundTasks | None = None) -> RefundRequest:
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.status in (RefundStatus.SUCCESSFUL, RefundStatus.FAILED, RefundStatus.REJECTED, RefundStatus.CANCELLED):
        raise api_error(409, "closed", "This refund request is already closed.")
    r.status = RefundStatus.FAILED
    r.admin_note = (reason or "")[:300] or r.admin_note
    audit_service.record(db, "refund_failed", admin.id, detail=f"{r.reference}: {reason[:100]}")
    order = db.get(Order, r.order_id)
    _notify_customer(db, r, order, "refund_failed",
                     f"Your refund request for order {order.code if order else ''} could not be completed. "
                     "Contact support for help.", background)
    return r


def switch_to_manual(db: Session, r: RefundRequest, admin: User, reason: str,
                     background: BackgroundTasks | None = None) -> RefundRequest:
    """After a definitive Paystack refund failure, the admin may refund by hand instead.
    We verify no successful Paystack refund exists for this money before switching."""
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.route != RefundRoute.PAYSTACK or r.status not in (RefundStatus.FAILED, RefundStatus.NEEDS_ATTENTION):
        raise api_error(409, "cannot_switch", "Only a failed or needs-attention Paystack refund can switch to manual.")
    if r.provider_refund_id:
        try:
            res = get_provider().verify_refund(db, r.provider_refund_id)
            if res.status == "SUCCESSFUL":
                raise api_error(409, "paystack_succeeded",
                                "Paystack reports this refund as already processed - it cannot be paid manually.")
        except ProviderError:
            pass                                            # can't verify: the admin takes responsibility, noted below
    if not r.payout_account_number:
        raise api_error(409, "no_destination", "The customer hasn't provided a refund destination. Ask them to update it first.")
    from app.services import finance_service
    finance_service.assert_payout_funds(db, r.approved_amount or r.requested_amount, "refund",
                                        exclude_refund_id=r.id)
    r.route = RefundRoute.MANUAL
    r.status = RefundStatus.PROCESSING
    r.paystack_failure_reason = f"Switched to manual: {(reason or '')[:200]}".strip(": ")[:300]
    audit_service.record(db, "refund_switched_manual", admin.id, detail=f"{r.reference}: {reason[:100]}")
    order = db.get(Order, r.order_id)
    _notify_customer(db, r, order, "refund_processing",
                     f"Your refund of {cedis(r.approved_amount or r.requested_amount)} for order {order.code if order else ''} "
                     "is being arranged. We'll confirm once it's sent.", background)
    return r


def reject(db: Session, r: RefundRequest, admin: User, reason: str,
           background: BackgroundTasks | None = None) -> RefundRequest:
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update())
    if r.status != RefundStatus.PENDING_ADMIN_REVIEW:
        raise api_error(409, "not_pending", "This refund request isn't waiting for review.")
    r.status, r.reviewed_by, r.reviewed_at, r.admin_note = RefundStatus.REJECTED, admin.id, utcnow(), (reason or "")[:300]
    audit_service.record(db, "refund_rejected", admin.id, detail=f"{r.reference}: {reason[:100]}")
    order = db.get(Order, r.order_id)
    _notify_customer(db, r, order, "refund_rejected",
                     f"Your refund request for order {order.code if order else ''} was declined."
                     + (f" Reason: {reason}" if reason else " Contact support if you have questions."), background)
    return r


def _notify_customer(db: Session, r: RefundRequest, order: Order | None, type_: str, body: str,
                     background=None) -> None:
    ns.notify(db, r.customer_id, type_, "Refund update", body,
              f"/order.html?id={order.id}" if order else "/payments.html", background=background)


def _notify_admins_refund_issue(db: Session, r: RefundRequest, order: Order | None, background=None) -> None:
    for admin_id in db.scalars(select(User.id).where(User.role == UserRole.ADMIN, User.is_active.is_(True))).all():
        ns.notify(db, admin_id, "refund_issue", "Refund needs attention",
                  f"Refund {r.reference} (order {order.code if order else r.order_id}): "
                  f"{r.paystack_failure_reason or 'Paystack reports it needs attention'}. "
                  "Review it under Admin → Refunds.", "/admin/dashboard.html#refunds", background=background)


# scheduler entry point (registered in scheduler.run_cycle)
def reconcile_open(db: Session) -> int:
    try:
        return verify_open_refunds(db)
    except Exception:
        logger.exception("refund reconciliation failed")
        return 0
