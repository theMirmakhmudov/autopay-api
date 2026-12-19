import re
from typing import Any, Dict, Optional

from .base_parser import AMOUNT_NUMBER_GROUP, BaseParser


class HumoParser(BaseParser):
    """
    Parser for @humocardbot messages.
    """

    _ACTION_PATTERN = re.compile(r"to['’‘`]ldirish|пополнение", re.IGNORECASE)
    _AMOUNT_PATTERN = re.compile(rf"➕[ \t]*{AMOUNT_NUMBER_GROUP}[ \t]*UZS", re.IGNORECASE)
    _CARD_PATTERN = re.compile(r"💳[ \t]*([A-Za-z]+)?[ \t]*\*(\d{4})", re.IGNORECASE)

    def parse(self, text: str) -> Optional[Dict[str, Any]]:
        if not self._ACTION_PATTERN.search(text):
            return None

        amount_match = self._AMOUNT_PATTERN.search(text)
        if not amount_match:
            return None

        amount_tiyins = self.extract_amount(amount_match.group(1))
        if amount_tiyins <= 0:
            return None

        card_match = self._CARD_PATTERN.search(text)
        card_type = "HUMO"
        receiver_card_info = None

        if card_match:
            extracted_type = card_match.group(1)
            card_type = extracted_type.upper() if extracted_type else "HUMO"
            receiver_card_info = f"*{card_match.group(2)}"

        return {
            "amount_tiyins": amount_tiyins,
            "currency": "UZS",
            "card_type": card_type,
            "receiver_card_info": receiver_card_info,
            "source": "HUMO_BOT",
        }
