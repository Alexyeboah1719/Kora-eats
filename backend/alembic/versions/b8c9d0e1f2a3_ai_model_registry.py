"""AI model registry + training run history

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-10
"""
from alembic import op
import sqlalchemy as sa


revision = 'b8c9d0e1f2a3'
down_revision = 'a7b8c9d0e1f2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('ai_models',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(length=40), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('artifact_id', sa.String(length=32), nullable=True),
        sa.Column('metrics', sa.JSON(), nullable=True),
        sa.Column('sample_count', sa.Integer(), nullable=False),
        sa.Column('trained_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('activated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('notes', sa.String(length=300), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_ai_models_key', 'ai_models', ['key'])
    op.create_index('ix_ai_models_key_version', 'ai_models', ['key', 'version'], unique=True)

    op.create_table('ai_training_runs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('model_key', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('triggered_by', sa.String(length=60), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=True),
        sa.Column('error', sa.String(length=500), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_ai_training_runs_model_key', 'ai_training_runs', ['model_key'])


def downgrade() -> None:
    op.drop_index('ix_ai_training_runs_model_key', table_name='ai_training_runs')
    op.drop_table('ai_training_runs')
    op.drop_index('ix_ai_models_key_version', table_name='ai_models')
    op.drop_index('ix_ai_models_key', table_name='ai_models')
    op.drop_table('ai_models')
