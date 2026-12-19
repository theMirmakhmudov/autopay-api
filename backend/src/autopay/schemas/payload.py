from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

# --- Telegram Webhook Schemas ---


class TelegramWebhookPayload(BaseModel):
    message_id: int = Field(..., description="Unique message ID from Telegram")
    chat_username: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Username of the bank bot (e.g. 'humocardbot')",
    )
    raw_text: str = Field(
        ...,
        min_length=1,
        max_length=4096,
        description="Full raw text of the notification",
    )
    date_received: datetime = Field(..., description="When the message was received")


# --- Payment API Schemas ---


class CreatePaymentRequest(BaseModel):
    base_amount: float = Field(
        ...,
        ge=1,
        le=1_000_000_000,
        allow_inf_nan=False,
        description="Amount in UZS (between 1 and 1,000,000,000)",
        json_schema_extra={"example": 35000},
    )


class CreatePaymentResponse(BaseModel):
    payment_id: str = Field(..., description="Unique payment ID to poll for status")
    status: str
    base_amount: float
    has_collision: bool = Field(
        ..., description="True if someone else is paying the same amount right now"
    )
    force_wait: bool = Field(
        False, description="True if dynamic offset > 50 UZS — tell user to wait"
    )
    expected_amount: float = Field(..., description="The exact amount the user MUST transfer")
    expires_at: datetime
    ws_token: Optional[str] = Field(
        default=None,
        description="Short-lived, single-payment WebSocket token for browser/URL clients",
    )


class PaymentStatusResponse(BaseModel):
    payment_id: str
    status: str  # PENDING | PAID | EXPIRED | CANCELLED
    expected_amount: float
    expires_at: datetime
