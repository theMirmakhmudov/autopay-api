from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from autopay.core.database import get_db
from autopay.core.rate_limit import limiter
from autopay.core.security import verify_internal_webhook_secret
from autopay.models.payment import Merchant
from autopay.schemas.base import BaseResponse, create_error_response, create_success_response
from autopay.schemas.payload import TelegramWebhookPayload
from autopay.services.payment_service import PaymentService, fire_webhook_with_retry

router = APIRouter()


@router.post(
    "/telegram",
    response_model=BaseResponse[dict],
    summary="Receive Telegram Userbot notification (internal)",
    description=(
        "Internal endpoint for external Telegram Userbot workers. Disabled by default "
        "unless INTERNAL_WEBHOOK_SECRET is configured and supplied via X-Internal-Secret."
    ),
)
@limiter.limit("20/second")
def receive_telegram_webhook(
    request: Request,
    payload: TelegramWebhookPayload,
    background_tasks: BackgroundTasks,
    merchant_id: str = Query(
        ..., description="The merchant's unique ID to route this notification correctly"
    ),
    db: Session = Depends(get_db),
    _: None = Depends(verify_internal_webhook_secret),
):
    merchant = db.query(Merchant).filter(Merchant.id == merchant_id).first()
    if not merchant:
        return create_error_response(
            message="Merchant not found", error_code="MERCHANT_NOT_FOUND"
        )
    if merchant.is_banned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Merchant account is banned"
        )

    service = PaymentService(db)
    result = service.process_telegram_webhook(payload, str(merchant.id))

    if result["status"] in ("PROCESSED_AND_MATCHED", "PROCESSED_UNMATCHED"):
        payment = result["payment"]
        matched = result["status"] == "PROCESSED_AND_MATCHED"
        if matched and payment and result.get("webhook_url"):
            background_tasks.add_task(
                fire_webhook_with_retry,
                result["webhook_url"],
                str(payment.id),
                str(result["intent_id"]),
                int(payment.amount_tiyins),
                result.get("webhook_secret"),
            )
        return create_success_response(
            data={
                "matched": matched,
                "payment_id": str(payment.id) if payment else None,
                "amount": payment.amount if payment else result.get("amount", 0) / 100,
                "source": payment.source if payment else "UNKNOWN",
            },
            message="Payment matched!"
            if matched
            else "Payment processed but not yet matched to any order",
        )
    elif result["status"] == "DUPLICATE":
        return create_success_response(
            data={"message_id": payload.message_id}, message="Duplicate — already processed"
        )
    else:
        return create_error_response(message=result["message"], error_code="PARSE_ERROR")
