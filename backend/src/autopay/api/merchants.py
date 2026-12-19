import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from autopay.core.encryption import decrypt_webhook_secret
from autopay.core.rate_limit import limiter
from autopay.core.security import get_current_merchant
from autopay.models.payment import Merchant
from autopay.schemas.base import BaseResponse, create_success_response
from autopay.schemas.merchant import MerchantView
from autopay.services.payment_service import fire_webhook_with_retry

router = APIRouter()


@router.get(
    "/me",
    response_model=BaseResponse[MerchantView],
    summary="View my profile",
    description="Returns your Merchant ID, Telegram connection status, card filter, and configured webhook URL.",
)
@limiter.limit("10/second")
def get_my_credentials(
    request: Request,
    merchant: Merchant = Depends(get_current_merchant),
):
    return create_success_response(
        data=MerchantView.model_validate(merchant), message="Credentials fetched"
    )


@router.post(
    "/test-webhook",
    response_model=BaseResponse[dict],
    summary="Test Webhook Delivery",
    description="Fires a dummy webhook event to your configured webhook URL so you can test your integration in Postman.",
)
@limiter.limit("5/minute")
def test_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    merchant: Merchant = Depends(get_current_merchant),
):
    if not merchant.webhook_url:
        raise HTTPException(status_code=400, detail="No webhook URL configured.")

    dummy_payment_id = f"test_pay_{uuid.uuid4().hex[:8]}"
    dummy_intent_id = f"test_intent_{uuid.uuid4().hex[:8]}"
    plain_secret = decrypt_webhook_secret(merchant.webhook_secret)

    background_tasks.add_task(
        fire_webhook_with_retry,
        merchant.webhook_url,
        dummy_payment_id,
        dummy_intent_id,
        5000000,  # 50,000 UZS
        plain_secret,
    )

    return create_success_response(
        data={
            "webhook_url": merchant.webhook_url,
            "dummy_payment_id": dummy_payment_id,
            "dummy_intent_id": dummy_intent_id,
            "amount": 50000.0,
        },
        message="Test webhook fired successfully in the background.",
    )
