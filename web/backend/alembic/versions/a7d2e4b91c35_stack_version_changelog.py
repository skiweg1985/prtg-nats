"""stack version changelog

The update check now brings the branch tip's CHANGELOG.md along, so the
Updates page can show the release notes of what an update would install. Two
columns on the cached row: the changelog itself and the newest version the
checkout's changelog names. Both default to empty, which is what a row
written before this check ran honestly holds.

Revision ID: a7d2e4b91c35
Revises: ce96a4b83f12
Create Date: 2026-12-15 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7d2e4b91c35"
down_revision: str | None = "ce96a4b83f12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("stack_version", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("changelog", sa.Text(), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column(
                "checkout_version",
                sa.String(length=64),
                nullable=False,
                server_default="",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("stack_version", schema=None) as batch_op:
        batch_op.drop_column("checkout_version")
        batch_op.drop_column("changelog")
