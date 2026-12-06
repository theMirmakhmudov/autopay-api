import asyncio
import logging
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy.orm import Session

from autopay.core.database import get_db
from autopay.core.rate_limit import limiter
from autopay.core.security import get_current_merchant, get_current_merchant_ws
from autopay.core.ws_hub import payment_ws_hub
from autopay.models.payment import Merchant
from autopay.repositories.payment_repo import PaymentRepository
from autopay.schemas.base import BaseResponse, create_error_response, create_success_response
from autopay.schemas.payload import (
    CreatePaymentRequest,
    CreatePaymentResponse,
    PaymentStatusResponse,
)
from autopay.services.payment_service import (
    CollisionCapExceededError,
    PaymentNotFoundError,
    PaymentNotPendingError,
    PaymentService,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post(
    "/",
    response_model=BaseResponse[CreatePaymentResponse],
    summary="Create a new payment",
    description="Creates a new payment intent. Returns the exact amount the user must transfer and the payment_id to poll for status.",
)
@limiter.limit("5/second")
def create_payment(
    request: Request,
    payload: CreatePaymentRequest,
    db: Session = Depends(get_db),
    merchant: Merchant = Depends(get_current_merchant),
):
    service = PaymentService(db)
    try:
        response = service.create_payment_intent(merchant.id, payload)
    except CollisionCapExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    return create_success_response(data=response, message="Payment created")


@router.get(
    "/status",
    response_model=BaseResponse[PaymentStatusResponse],
    summary="Check payment status",
    description="Poll this endpoint to check if the payment has been received. Status: PENDING | PAID | EXPIRED | CANCELLED",
)
@limiter.limit("5/second")
def check_status(
    request: Request,
    payment_id: str = Query(..., description="The payment_id returned from POST /payments"),
    db: Session = Depends(get_db),
    merchant: Merchant = Depends(get_current_merchant),
):
    service = PaymentService(db)
    try:
        status_resp = service.get_payment_status(merchant.id, payment_id)
    except PaymentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return create_success_response(data=status_resp, message="Status fetched")


@router.post(
    "/cancel",
    response_model=BaseResponse[dict],
    summary="Cancel a payment",
    description="Cancels a PENDING payment and frees up the locked amount.",
)
@limiter.limit("5/second")
def cancel_payment(
    request: Request,
    payment_id: str = Query(..., description="The payment_id to cancel"),
    db: Session = Depends(get_db),
    merchant: Merchant = Depends(get_current_merchant),
):
    service = PaymentService(db)
    try:
        payment = service.cancel_payment_intent(merchant.id, payment_id)
    except PaymentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PaymentNotPendingError as exc:
        return create_error_response(message=str(exc))

    payment_ws_hub.publish(str(payment.id), "CANCELLED")
    return create_success_response(
        data={"payment_id": payment_id, "status": "CANCELLED"}, message="Payment cancelled"
    )


@router.websocket("/ws/{payment_id}")
async def websocket_payment_status(
    websocket: WebSocket,
    payment_id: str,
    db: Session = Depends(get_db),
    merchant: Optional[Merchant] = Depends(get_current_merchant_ws),
):
    """
    Real-time WebSocket endpoint that checks initial status and subscribes to
    payment status updates over a shared PostgreSQL LISTEN/NOTIFY hub.
    """
    if merchant is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    intent = PaymentRepository(db).get_intent(payment_id, merchant.id)
    if not intent:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()

    if intent.status != "PENDING":
        await websocket.send_json({"payment_id": payment_id, "status": intent.status})
        await websocket.close()
        return

    queue = await payment_ws_hub.subscribe(payment_id)
    try:
        while True:
            ws_task = asyncio.create_task(websocket.receive_text())
            q_task = asyncio.create_task(queue.get())

            done, pending = await asyncio.wait(
                [ws_task, q_task], return_when=asyncio.FIRST_COMPLETED
            )

            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass

            if q_task in done:
                new_status = q_task.result()
                await websocket.send_json({"payment_id": payment_id, "status": new_status})
                await websocket.close()
                break

            if ws_task in done:
                ws_task.result()

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.error(f"WebSocket error for payment {payment_id}: {e}")
    finally:
        payment_ws_hub.unsubscribe(payment_id, queue)
