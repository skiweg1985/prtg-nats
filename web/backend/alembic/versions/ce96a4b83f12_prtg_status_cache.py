"""Cache the last successful PRTG observation separately from registration.

Revision ID: ce96a4b83f12
Revises: f3a8c61d2b47
Create Date: 2026-12-15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ce96a4b83f12"
down_revision: str | None = "f3a8c61d2b47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("probe_record") as batch_op:
        batch_op.add_column(
            sa.Column(
                "prtg_declined_object_ids",
                sa.JSON(),
                nullable=False,
                server_default="[]",
            )
        )
        batch_op.add_column(sa.Column("prtg_status", sa.String(32), nullable=True))
        batch_op.add_column(
            sa.Column(
                "prtg_status_checked_at", sa.DateTime(timezone=True), nullable=True
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("probe_record") as batch_op:
        batch_op.drop_column("prtg_status_checked_at")
        batch_op.drop_column("prtg_status")
        batch_op.drop_column("prtg_declined_object_ids")
