import re
from typing import Any, Dict, Optional

from .base_parser import AMOUNT_NUMBER_GROUP, BaseParser


class ClickParser(BaseParser):
    """
    Parses P2P transfer messages from @clickuz bot.
    """

    _AMOUNT_PATTERN = re.compile(rf"➕[ \t]*{AMOUNT_NUMBER_GROUP}[ \t]*UZS")
    _CARD_PATTERN = re.compile(r"💳[ \t]*([A-Za-z]+)[ \t]*\*(\d{4})")

    def parse(self, text: str) -> Optional[Dict[str, Any]]:
        if "To'ldirish" not in text and "Пополнение" not in text:
            return None

        amount_match = self._AMOUNT_PATTERN.search(text)
        if not amount_match:
            return None

        amount_tiyins = self.extract_amount(amount_match.group(1))
        if amount_tiyins <= 0:
            return None

        card_match = self._CARD_PATTERN.search(text)

        return {
            "amount_tiyins": amount_tiyins,
            "currency": "UZS",
            "card_type": card_match.group(1).upper() if card_match else "UNKNOWN",
            "receiver_card_info": f"*{card_match.group(2)}" if card_match else None,
            "source": "CLICK",
        }
