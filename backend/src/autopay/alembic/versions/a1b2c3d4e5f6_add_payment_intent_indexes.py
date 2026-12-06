"""add payment_intent indexes

Revision ID: a1b2c3d4e5f6
Revises: fb2b7b64b6c9
Create Date: 2026-12-02 02:45:00.000000

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "fb2b7b64b6c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add performance indexes for payment intent matching and expiration."""
    op.create_index(
        op.f("ix_payment_intents_merchant_id"),
        "payment_intents",
        ["merchant_id"],
        unique=False,
    )
    op.create_index(
        "ix_payment_intents_match",
        "payment_intents",
        ["merchant_id", "status", "expected_amount_tiyins"],
        unique=False,
    )
    op.create_index(
        "ix_payment_intents_base",
        "payment_intents",
        ["merchant_id", "status", "base_amount_tiyins"],
        unique=False,
    )
    op.create_index(
        "ix_payment_intents_expiry",
        "payment_intents",
        ["status", "expires_at"],
        unique=False,
    )


def downgrade() -> None:
    """Remove performance indexes from payment_intents."""
    op.drop_index("ix_payment_intents_expiry", table_name="payment_intents")
    op.drop_index("ix_payment_intents_base", table_name="payment_intents")
    op.drop_index("ix_payment_intents_match", table_name="payment_intents")
    op.drop_index(op.f("ix_payment_intents_merchant_id"), table_name="payment_intents")
