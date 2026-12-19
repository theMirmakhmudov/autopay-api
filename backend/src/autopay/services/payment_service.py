import asyncio
import hashlib
import hmac
import json
import logging
from datetime import timedelta
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from autopay.core.encryption import create_ws_token, decrypt_webhook_secret
from autopay.core.security import create_ssrf_safe_transport, validate_webhook_url_async
from autopay.core.ws_hub import payment_ws_hub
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
        if base_tiyins <= 0:
            raise ValueError("Payment amount must be greater than 0")

        self.repo.lock_merchant(merchant_id)
        expired_ids = self.repo.expire_merchant_stale_intents(merchant_id)
        used_amounts = self.repo.get_active_expected_amounts_in_range(
            merchant_id, base_tiyins, base_tiyins + MAX_COLLISION_OFFSET_TIYINS
        )

        expected_tiyins: Optional[int] = None
        for candidate in range(base_tiyins, base_tiyins + MAX_COLLISION_OFFSET_TIYINS + 1, 100):
            if candidate not in used_amounts:
                expected_tiyins = candidate
                break

        if expected_tiyins is None:
            if expired_ids:
                self.db.commit()
                self.repo.notify_expired_intents(expired_ids)
                for expired_id in expired_ids:
                    payment_ws_hub.publish(expired_id, "EXPIRED")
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

        if expired_ids:
            self.repo.notify_expired_intents(expired_ids)
            for expired_id in expired_ids:
                payment_ws_hub.publish(expired_id, "EXPIRED")

        intent_id = str(intent.id)
        return CreatePaymentResponse(
            payment_id=intent_id,
            status=str(intent.status),
            base_amount=float(intent.base_amount_tiyins) / 100.0,
            has_collision=has_collision,
            force_wait=force_wait,
            expected_amount=float(intent.expected_amount_tiyins) / 100.0,
            expires_at=intent.expires_at,  # type: ignore
            ws_token=create_ws_token(merchant_id, intent_id),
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
        """Atomically cancel a PENDING payment intent for the merchant."""
        intent = self.repo.get_intent(payment_id, merchant_id)
        if not intent:
            raise PaymentNotFoundError("Payment not found")
        if intent.status != "PENDING":
            raise PaymentNotPendingError(
                f"Cannot cancel a payment with status '{intent.status}'"
            )
        cancelled = self.repo.cancel_intent(intent)
        if cancelled is None:
            refreshed = self.repo.get_intent(payment_id, merchant_id)
            current_status = refreshed.status if refreshed else "UNKNOWN"
            raise PaymentNotPendingError(
                f"Cannot cancel a payment with status '{current_status}'"
            )
        return cancelled

    def process_telegram_webhook(self, payload: TelegramWebhookPayload, merchant_id: str) -> dict:
        """
        Parses and atomically matches an incoming Telegram message to a pending PaymentIntent.
        """
        from autopay.services.parsers.dispatcher import ParserDispatcher

        merchant = self.repo.get_merchant_by_id(merchant_id)
        if not merchant or merchant.is_banned:
            return {"status": "ERROR", "message": "Merchant account is unavailable"}

        dispatcher = ParserDispatcher()

        # 1. Fast-path idempotency check (DB unique constraint enforces under concurrency)
        if self.repo.payment_exists(payload.message_id, payload.chat_username, merchant_id):
            return {"status": "DUPLICATE", "message": "Already processed"}

        # 2. Parse
        parsed_data = dispatcher.dispatch(payload.chat_username, payload.raw_text)

        if not parsed_data or int(parsed_data.get("amount_tiyins", 0)) <= 0:
            self.repo.save_unparsed_message(
                merchant_id=merchant_id,
                message_id=payload.message_id,
                chat_username=payload.chat_username,
                raw_text=payload.raw_text,
                error_reason="Regex matching failed",
            )
            return {"status": "ERROR", "message": "Parse failed. Saved to DLQ."}

        # 3. Prepare payment data (amounts already in positive integer tiyins)
        amount_tiyins = int(parsed_data["amount_tiyins"])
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
        if merchant.receiving_card_mask:
            receiver_card = parsed_data.get("receiver_card_info")
            mask_digits = merchant.receiving_card_mask.replace("*", "").strip()
            if not receiver_card or not receiver_card.endswith(mask_digits):
                self.repo.save_unparsed_message(
                    merchant_id=merchant_id,
                    message_id=payload.message_id,
                    chat_username=payload.chat_username,
                    raw_text=payload.raw_text,
                    error_reason=(
                        f"Card mismatch: Expected {merchant.receiving_card_mask}, "
                        f"got {receiver_card}"
                    ),
                )
                return {
                    "status": "ERROR",
                    "message": f"Card mismatch: Expected {merchant.receiving_card_mask}",
                }

        # 5. Atomically persist payment and transition matching PENDING intent to PAID
        outcome, saved_payment, active_intent = self.repo.match_and_save_payment(
            db_payment_data, merchant_id, amount_tiyins
        )

        if outcome == "DUPLICATE":
            return {"status": "DUPLICATE", "message": "Already processed"}

        if outcome == "MATCHED" and saved_payment and active_intent:
            payment_ws_hub.publish(str(active_intent.id), "PAID")
            fresh_merchant = self.repo.get_merchant_by_id(merchant_id)
            webhook_url = fresh_merchant.webhook_url if fresh_merchant else None
            webhook_secret = (
                decrypt_webhook_secret(fresh_merchant.webhook_secret) if fresh_merchant else None
            )
            return {
                "status": "PROCESSED_AND_MATCHED",
                "payment": saved_payment,
                "intent_id": active_intent.id,
                "webhook_url": webhook_url,
                "webhook_secret": webhook_secret,
            }

        # Explicitly do not store unmatched transfers to avoid cluttering the database.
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

        return (
            self.db.query(UnparsedMessage)
            .filter(UnparsedMessage.is_resolved == False)
            .order_by(UnparsedMessage.date_received.desc())
            .limit(limit)
            .all()
        )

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
    Async webhook delivery with 3-attempt exponential backoff (1s, 2s, 4s),
    HMAC-SHA256 signing, off-loop URL validation, and DNS-pinned SSRF protection.
    """
    is_valid, reason = await validate_webhook_url_async(webhook_url)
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
    plain_secret = decrypt_webhook_secret(secret) if secret else None
    if plain_secret:
        signature = hmac.new(
            plain_secret.encode("utf-8"), payload_bytes, hashlib.sha256
        ).hexdigest()
        headers["X-Webhook-Signature"] = signature

    transport = create_ssrf_safe_transport()
    async with httpx.AsyncClient(
        transport=transport, follow_redirects=False, trust_env=False
    ) as client:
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
