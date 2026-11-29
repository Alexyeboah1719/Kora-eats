"""financial management: settlements, refund requests, cash remittances, manual payouts

Revision ID: a7f3c9e1b2d4
Revises: f6e5d4c3b2a1
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "a7f3c9e1b2d4"
down_revision = "f6e5d4c3b2a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- manual payout workflow on withdrawals (Starter Paystack accounts cannot use Transfers)
    for v in ("PENDING_ADMIN_REVIEW", "APPROVED", "CANCELLED"):
        op.execute(f"ALTER TYPE withdrawal_status ADD VALUE IF NOT EXISTS '{v}'")
    op.add_column("withdrawals", sa.Column("external_reference", sa.String(length=80), nullable=True))
    op.add_column("withdrawals", sa.Column("proof_url", sa.String(length=500), nullable=True))
    op.add_column("withdrawals", sa.Column("admin_note", sa.String(length=300), nullable=True))
    op.add_column("withdrawals", sa.Column("paid_by", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_withdrawals_paid_by", "withdrawals", "users", ["paid_by"], ["id"], ondelete="SET NULL")

    # --- payment channel reported by Paystack on verification
    op.add_column("payments", sa.Column("channel", sa.String(length=30), nullable=True))

    # --- Paystack settlement reconciliation
    postgresql.ENUM("PENDING", "SETTLED", "PARTIALLY_SETTLED", "RECONCILIATION_REQUIRED", "DISPUTED",
                    name="settlement_status").create(op.get_bind(), checkfirst=True)
    op.create_table(
        "paystack_settlements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reference", sa.String(length=60), nullable=False, unique=True),
        sa.Column("settlement_date", sa.Date(), nullable=False),
        sa.Column("expected_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("actual_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("fees", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("transaction_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", postgresql.ENUM("PENDING", "SETTLED", "PARTIALLY_SETTLED", "RECONCILIATION_REQUIRED",
                                            "DISPUTED", name="settlement_status", create_type=False),
                  nullable=False, server_default="PENDING"),
        sa.Column("proof_url", sa.String(length=500), nullable=True),
        sa.Column("notes", sa.String(length=300), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_paystack_settlements_settlement_date", "paystack_settlements", ["settlement_date"])
    op.create_index("ix_paystack_settlements_status", "paystack_settlements", ["status"])

    op.create_table(
        "settlement_transactions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("settlement_id", sa.Integer(), sa.ForeignKey("paystack_settlements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("fee", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_settlement_transactions_settlement_id", "settlement_transactions", ["settlement_id"])
    op.create_index("ix_settlement_transactions_payment_id", "settlement_transactions", ["payment_id"])

    # --- customer refund requests
    postgresql.ENUM("NOT_DELIVERED", "WRONG_ORDER", "MISSING_ITEMS", "POOR_QUALITY", "VENDOR_CANCELLED",
                    "ORDER_CANCELLED", "DUPLICATE_PAYMENT", "OTHER", name="refund_reason").create(op.get_bind(), checkfirst=True)
    postgresql.ENUM("PAYSTACK", "MANUAL", name="refund_route").create(op.get_bind(), checkfirst=True)
    postgresql.ENUM("PENDING_ADMIN_REVIEW", "APPROVED", "REJECTED", "PROCESSING", "NEEDS_ATTENTION",
                    "SUCCESSFUL", "FAILED", "CANCELLED", name="refund_status").create(op.get_bind(), checkfirst=True)
    op.create_table(
        "refund_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reference", sa.String(length=60), nullable=False, unique=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reason", postgresql.ENUM("NOT_DELIVERED", "WRONG_ORDER", "MISSING_ITEMS", "POOR_QUALITY",
                                            "VENDOR_CANCELLED", "ORDER_CANCELLED", "DUPLICATE_PAYMENT", "OTHER",
                                            name="refund_reason", create_type=False), nullable=False),
        sa.Column("explanation", sa.String(length=500), nullable=True),
        sa.Column("evidence_name", sa.String(length=255), nullable=True),
        sa.Column("requested_amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("approved_amount", sa.Numeric(10, 2), nullable=True),
        sa.Column("route", postgresql.ENUM("PAYSTACK", "MANUAL", name="refund_route", create_type=False), nullable=True),
        sa.Column("status", postgresql.ENUM("PENDING_ADMIN_REVIEW", "APPROVED", "REJECTED", "PROCESSING",
                                            "NEEDS_ATTENTION", "SUCCESSFUL", "FAILED", "CANCELLED",
                                            name="refund_status", create_type=False),
                  nullable=False, server_default="PENDING_ADMIN_REVIEW"),
        sa.Column("payout_type", sa.String(length=20), nullable=True),
        sa.Column("payout_provider_code", sa.String(length=20), nullable=True),
        sa.Column("payout_provider_name", sa.String(length=80), nullable=True),
        sa.Column("payout_account_number", sa.String(length=32), nullable=True),
        sa.Column("payout_account_name", sa.String(length=100), nullable=True),
        sa.Column("provider_refund_id", sa.String(length=60), nullable=True),
        sa.Column("provider_status", sa.String(length=30), nullable=True),
        sa.Column("paystack_failure_reason", sa.String(length=300), nullable=True),
        sa.Column("external_reference", sa.String(length=80), nullable=True),
        sa.Column("proof_url", sa.String(length=500), nullable=True),
        sa.Column("admin_note", sa.String(length=300), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_refund_requests_customer_id", "refund_requests", ["customer_id"])
    op.create_index("ix_refund_requests_order_id", "refund_requests", ["order_id"])
    op.create_index("ix_refund_requests_status", "refund_requests", ["status"])
    op.create_index("ix_refund_requests_provider_refund_id", "refund_requests", ["provider_refund_id"])
    op.create_index("ix_refund_requests_created_at", "refund_requests", ["created_at"])

    # --- cash remittances recorded by admins (COD settled outside Paystack)
    op.create_table(
        "cash_remittances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("rider_id", sa.Integer(), sa.ForeignKey("delivery_riders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("reference", sa.String(length=60), nullable=False, unique=True),
        sa.Column("method", sa.String(length=10), nullable=False, server_default="MANUAL"),
        sa.Column("status", sa.String(length=10), nullable=False, server_default="RECORDED"),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("recorded_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_cash_remittances_rider_id", "cash_remittances", ["rider_id"])


def downgrade() -> None:
    op.drop_table("cash_remittances")
    op.drop_table("refund_requests")
    op.drop_table("settlement_transactions")
    op.drop_table("paystack_settlements")
    for t in ("settlement_status", "refund_reason", "refund_route", "refund_status"):
        op.execute(f"DROP TYPE IF EXISTS {t}")
    op.drop_constraint("fk_withdrawals_paid_by", "withdrawals", type_="foreignkey")
    op.drop_column("payments", "channel")
    for c in ("paid_by", "admin_note", "proof_url", "external_reference"):
        op.drop_column("withdrawals", c)
    # enum values cannot be removed from a Postgres type; they are harmless leftovers
