"""login activity fields on audit log

Revision ID: c7d8e9f0a1b2
Revises: b7e4f1a2c3d4
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa


revision = 'c7d8e9f0a1b2'
down_revision = 'b7e4f1a2c3d4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('audit_logs', sa.Column('device', sa.String(length=120), nullable=True))
    op.add_column('audit_logs', sa.Column('location', sa.String(length=120), nullable=True))


def downgrade() -> None:
    op.drop_column('audit_logs', 'location')
    op.drop_column('audit_logs', 'device')
