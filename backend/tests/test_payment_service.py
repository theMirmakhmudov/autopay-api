import hashlib
import hmac

import pytest

from autopay.models.payment import PaymentIntent, ProcessedPayment, utcnow
from autopay.schemas.payload import CreatePaymentRequest
from autopay.services.payment_service import CollisionCapExceededError, PaymentService


def test_create_payment_no_collision(db_session, test_merchant):
    service = PaymentService(db_session)
    request = CreatePaymentRequest(base_amount=35000.0)

    response = service.create_payment_intent(test_merchant.id, request)

    assert response.has_collision is False
    assert response.force_wait is False
    assert response.base_amount == 35000.0
    assert response.expected_amount == 35000.0


def test_create_payment_with_collision(db_session, test_merchant):
    service = PaymentService(db_session)
    request = CreatePaymentRequest(base_amount=35000.0)

    # First intent
    r1 = service.create_payment_intent(test_merchant.id, request)
    assert r1.expected_amount == 35000.0

    # Second intent concurrently
    r2 = service.create_payment_intent(test_merchant.id, request)
    assert r2.has_collision is True
    assert r2.force_wait is False
    assert r2.expected_amount == 35001.0  # + 100 tiyins (+ 1.00 UZS)


def test_create_payment_collision_cap(db_session, test_merchant):
    service = PaymentService(db_session)
    request = CreatePaymentRequest(base_amount=35000.0)

    # Create 51 intents (0 to +50 UZS) - all should succeed with force_wait=False
    for i in range(51):
        resp = service.create_payment_intent(test_merchant.id, request)
        assert resp.force_wait is False
        assert resp.expected_amount == 35000.0 + (i * 1.0)

    # 52nd intent should raise CollisionCapExceededError and NOT create a ghost row
    with pytest.raises(CollisionCapExceededError):
        service.create_payment_intent(test_merchant.id, request)

    assert db_session.query(PaymentIntent).count() == 51


def test_create_payment_reuses_lowest_free_slot(db_session, test_merchant):
    service = PaymentService(db_session)
    request = CreatePaymentRequest(base_amount=35000.0)

    r1 = service.create_payment_intent(test_merchant.id, request)
    r2 = service.create_payment_intent(test_merchant.id, request)
    r3 = service.create_payment_intent(test_merchant.id, request)
    assert [r1.expected_amount, r2.expected_amount, r3.expected_amount] == [
        35000.0,
        35001.0,
        35002.0,
    ]

    # Free up the first slot (35000.0)
    first_intent = db_session.query(PaymentIntent).filter(PaymentIntent.id == r1.payment_id).first()
    first_intent.status = "PAID"
    db_session.commit()

    # Next intent reuses 35000.0 instead of jumping to 35003.0
    r4 = service.create_payment_intent(test_merchant.id, request)
    assert r4.expected_amount == 35000.0
    assert r4.has_collision is False


def test_create_payment_prevents_cross_base_collision(db_session, test_merchant):
    service = PaymentService(db_session)

    r1 = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=35000.0))
    r2 = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=35000.0))
    assert r1.expected_amount == 35000.0
    assert r2.expected_amount == 35001.0

    # A separate request with base 35001.0 must skip the occupied 35001.0 slot
    r3 = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=35001.0))
    assert r3.expected_amount == 35002.0
    assert r3.has_collision is True


def test_payment_idempotency_different_base(db_session, test_merchant):
    service = PaymentService(db_session)

    r1 = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=35000.0))
    r2 = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=40000.0))

    assert r1.expected_amount == 35000.0
    assert r2.expected_amount == 40000.0
    assert r2.has_collision is False


from unittest.mock import AsyncMock, MagicMock, patch

from autopay.schemas.payload import TelegramWebhookPayload
from autopay.services.payment_service import fire_webhook_with_retry


@pytest.mark.asyncio
async def test_fire_webhook_signature(monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", True)
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response

        await fire_webhook_with_retry(
            webhook_url="http://test.com/hook",
            processed_payment_id="1",
            intent_id="intent_123",
            amount_tiyins=3500000,
            secret="mysecret",
        )

        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        headers = kwargs.get("headers")
        content = kwargs.get("content")

        assert "X-Webhook-Signature" in headers

        payload = b'{"event":"payment.success","data":{"intent_id":"intent_123","payment_id":"1","amount":35000.0,"status":"PAID"}}'
        assert content == payload
        expected_sig = hmac.new(b"mysecret", payload, hashlib.sha256).hexdigest()
        assert headers["X-Webhook-Signature"] == expected_sig


@pytest.mark.asyncio
async def test_fire_webhook_blocks_ssrf(monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", False)
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        await fire_webhook_with_retry(
            webhook_url="http://127.0.0.1:8000/hook",
            processed_payment_id="1",
            intent_id="intent_123",
            amount_tiyins=3500000,
            secret="mysecret",
        )
        mock_post.assert_not_called()


def test_admin_payment_queries(db_session, test_merchant):
    service = PaymentService(db_session)
    resp = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=15000.0))

    webhook_result = service.process_telegram_webhook(
        TelegramWebhookPayload(
            message_id=101,
            chat_username="humocardbot",
            raw_text="🎉 To'ldirish\n➕ 15.000,00 UZS\n💳 HUMO *1234",
            date_received=utcnow(),
        ),
        test_merchant.id,
    )
    assert webhook_result["status"] == "PROCESSED_AND_MATCHED"
    assert webhook_result["intent_id"] == resp.payment_id

    stats = service.get_stats()
    assert stats == {"total_intents": 1, "paid_intents": 1, "total_payments": 1}
    assert service.get_revenue_tiyins() == 1500000
    assert len(service.get_recent_transactions()) == 1
    payments, total = service.get_payments_paginated(offset=0, limit=5)
    assert total == 1
    assert isinstance(payments[0][0], ProcessedPayment)
    assert service.get_recent_unparsed_errors() == []


def test_card_mask_filtering(db_session, test_merchant):
    test_merchant.receiving_card_mask = "*4183"
    db_session.commit()

    service = PaymentService(db_session)
    service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=25000.0))

    mismatch = service.process_telegram_webhook(
        TelegramWebhookPayload(
            message_id=201,
            chat_username="humocardbot",
            raw_text="🎉 To'ldirish\n➕ 25.000,00 UZS\n💳 HUMO *9999",
            date_received=utcnow(),
        ),
        test_merchant.id,
    )
    assert mismatch["status"] == "ERROR"
    assert "Card mismatch" in mismatch["message"]
    assert len(service.get_recent_unparsed_errors()) == 1

    match = service.process_telegram_webhook(
        TelegramWebhookPayload(
            message_id=202,
            chat_username="humocardbot",
            raw_text="🎉 To'ldirish\n➕ 25.000,00 UZS\n💳 HUMO *4183",
            date_received=utcnow(),
        ),
        test_merchant.id,
    )
    assert match["status"] == "PROCESSED_AND_MATCHED"
