"""withdrawal balance_before snapshot

The admin withdrawal desk shows the available balance the owner had when they
requested the payout, next to the outstanding deductions. Store it at request
time so later balance changes never rewrite what the admin reviewed.

Revision ID: c1a2b3d4e5f6
Revises: a7f3c9e1b2d4
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa

revision = "c1a2b3d4e5f6"
down_revision = "a7f3c9e1b2d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("withdrawals", sa.Column("balance_before", sa.Numeric(12, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("withdrawals", "balance_before")
