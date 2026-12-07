"""ai conversation lifecycle: status, guest sessions, context, activity timestamps

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-10
"""
from alembic import op
import sqlalchemy as sa


revision = 'e5f6a7b8c9d0'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('ai_conversations', sa.Column('guest_token', sa.String(length=64), nullable=True))
    op.add_column('ai_conversations', sa.Column('status', sa.String(length=12), server_default='ACTIVE', nullable=False))
    op.add_column('ai_conversations', sa.Column('context', sa.JSON(), nullable=True))
    op.add_column('ai_conversations', sa.Column('last_activity_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('ai_conversations', sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_ai_conversations_guest_token', 'ai_conversations', ['guest_token'])
    # Existing rows predate statuses: they were all usable conversations.
    op.execute("UPDATE ai_conversations SET last_activity_at = created_at")
    op.alter_column('ai_conversations', 'user_id', existing_type=sa.Uuid(), nullable=True)
    # Old chats could leave several open conversations per user — keep the newest, close the rest.
    op.execute("""
        UPDATE ai_conversations SET status = 'CLOSED', closed_at = created_at
        WHERE user_id IS NOT NULL AND status = 'ACTIVE' AND id NOT IN (
            SELECT DISTINCT ON (user_id) id FROM ai_conversations
            WHERE user_id IS NOT NULL ORDER BY user_id, id DESC)""")
    op.execute("""
        UPDATE ai_conversations SET status = 'CLOSED', closed_at = created_at
        WHERE user_id IS NULL AND status = 'ACTIVE' AND id NOT IN (
            SELECT DISTINCT ON (guest_token) id FROM ai_conversations
            WHERE user_id IS NULL ORDER BY guest_token, id DESC)""")
    op.create_index('uq_ai_conv_user_open', 'ai_conversations', ['user_id'], unique=True,
                    postgresql_where=sa.text("status IN ('ACTIVE','MINIMISED') AND user_id IS NOT NULL"))
    op.create_index('uq_ai_conv_guest_open', 'ai_conversations', ['guest_token'], unique=True,
                    postgresql_where=sa.text("status IN ('ACTIVE','MINIMISED') AND user_id IS NULL"))


def downgrade() -> None:
    op.drop_index('uq_ai_conv_guest_open', table_name='ai_conversations')
    op.drop_index('uq_ai_conv_user_open', table_name='ai_conversations')
    op.alter_column('ai_conversations', 'user_id', existing_type=sa.Uuid(), nullable=False)
    op.drop_index('ix_ai_conversations_guest_token', table_name='ai_conversations')
    op.drop_column('ai_conversations', 'closed_at')
    op.drop_column('ai_conversations', 'last_activity_at')
    op.drop_column('ai_conversations', 'context')
    op.drop_column('ai_conversations', 'status')
    op.drop_column('ai_conversations', 'guest_token')
