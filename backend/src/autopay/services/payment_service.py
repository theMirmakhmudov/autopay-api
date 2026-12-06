import asyncio
import hashlib
import hmac
import json
import logging
from datetime import timedelta
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from autopay.core.security import validate_webhook_url
from autopay.models.payment import PaymentIntent, ProcessedPayment, utcnow
from autopay.repositories.payment_repo import PaymentRepository
from autopay.schemas.payload import (
    CreatePaymentRequest,
    CreatePaymentResponse,
    PaymentStatusResponse,
    TelegramWebhookPayload,
)

logger = logging.getLogger(__name__)

# Max UZS offset allowed (50 UZS = 5000 tiyins, up to 51 concurrent slots per base amount)
MAX_COLLISION_OFFSET_TIYINS = 5000


class CollisionCapExceededError(Exception):
    """Raised when all +0..+50 UZS collision slots for a base amount are occupied."""


class PaymentNotFoundError(Exception):
    """Raised when a payment intent does not exist for the merchant."""


class PaymentNotPendingError(Exception):
    """Raised when an operation requires a PENDING payment intent."""


class PaymentService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = PaymentRepository(db)

    def create_payment_intent(
        self, merchant_id: str, request: CreatePaymentRequest
    ) -> CreatePaymentResponse:
        """
        Creates a payment intent using lowest-free-slot collision resolution
        capped at +50 UZS above the requested base amount.
        """
        expires_at = utcnow() + timedelta(minutes=5)
        base_tiyins = round(request.base_amount * 100)

        self.repo.lock_merchant(merchant_id)
        used_amounts = self.repo.get_active_expected_amounts_in_range(
            merchant_id, base_tiyins, base_tiyins + MAX_COLLISION_OFFSET_TIYINS
        )

        expected_tiyins: Optional[int] = None
        for candidate in range(base_tiyins, base_tiyins + MAX_COLLISION_OFFSET_TIYINS + 1, 100):
            if candidate not in used_amounts:
                expected_tiyins = candidate
                break

        if expected_tiyins is None:
            raise CollisionCapExceededError(
                "Too many concurrent payments for this amount. Please wait a moment and try again."
            )

        has_collision = expected_tiyins != base_tiyins
        force_wait = False

        intent = self.repo.create_intent(
            merchant_id=merchant_id,
            base_amount_tiyins=base_tiyins,
            expected_amount_tiyins=expected_tiyins,
            expires_at=expires_at,
        )

        return CreatePaymentResponse(
            payment_id=str(intent.id),
            status=str(intent.status),
            base_amount=float(intent.base_amount_tiyins) / 100.0,
            has_collision=has_collision,
            force_wait=force_wait,
            expected_amount=float(intent.expected_amount_tiyins) / 100.0,
            expires_at=intent.expires_at,  # type: ignore
        )

    def get_payment_status(self, merchant_id: str, payment_id: str) -> PaymentStatusResponse:
        """Fetch status details for a merchant's payment intent."""
        intent = self.repo.get_intent(payment_id, merchant_id)
        if not intent:
            raise PaymentNotFoundError("Payment not found")
        return PaymentStatusResponse(
            payment_id=str(intent.id),
            status=str(intent.status),
            expected_amount=intent.expected_amount,
            expires_at=intent.expires_at,  # type: ignore
        )

    def cancel_payment_intent(self, merchant_id: str, payment_id: str) -> PaymentIntent:
        """Cancel a PENDING payment intent for the merchant."""
        intent = self.repo.get_intent(payment_id, merchant_id)
        if not intent:
            raise PaymentNotFoundError("Payment not found")
        if intent.status != "PENDING":
            raise PaymentNotPendingError(
                f"Cannot cancel a payment with status '{intent.status}'"
            )
        return self.repo.cancel_intent(intent)

    def process_telegram_webhook(self, payload: TelegramWebhookPayload, merchant_id: str) -> dict:
        """
        Parses and matches an incoming Telegram message to a pending PaymentIntent.
        Fix #1: Comparison done in tiyins.
        Fix #2: Webhook firing is async-safe.
        """
        from autopay.services.parsers.dispatcher import ParserDispatcher

        dispatcher = ParserDispatcher()

        # 1. Idempotency
        if self.repo.payment_exists(payload.message_id, payload.chat_username, merchant_id):
            return {"status": "DUPLICATE", "message": "Already processed"}

        # 2. Parse
        parsed_data = dispatcher.dispatch(payload.chat_username, payload.raw_text)

        if not parsed_data:
            self.repo.save_unparsed_message(
                merchant_id=merchant_id,
                message_id=payload.message_id,
                chat_username=payload.chat_username,
                raw_text=payload.raw_text,
                error_reason="Regex matching failed",
            )
            return {"status": "ERROR", "message": "Parse failed. Saved to DLQ."}

        # 3. Save payment (amounts already in tiyins from parser)
        amount_tiyins = parsed_data["amount_tiyins"]
        db_payment_data = {
            "merchant_id": merchant_id,
            "message_id": payload.message_id,
            "chat_username": payload.chat_username,
            "card_type": parsed_data.get("card_type", "UNKNOWN"),
            "amount_tiyins": amount_tiyins,
            "currency": parsed_data["currency"],
            "receiver_card_info": parsed_data.get("receiver_card_info"),
            "source": parsed_data.get("source"),
            "transaction_date": payload.date_received,
            "status": "UNMATCHED",
        }

        # 4. Enforce receiving card mask if configured by merchant
        merchant = self.repo.get_merchant_by_id(merchant_id)
        if merchant and merchant.receiving_card_mask:
            receiver_card = parsed_data.get("receiver_card_info")
            # Compare the last 4 digits (ignoring asterisks)
            mask_digits = merchant.receiving_card_mask.replace("*", "").strip()
            if not receiver_card or not receiver_card.endswith(mask_digits):
                self.repo.save_unparsed_message(
                    merchant_id=merchant_id,
                    message_id=payload.message_id,
                    chat_username=payload.chat_username,
                    raw_text=payload.raw_text,
                    error_reason=f"Card mismatch: Expected {merchant.receiving_card_mask}, got {receiver_card}",
                )
                return {
                    "status": "ERROR",
                    "message": f"Card mismatch: Expected {merchant.receiving_card_mask}",
                }

        # 5. Match to a pending intent — Fix #1: integer comparison, no float bugs
        active_intent = self.repo.get_active_intent_by_amount(merchant_id, amount_tiyins)

        if active_intent:
            db_payment_data["status"] = "MATCHED"
            saved_payment = self.repo.save_payment(db_payment_data)
            self.repo.mark_intent_paid(active_intent, saved_payment.id)

            merchant = self.repo.get_merchant_by_id(merchant_id)
            return {
                "status": "PROCESSED_AND_MATCHED",
                "payment": saved_payment,
                "intent_id": active_intent.id,
                "webhook_url": merchant.webhook_url if merchant else None,
                "webhook_secret": merchant.webhook_secret if merchant else None,
            }
        else:
            # We explicitly DO NOT save unmatched payments to avoid cluttering the database.
            return {"status": "PROCESSED_UNMATCHED", "payment": None, "amount": amount_tiyins}


    def get_stats(self) -> dict:
        total_intents = self.db.query(PaymentIntent).count()
        paid_intents = self.db.query(PaymentIntent).filter(PaymentIntent.status == "PAID").count()
        total_payments = self.db.query(ProcessedPayment).count()

        return {
            "total_intents": total_intents,
            "paid_intents": paid_intents,
            "total_payments": total_payments,
        }

    def get_revenue_tiyins(self) -> int:
        from sqlalchemy import func

        result = (
            self.db.query(func.sum(PaymentIntent.expected_amount_tiyins))
            .filter(PaymentIntent.status == "PAID")
            .scalar()
        )
        return int(result or 0)

    def get_recent_transactions(self, limit: int = 5) -> list[ProcessedPayment]:
        return list(
            self.db.query(ProcessedPayment)
            .order_by(ProcessedPayment.date_received.desc())
            .limit(limit)
            .all()
        )

    def get_recent_unparsed_errors(self, limit: int = 5):
        from autopay.models.payment import UnparsedMessage
        return self.db.query(UnparsedMessage).filter(
            UnparsedMessage.is_resolved == False
        ).order_by(UnparsedMessage.date_received.desc()).limit(limit).all()

    def get_payments_paginated(self, offset: int, limit: int):
        from autopay.models.payment import Merchant
        total_count = self.db.query(ProcessedPayment).count()
        payments = (
            self.db.query(ProcessedPayment, Merchant)
            .join(Merchant, ProcessedPayment.merchant_id == Merchant.id)
            .order_by(ProcessedPayment.date_received.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return payments, total_count


async def fire_webhook_with_retry(
    webhook_url: str,
    processed_payment_id: str,
    intent_id: str,
    amount_tiyins: int,
    secret: Optional[str] = None,
):
    """
    Fix #2: Properly async webhook firing.
    Fix #10: Retries 3 times with exponential backoff (1s, 2s, 4s).
    Security: Signs the payload using HMAC-SHA256 if a secret is provided.
    """
    is_valid, reason = validate_webhook_url(webhook_url)
    if not is_valid:
        logger.warning(f"Blocked webhook delivery to invalid URL {webhook_url}: {reason}")
        return

    payload = {
        "event": "payment.success",
        "data": {
            "intent_id": intent_id,
            "payment_id": processed_payment_id,
            "amount": amount_tiyins / 100.0,
            "status": "PAID",
        },
    }

    payload_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        signature = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
        headers["X-Webhook-Signature"] = signature

    async with httpx.AsyncClient(follow_redirects=False) as client:
        for attempt in range(3):
            try:
                resp = await client.post(
                    webhook_url, content=payload_bytes, headers=headers, timeout=5.0
                )
                resp.raise_for_status()
                logger.info(f"Webhook delivered to {webhook_url} (attempt {attempt + 1})")
                return
            except Exception as e:
                wait = 2**attempt  # 1s, 2s, 4s
                logger.warning(f"Webhook attempt {attempt + 1} failed: {e}. Retrying in {wait}s...")
                await asyncio.sleep(wait)

    logger.error(f"Webhook permanently failed after 3 attempts for intent {intent_id}")

