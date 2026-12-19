import re
from typing import Any, Dict, Optional

from .base_parser import AMOUNT_NUMBER_GROUP, BaseParser


class GenericParser(BaseParser):
    """
    A generic parser that tries to extract amount and card info using common patterns.
    """

    _AMOUNT_PATTERN = re.compile(rf"➕[ \t]*{AMOUNT_NUMBER_GROUP}(?:[ \t]*UZS)?", re.IGNORECASE)
    _CARD_PATTERN = re.compile(r"💳[ \t]*([A-Za-z]+)[ \t]*\*(\d{4})", re.IGNORECASE)

    def parse(self, text: str) -> Optional[Dict[str, Any]]:
        amount_match = self._AMOUNT_PATTERN.search(text)
        if not amount_match:
            return None

        amount = self.extract_amount(amount_match.group(1))
        if amount <= 0:
            return None

        card_match = self._CARD_PATTERN.search(text)
        card_type = "UNKNOWN"
        receiver_card = None
        if card_match:
            card_type = card_match.group(1).upper()
            receiver_card = f"*{card_match.group(2)}"

        return {
            "amount_tiyins": amount,
            "currency": "UZS",
            "card_type": card_type,
            "receiver_card_info": receiver_card,
        }
