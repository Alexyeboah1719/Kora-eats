"""notification preferences + push subscription device info/active flag

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-10
"""
from alembic import op
import sqlalchemy as sa


revision = 'a7b8c9d0e1f2'
down_revision = 'f6a7b8c9d0e1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('notification_preferences',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('orders_enabled', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('delivery_enabled', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('payments_enabled', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('account_enabled', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('promotions_enabled', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('recommendations_enabled', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id')
    )
    op.add_column('push_subscriptions', sa.Column('device_info', sa.String(length=200), nullable=True))
    op.add_column('push_subscriptions', sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False))


def downgrade() -> None:
    op.drop_column('push_subscriptions', 'is_active')
    op.drop_column('push_subscriptions', 'device_info')
    op.drop_table('notification_preferences')
