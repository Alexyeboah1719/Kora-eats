"""chat_aliases: learned 'did you mean' corrections from assistant chats

Revision ID: d0e1f2a3b4c5
Revises: b8c9d0e1f2a3
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = 'd0e1f2a3b4c5'
down_revision = 'b8c9d0e1f2a3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'chat_aliases',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('typed', sa.String(length=60), nullable=False),
        sa.Column('meant', sa.String(length=60), nullable=False),
        sa.Column('kind', sa.String(length=10), server_default='menu', nullable=False),
        sa.Column('shown', sa.Integer(), server_default='0', nullable=False),
        sa.Column('confirmations', sa.Integer(), server_default='0', nullable=False),
        sa.Column('rejections', sa.Integer(), server_default='0', nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_chat_aliases_typed', 'chat_aliases', ['typed'])
    op.create_index('ix_chat_aliases_pair', 'chat_aliases', ['typed', 'meant', 'kind'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_chat_aliases_pair', table_name='chat_aliases')
    op.drop_index('ix_chat_aliases_typed', table_name='chat_aliases')
    op.drop_table('chat_aliases')
