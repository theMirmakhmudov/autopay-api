from datetime import datetime

from pydantic import BaseModel, ConfigDict


class MerchantView(BaseModel):
    id: str
    name: str
    phone_number: str | None
    is_connected: bool
    webhook_url: str | None
    receiving_card_mask: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
