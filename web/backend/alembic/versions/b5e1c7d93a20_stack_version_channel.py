"""stack version channel

An installation now follows an update channel - stable, preview or
development - instead of a branch. The cached check records which channel it
looked at, the tag the channel offers, and whether that tag is ahead of the
checkout at all. All three default to empty, which is what a row written
before the first check of this kind honestly holds.

Revision ID: b5e1c7d93a20
Revises: a7d2e4b91c35
Create Date: 2026-12-15 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b5e1c7d93a20"
down_revision: str | None = "a7d2e4b91c35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("stack_version", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "channel", sa.String(length=32), nullable=False, server_default=""
            )
        )
        batch_op.add_column(
            sa.Column(
                "remote_version",
                sa.String(length=255),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "remote_relation",
                sa.String(length=16),
                nullable=False,
                server_default="",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("stack_version", schema=None) as batch_op:
        batch_op.drop_column("remote_relation")
        batch_op.drop_column("remote_version")
        batch_op.drop_column("channel")
