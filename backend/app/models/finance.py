"""Financial records that sit on top of the wallet ledger.

The LEDGER (wallet_accounts + ledger_entries) stays the single source of truth for
what vendors, riders and the platform have earned. This module adds the records that
describe REAL money movement outside the ledger:

  * PaystackSettlement      - money Paystack actually settled into the admin's external
                              payout account (bank / mobile money), reconciled against
                              the verified payments it covers. An internal accounting
                              record - it is NOT a Paystack balance.
  * SettlementTransaction   - which verified payments a settlement covered.
  * RefundRequest           - a customer's ask for money back, with the full review
                              trail and either a Paystack refund or a manual payout.
  * CashRemittance          - cash a rider (or vendor) handed to the admin outside
                              Paystack, recorded for reconciliation.

Nothing here changes a balance by itself: balances only move through ledger entries,
and these tables only describe obligations and external settlements.
"""
import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.db.base import Base


class SettlementStatus(str, enum.Enum):
    PENDING = "PENDING"                          # recorded, waiting for the money / details
    SETTLED = "SETTLED"                          # actual amount received matches the expected total
    PARTIALLY_SETTLED = "PARTIALLY_SETTLED"      # less arrived than expected (rest still coming)
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"   # a difference needs investigating
    DISPUTED = "DISPUTED"                        # admin flagged it as wrong / under dispute


class PaystackSettlement(Base):
    """One batch of Paystack collections that landed in the admin's external payout account.

    Paystack (Starter Business) auto-settles collections; this table is how the admin
    records and reconciles what actually arrived. `expected_amount` is computed from the
    verified payments linked through SettlementTransaction; `actual_amount` is what the
    admin says arrived (with a reference and optional proof).
    """
    __tablename__ = "paystack_settlements"

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(60), unique=True)          # admin-entered settlement/bank reference
    settlement_date: Mapped[date] = mapped_column(Date, index=True)
    expected_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    actual_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    fees: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)         # Paystack fees for this batch, if known
    transaction_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[SettlementStatus] = mapped_column(Enum(SettlementStatus, name="settlement_status"),
                                                     default=SettlementStatus.PENDING, index=True)
    proof_url: Mapped[str | None] = mapped_column(String(500))               # settlement advice / receipt upload
    notes: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SettlementTransaction(Base):
    """One verified customer payment covered by a settlement. A payment can belong to at
    most one settlement (unique payment_id) so the same money can never be reconciled twice."""
    __tablename__ = "settlement_transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    settlement_id: Mapped[int] = mapped_column(ForeignKey("paystack_settlements.id", ondelete="CASCADE"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), unique=True, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RefundStatus(str, enum.Enum):
    PENDING_ADMIN_REVIEW = "PENDING_ADMIN_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PROCESSING = "PROCESSING"                # refund is on its way (Paystack) or awaiting manual payment
    NEEDS_ATTENTION = "NEEDS_ATTENTION"      # Paystack needs something (e.g. insufficient pending payout)
    SUCCESSFUL = "SUCCESSFUL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class RefundReason(str, enum.Enum):
    NOT_DELIVERED = "NOT_DELIVERED"
    WRONG_ORDER = "WRONG_ORDER"
    MISSING_ITEMS = "MISSING_ITEMS"
    POOR_QUALITY = "POOR_QUALITY"
    VENDOR_CANCELLED = "VENDOR_CANCELLED"
    ORDER_CANCELLED = "ORDER_CANCELLED"
    DUPLICATE_PAYMENT = "DUPLICATE_PAYMENT"
    OTHER = "OTHER"


REFUND_REASON_LABELS = {
    "NOT_DELIVERED": "Order not delivered",
    "WRONG_ORDER": "Wrong order delivered",
    "MISSING_ITEMS": "Missing items",
    "POOR_QUALITY": "Poor food quality",
    "VENDOR_CANCELLED": "Vendor cancelled the order",
    "ORDER_CANCELLED": "Order was cancelled",
    "DUPLICATE_PAYMENT": "Duplicate payment",
    "OTHER": "Other",
}


class RefundRoute(str, enum.Enum):
    PAYSTACK = "PAYSTACK"      # returned through the original Paystack transaction (online payments only)
    MANUAL = "MANUAL"          # admin sends the money by hand (cash orders, or Paystack could not complete it)


class RefundRequest(Base):
    """A customer's request for money back on an order.

    Online orders try the Paystack Refunds API first (money returns through the original
    payment route). Cash orders - and online orders whose Paystack refund failed - are
    refunded MANUALLY by the admin, who records the external reference and proof.
    """
    __tablename__ = "refund_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(60), unique=True)         # our reference, e.g. KER-XXXX
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    reason: Mapped[RefundReason] = mapped_column(Enum(RefundReason, name="refund_reason"))
    explanation: Mapped[str | None] = mapped_column(String(500))
    evidence_name: Mapped[str | None] = mapped_column(String(255))          # private document the customer uploaded
    requested_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    route: Mapped[RefundRoute | None] = mapped_column(Enum(RefundRoute, name="refund_route"))
    status: Mapped[RefundStatus] = mapped_column(Enum(RefundStatus, name="refund_status"),
                                                  default=RefundStatus.PENDING_ADMIN_REVIEW, index=True)

    # Where a MANUAL refund should be sent (customer supplies MoMo / bank details).
    payout_type: Mapped[str | None] = mapped_column(String(20))             # MOBILE_MONEY | BANK
    payout_provider_code: Mapped[str | None] = mapped_column(String(20))
    payout_provider_name: Mapped[str | None] = mapped_column(String(80))
    payout_account_number: Mapped[str | None] = mapped_column(String(32))
    payout_account_name: Mapped[str | None] = mapped_column(String(100))

    # Paystack refund tracking.
    provider_refund_id: Mapped[str | None] = mapped_column(String(60), index=True)
    provider_status: Mapped[str | None] = mapped_column(String(30))
    paystack_failure_reason: Mapped[str | None] = mapped_column(String(300))

    # Manual refund evidence: the admin's external payment reference and proof.
    external_reference: Mapped[str | None] = mapped_column(String(80))
    proof_url: Mapped[str | None] = mapped_column(String(500))

    admin_note: Mapped[str | None] = mapped_column(String(300))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CashRemittance(Base):
    """Cash a rider handed to the admin outside Paystack (physical MoMo / cash drop-off).

    Recording one settles the rider's COD_CASH_COLLECTED ledger entries through the same
    commission logic as a Paystack remittance - the only difference is no online payment.
    """
    __tablename__ = "cash_remittances"

    id: Mapped[int] = mapped_column(primary_key=True)
    rider_id: Mapped[int] = mapped_column(ForeignKey("delivery_riders.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    reference: Mapped[str] = mapped_column(String(60), unique=True)
    method: Mapped[str] = mapped_column(String(10), default="MANUAL")        # MANUAL | PAYSTACK
    status: Mapped[str] = mapped_column(String(10), default="RECORDED")      # RECORDED | VOID
    note: Mapped[str | None] = mapped_column(String(200))
    recorded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
