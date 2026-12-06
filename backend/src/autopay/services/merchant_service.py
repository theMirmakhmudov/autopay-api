from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from autopay.core.encryption import generate_api_key, generate_webhook_secret
from autopay.models.payment import AllowedMerchant, Merchant


class MerchantService:
    def __init__(self, db: Session):
        self.db = db

    def get_all_merchants(self) -> List[Merchant]:
        return list(self.db.query(Merchant).all())

    def get_connected_merchants_count(self) -> int:
        return int(self.db.query(Merchant).filter(Merchant.is_connected == True).count())

    def get_total_merchants_count(self) -> int:
        return int(self.db.query(Merchant).count())

    def get_merchant_by_id(self, merchant_id: str) -> Optional[Merchant]:
        return self.db.query(Merchant).filter(Merchant.id == merchant_id).first()

    def get_merchant_by_telegram_id(self, telegram_id: int) -> Optional[Merchant]:
        merchant = (
            self.db.query(Merchant).filter(Merchant.telegram_id == str(telegram_id)).first()
        )
        if merchant:
            return merchant
        merchant_name = f"Merchant_{telegram_id}"
        return self.db.query(Merchant).filter(Merchant.name == merchant_name).first()

    def is_allowed_merchant(self, telegram_id: int) -> bool:
        allowed = self.db.query(AllowedMerchant).filter(AllowedMerchant.telegram_id == str(telegram_id)).first()
        return allowed is not None

    def add_allowed_merchant(self, telegram_id: str) -> bool:
        existing = self.db.query(AllowedMerchant).filter(AllowedMerchant.telegram_id == telegram_id).first()
        if existing:
            return False
        self.db.add(AllowedMerchant(telegram_id=telegram_id))
        self.db.commit()
        return True

    def ban_merchant(self, merchant_id: str) -> bool:
        merchant = self.get_merchant_by_id(merchant_id)
        if not merchant:
            return False
        merchant.is_connected = False
        merchant.encrypted_session = None
        self.db.commit()
        return True

    def disconnect_merchant(self, telegram_id: int) -> Optional[str]:
        merchant = self.get_merchant_by_telegram_id(telegram_id)
        if merchant:
            merchant.is_connected = False
            merchant.encrypted_session = None
            self.db.commit()
            return str(merchant.id)
        return None

    def set_receiving_card_mask(self, telegram_id: int, mask: str) -> bool:
        merchant = self.get_merchant_by_telegram_id(telegram_id)
        if merchant:
            merchant.receiving_card_mask = mask
            self.db.commit()
            return True
        return False

    def unset_receiving_card_mask(self, telegram_id: int) -> bool:
        merchant = self.get_merchant_by_telegram_id(telegram_id)
        if merchant:
            merchant.receiving_card_mask = None
            self.db.commit()
            return True
        return False

    def set_webhook_url(self, telegram_id: int, url: str) -> bool:
        merchant = self.get_merchant_by_telegram_id(telegram_id)
        if merchant:
            merchant.webhook_url = url
            self.db.commit()
            return True
        return False

    def update_merchant_session(self, telegram_id: int, phone: str, encrypted_session: str) -> Tuple[Merchant, bool, str]:
        """
        Updates an existing merchant or creates a new one with the given session.
        Returns (Merchant, is_new, raw_api_key)
        """
        merchant_name = f"Merchant_{telegram_id}"
        merchant = self.get_merchant_by_telegram_id(telegram_id)

        is_new = False
        raw_api_key = ""

        if not merchant:
            raw_api_key, hashed_key = generate_api_key()
            webhook_secret = generate_webhook_secret()
            merchant = Merchant(
                name=merchant_name,
                telegram_id=str(telegram_id),
                api_key_hash=hashed_key,
                webhook_secret=webhook_secret,
                webhook_url="",
            )
            self.db.add(merchant)
            is_new = True
        elif not merchant.telegram_id:
            merchant.telegram_id = str(telegram_id)

        merchant.encrypted_session = encrypted_session
        merchant.phone_number = phone
        merchant.is_connected = True
        self.db.commit()

        return merchant, is_new, raw_api_key
