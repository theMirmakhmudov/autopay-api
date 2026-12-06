"""add merchant telegram_id column

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-02 03:05:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add telegram_id column to merchants and backfill existing Merchant_<id> rows."""
    op.add_column("merchants", sa.Column("telegram_id", sa.String(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, name FROM merchants WHERE telegram_id IS NULL")
    ).fetchall()
    for row in rows:
        merchant_id, name = row[0], row[1]
        if isinstance(name, str) and name.startswith("Merchant_"):
            raw_tg_id = name.split("_", 1)[1]
            if raw_tg_id.isdigit():
                conn.execute(
                    sa.text("UPDATE merchants SET telegram_id = :tg_id WHERE id = :id"),
                    {"tg_id": raw_tg_id, "id": merchant_id},
                )

    op.create_index(op.f("ix_merchants_telegram_id"), "merchants", ["telegram_id"], unique=True)


def downgrade() -> None:
    """Remove telegram_id column from merchants."""
    op.drop_index(op.f("ix_merchants_telegram_id"), table_name="merchants")
    op.drop_column("merchants", "telegram_id")
