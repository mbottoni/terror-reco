"""impression source

Revision ID: b3d1f0c2a9e4
Revises: a7924890843a
Create Date: 2026-12-27 10:00:00.000000

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b3d1f0c2a9e4"
down_revision = "a7924890843a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("impressions", sa.Column("source", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("impressions", "source")
