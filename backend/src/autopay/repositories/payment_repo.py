from datetime import datetime
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import text

from autopay.models.payment import (
    Merchant,
    PaymentIntent,
    ProcessedPayment,
    UnparsedMessage,
    utcnow,
)


class PaymentRepository:
    def __init__(self, db: Session):
        self.db = db

    # --- Merchant ---
    def get_merchant_by_api_key(self, api_key_hash: str) -> Optional[Merchant]:
        return self.db.query(Merchant).filter(Merchant.api_key_hash == api_key_hash).first()

    def get_merchant_by_id(self, merchant_id: str) -> Optional[Merchant]:
        return self.db.query(Merchant).filter(Merchant.id == merchant_id).first()

    def lock_merchant(self, merchant_id: str) -> Optional[Merchant]:
        """Acquire a row lock on the merchant to serialize concurrent intent creation."""
        return (
            self.db.query(Merchant)
            .filter(Merchant.id == merchant_id)
            .with_for_update()
            .first()
        )

    def update_merchant_webhook(self, merchant_id: str, webhook_url: str):
        """Fix #11: Allow merchants to update their webhook URL."""
        merchant = self.get_merchant_by_id(merchant_id)
        if merchant:
            merchant.webhook_url = webhook_url
            self.db.commit()
            self.db.refresh(merchant)
        return merchant

    # --- Intents ---
    def expire_merchant_stale_intents(self, merchant_id: str) -> list[str]:
        """
        Mark overdue PENDING intents for merchant_id as EXPIRED inside the current
        transaction (before releasing the merchant row lock). Returns expired IDs.
        """
        now = utcnow()
        stale_rows = (
            self.db.query(PaymentIntent.id)
            .filter(
                PaymentIntent.merchant_id == merchant_id,
                PaymentIntent.status == "PENDING",
                PaymentIntent.expires_at <= now,
            )
            .all()
        )
        stale_ids = [str(row[0]) for row in stale_rows]
        if stale_ids:
            (
                self.db.query(PaymentIntent)
                .filter(
                    PaymentIntent.id.in_(stale_ids),
                    PaymentIntent.status == "PENDING",
                    PaymentIntent.expires_at <= now,
                )
                .update({"status": "EXPIRED"}, synchronize_session="fetch")
            )
        return stale_ids

    def create_intent(
        self,
        merchant_id: str,
        base_amount_tiyins: int,
        expected_amount_tiyins: int,
        expires_at: datetime,
    ) -> PaymentIntent:
        intent = PaymentIntent(
            merchant_id=merchant_id,
            base_amount_tiyins=base_amount_tiyins,
            expected_amount_tiyins=expected_amount_tiyins,
            expires_at=expires_at,
        )
        self.db.add(intent)
        self.db.commit()
        self.db.refresh(intent)
        return intent

    def get_intent(self, intent_id: str, merchant_id: str) -> Optional[PaymentIntent]:
        return (
            self.db.query(PaymentIntent)
            .filter(PaymentIntent.id == intent_id, PaymentIntent.merchant_id == merchant_id)
            .first()
        )

    def get_active_intent_by_amount(
        self, merchant_id: str, amount_tiyins: int, for_update: bool = False
    ) -> Optional[PaymentIntent]:
        """
        Fix #1: Integer tiyin comparison — no float precision bugs possible.
        Optionally acquires a row lock (SELECT ... FOR UPDATE) for atomic matching.
        """
        now = utcnow()
        query = self.db.query(PaymentIntent).filter(
            PaymentIntent.merchant_id == merchant_id,
            PaymentIntent.expected_amount_tiyins == amount_tiyins,
            PaymentIntent.status == "PENDING",
            PaymentIntent.expires_at > now,
        )
        if for_update:
            query = query.with_for_update()
        return query.first()

    def get_active_expected_amounts_in_range(
        self, merchant_id: str, min_tiyins: int, max_tiyins: int
    ) -> set[int]:
        """Return active PENDING expected amounts in [min_tiyins, max_tiyins] for slot allocation."""
        now = utcnow()
        rows = (
            self.db.query(PaymentIntent.expected_amount_tiyins)
            .filter(
                PaymentIntent.merchant_id == merchant_id,
                PaymentIntent.status == "PENDING",
                PaymentIntent.expires_at > now,
                PaymentIntent.expected_amount_tiyins >= min_tiyins,
                PaymentIntent.expected_amount_tiyins <= max_tiyins,
            )
            .all()
        )
        return {int(row[0]) for row in rows}

    def _notify_status(self, intent_id: str, status: str) -> None:
        """Send a parameterized PostgreSQL NOTIFY event for WebSocket subscribers."""
        try:
            self.db.execute(
                text("SELECT pg_notify('payment_updates', :payload)"),
                {"payload": f"{intent_id}:{status}"},
            )
            self.db.commit()
        except Exception:
            self.db.rollback()  # SQLite fallback during transition/testing

    def notify_expired_intents(self, intent_ids: list[str]) -> None:
        """Emit PostgreSQL NOTIFY events for recently expired intents."""
        for intent_id in intent_ids:
            self._notify_status(intent_id, "EXPIRED")

    def match_and_save_payment(
        self,
        payment_data: dict,
        merchant_id: str,
        amount_tiyins: int,
    ) -> tuple[str, Optional[ProcessedPayment], Optional[PaymentIntent]]:
        """
        Atomically persist a ProcessedPayment and transition the matching PENDING
        PaymentIntent to PAID in a single transaction, enforcing uniqueness and
        preventing race conditions with concurrent webhooks, cancellations, or expiry.

        Returns (outcome, payment, intent) where outcome is one of:
        'MATCHED' | 'UNMATCHED' | 'DUPLICATE'.
        """
        active_intent = self.get_active_intent_by_amount(
            merchant_id, amount_tiyins, for_update=True
        )
        if not active_intent:
            return "UNMATCHED", None, None

        intent_id = str(active_intent.id)
        payment = ProcessedPayment(**{**payment_data, "status": "MATCHED"})
        self.db.add(payment)
        try:
            self.db.flush()
        except IntegrityError:
            self.db.rollback()
            return "DUPLICATE", None, None

        now = utcnow()
        updated = (
            self.db.query(PaymentIntent)
            .filter(
                PaymentIntent.id == intent_id,
                PaymentIntent.status == "PENDING",
                PaymentIntent.expires_at > now,
            )
            .update(
                {"status": "PAID", "matched_payment_id": payment.id},
                synchronize_session="fetch",
            )
        )
        if updated != 1:
            self.db.rollback()
            return "UNMATCHED", None, None

        self.db.commit()
        self._notify_status(intent_id, "PAID")
        self.db.refresh(payment)
        self.db.refresh(active_intent)
        return "MATCHED", payment, active_intent

    def mark_intent_paid(self, intent: PaymentIntent, payment_id: int) -> bool:
        """Atomically mark a PENDING intent as PAID; returns False if already transitioned."""
        updated = (
            self.db.query(PaymentIntent)
            .filter(PaymentIntent.id == intent.id, PaymentIntent.status == "PENDING")
            .update(
                {"status": "PAID", "matched_payment_id": payment_id},
                synchronize_session="fetch",
            )
        )
        if updated != 1:
            self.db.rollback()
            return False

        self.db.commit()
        self._notify_status(str(intent.id), "PAID")
        self.db.refresh(intent)
        return True

    def cancel_intent(self, intent: PaymentIntent) -> Optional[PaymentIntent]:
        """Atomically mark a PENDING intent as CANCELLED and notify WebSocket subscribers."""
        updated = (
            self.db.query(PaymentIntent)
            .filter(PaymentIntent.id == intent.id, PaymentIntent.status == "PENDING")
            .update({"status": "CANCELLED"}, synchronize_session="fetch")
        )
        if updated != 1:
            self.db.rollback()
            return None

        self.db.commit()
        self._notify_status(str(intent.id), "CANCELLED")
        self.db.refresh(intent)
        return intent

    def expire_old_intents(self) -> int:
        """Fix #3/#8: Bulk expire overdue PENDING intents atomically without overwriting PAID/CANCELLED."""
        now = utcnow()
        candidate_ids = [
            str(row[0])
            for row in self.db.query(PaymentIntent.id)
            .filter(PaymentIntent.status == "PENDING", PaymentIntent.expires_at <= now)
            .all()
        ]
        if not candidate_ids:
            return 0

        expired_ids: list[str] = []
        for intent_id in candidate_ids:
            updated = (
                self.db.query(PaymentIntent)
                .filter(
                    PaymentIntent.id == intent_id,
                    PaymentIntent.status == "PENDING",
                    PaymentIntent.expires_at <= now,
                )
                .update({"status": "EXPIRED"}, synchronize_session="fetch")
            )
            if updated == 1:
                expired_ids.append(intent_id)

        self.db.commit()
        for intent_id in expired_ids:
            self._notify_status(intent_id, "EXPIRED")
        return len(expired_ids)

    # --- Webhook Processing ---
    def payment_exists(self, message_id: int, chat_username: str, merchant_id: str) -> bool:
        """Idempotency check scoped to merchant."""
        exists_processed = (
            self.db.query(ProcessedPayment)
            .filter(
                ProcessedPayment.message_id == message_id,
                ProcessedPayment.chat_username == chat_username,
                ProcessedPayment.merchant_id == merchant_id,
            )
            .first()
        )
        if exists_processed:
            return True

        exists_unparsed = (
            self.db.query(UnparsedMessage)
            .filter(
                UnparsedMessage.message_id == message_id,
                UnparsedMessage.chat_username == chat_username,
                UnparsedMessage.merchant_id == merchant_id,
            )
            .first()
        )
        return exists_unparsed is not None

    def save_payment(self, payment_data: dict) -> ProcessedPayment:
        payment = ProcessedPayment(**payment_data)
        self.db.add(payment)
        self.db.commit()
        self.db.refresh(payment)
        return payment

    def save_unparsed_message(
        self,
        message_id: int,
        chat_username: str,
        raw_text: str,
        error_reason: str,
        merchant_id: str,
    ) -> UnparsedMessage:
        unparsed = UnparsedMessage(
            merchant_id=merchant_id,
            message_id=message_id,
            chat_username=chat_username,
            raw_text=raw_text,
            error_reason=error_reason,
        )
        self.db.add(unparsed)
        self.db.commit()
        self.db.refresh(unparsed)
        return unparsed
