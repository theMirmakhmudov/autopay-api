"""security hardening constraints, merchant ban flag, and secret encryption

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-19 02:10:00.000000

"""

import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from cryptography.fernet import Fernet

# revision identifiers, used by Alembic.
revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ENC_PREFIX = "enc:"


def _deduplicate_processed_payments(conn: sa.Connection) -> None:
    """Safely collapse duplicate (merchant_id, chat_username, message_id) rows."""
    dup_groups = conn.execute(
        sa.text(
            """
            SELECT merchant_id, chat_username, message_id, MIN(id) AS keep_id
            FROM processed_payments
            GROUP BY merchant_id, chat_username, message_id
            HAVING COUNT(*) > 1
            """
        )
    ).fetchall()

    for merchant_id, chat_username, message_id, keep_id in dup_groups:
        dup_ids = [
            row[0]
            for row in conn.execute(
                sa.text(
                    """
                    SELECT id FROM processed_payments
                    WHERE merchant_id = :mid
                      AND chat_username = :chat
                      AND message_id = :msg_id
                      AND id != :keep_id
                    """
                ),
                {
                    "mid": merchant_id,
                    "chat": chat_username,
                    "msg_id": message_id,
                    "keep_id": keep_id,
                },
            ).fetchall()
        ]
        for dup_id in dup_ids:
            conn.execute(
                sa.text(
                    """
                    UPDATE payment_intents
                    SET matched_payment_id = :keep_id
                    WHERE matched_payment_id = :dup_id
                    """
                ),
                {"keep_id": keep_id, "dup_id": dup_id},
            )
            conn.execute(
                sa.text("DELETE FROM processed_payments WHERE id = :dup_id"),
                {"dup_id": dup_id},
            )


def _normalize_pending_intents(conn: sa.Connection) -> None:
    """Expire overdue PENDING intents and resolve any duplicate active amount rows."""
    conn.execute(
        sa.text(
            """
            UPDATE payment_intents
            SET status = 'EXPIRED'
            WHERE status = 'PENDING' AND expires_at <= CURRENT_TIMESTAMP
            """
        )
    )

    dup_intents = conn.execute(
        sa.text(
            """
            SELECT merchant_id, expected_amount_tiyins
            FROM payment_intents
            WHERE status = 'PENDING'
            GROUP BY merchant_id, expected_amount_tiyins
            HAVING COUNT(*) > 1
            """
        )
    ).fetchall()

    for merchant_id, expected_amount in dup_intents:
        rows = conn.execute(
            sa.text(
                """
                SELECT id FROM payment_intents
                WHERE merchant_id = :mid
                  AND expected_amount_tiyins = :amt
                  AND status = 'PENDING'
                ORDER BY created_at DESC, id DESC
                """
            ),
            {"mid": merchant_id, "amt": expected_amount},
        ).fetchall()
        for stale_row in rows[1:]:
            conn.execute(
                sa.text("UPDATE payment_intents SET status = 'EXPIRED' WHERE id = :id"),
                {"id": stale_row[0]},
            )


def _encrypt_legacy_webhook_secrets(conn: sa.Connection) -> None:
    """Encrypt plaintext webhook_secret rows when ENCRYPTION_KEY is configured."""
    raw_key = os.environ.get("ENCRYPTION_KEY", "").strip()
    if not raw_key:
        return
    fernet = Fernet(raw_key.encode("utf-8"))
    rows = conn.execute(
        sa.text(
            "SELECT id, webhook_secret FROM merchants WHERE webhook_secret IS NOT NULL AND webhook_secret != ''"
        )
    ).fetchall()
    for merchant_id, secret in rows:
        if isinstance(secret, str) and not secret.startswith(_ENC_PREFIX):
            encrypted = _ENC_PREFIX + fernet.encrypt(secret.encode("utf-8")).decode("utf-8")
            conn.execute(
                sa.text("UPDATE merchants SET webhook_secret = :secret WHERE id = :id"),
                {"secret": encrypted, "id": merchant_id},
            )


def upgrade() -> None:
    """Add merchant ban column, deduplicate data, add uniqueness indexes, and encrypt secrets."""
    op.add_column(
        "merchants",
        sa.Column("is_banned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    conn = op.get_bind()
    _deduplicate_processed_payments(conn)
    _normalize_pending_intents(conn)
    _encrypt_legacy_webhook_secrets(conn)

    op.create_index(
        "uq_processed_payments_merchant_chat_msg",
        "processed_payments",
        ["merchant_id", "chat_username", "message_id"],
        unique=True,
    )
    op.create_index(
        "uq_payment_intents_active_amount",
        "payment_intents",
        ["merchant_id", "expected_amount_tiyins"],
        unique=True,
        sqlite_where=sa.text("status = 'PENDING'"),
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    """Remove security hardening constraints and merchant ban column."""
    op.drop_index("uq_payment_intents_active_amount", table_name="payment_intents")
    op.drop_index("uq_processed_payments_merchant_chat_msg", table_name="processed_payments")
    op.drop_column("merchants", "is_banned")
