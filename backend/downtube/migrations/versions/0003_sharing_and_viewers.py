"""sharing (videos/channels) and viewer accounts

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-06 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("videos", schema=None) as b:
        b.add_column(sa.Column("shared", sa.Boolean(), nullable=True))
    with op.batch_alter_table("channels", schema=None) as b:
        b.add_column(sa.Column("shared", sa.Boolean(), nullable=True))
    with op.batch_alter_table("users", schema=None) as b:
        b.add_column(sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("login_count", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(
            sa.Column(
                "status",
                sa.Enum("active", "pending", "blocked", name="userstatus", native_enum=False),
                nullable=False,
                server_default="active",
            )
        )
    with op.batch_alter_table("oauth_states", schema=None) as b:
        b.add_column(sa.Column("purpose", sa.String(length=16), nullable=False, server_default="youtube"))


def downgrade() -> None:
    with op.batch_alter_table("oauth_states", schema=None) as b:
        b.drop_column("purpose")
    with op.batch_alter_table("users", schema=None) as b:
        b.drop_column("status")
        b.drop_column("login_count")
        b.drop_column("last_seen_at")
    with op.batch_alter_table("channels", schema=None) as b:
        b.drop_column("shared")
    with op.batch_alter_table("videos", schema=None) as b:
        b.drop_column("shared")
