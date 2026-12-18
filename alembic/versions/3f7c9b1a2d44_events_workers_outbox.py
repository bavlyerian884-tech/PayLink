"""Add transactional outbox and durable worker scheduling fields.

Revision ID: 3f7c9b1a2d44
Revises: ad468599dd61
"""
import sqlalchemy as sa

from alembic import op

revision = "3f7c9b1a2d44"
down_revision = "ad468599dd61"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table("outbox_events",
        sa.Column("outbox_event_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.String(255), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("locked_by", sa.String(120)),
        sa.Column("last_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("outbox_event_id"),
        sa.UniqueConstraint("event_key", name="uq_outbox_event_key"))
    op.create_index("ix_outbox_ready", "outbox_events", ["status", "available_at"])
    op.create_index("ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"])
    op.create_index("ix_outbox_events_status", "outbox_events", ["status"])
    op.add_column("payments", sa.Column("requery_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("payments", sa.Column("unknown_since", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("next_requery_at", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("requery_last_error", sa.Text()))
    op.create_index("ix_payments_next_requery_at", "payments", ["next_requery_at"])
    op.add_column("notifications", sa.Column("idempotency_key", sa.String(255)))
    op.add_column("notifications", sa.Column("next_attempt_at", sa.DateTime(timezone=True)))
    op.create_index("uq_notifications_idempotency_key", "notifications", ["idempotency_key"], unique=True)
    op.create_index("ix_notifications_next_attempt_at", "notifications", ["next_attempt_at"])
    op.create_index("uq_reconciliation_biller_file", "reconciliation_runs", ["biller_id", "file_name"], unique=True)

def downgrade() -> None:
    op.drop_index("uq_reconciliation_biller_file", table_name="reconciliation_runs")
    op.drop_index("ix_notifications_next_attempt_at", table_name="notifications")
    op.drop_index("uq_notifications_idempotency_key", table_name="notifications")
    op.drop_column("notifications", "next_attempt_at")
    op.drop_column("notifications", "idempotency_key")
    op.drop_index("ix_payments_next_requery_at", table_name="payments")
    op.drop_column("payments", "requery_last_error")
    op.drop_column("payments", "next_requery_at")
    op.drop_column("payments", "unknown_since")
    op.drop_column("payments", "requery_attempts")
    op.drop_index("ix_outbox_events_status", table_name="outbox_events")
    op.drop_index("ix_outbox_events_aggregate_id", table_name="outbox_events")
    op.drop_index("ix_outbox_ready", table_name="outbox_events")
    op.drop_table("outbox_events")
