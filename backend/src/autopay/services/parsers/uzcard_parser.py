import re
from typing import Any, Dict, Optional

from .base_parser import AMOUNT_NUMBER_GROUP, BaseParser


class UzcardParser(BaseParser):
    _AMOUNT_PATTERN = re.compile(rf"➕[ \t]*{AMOUNT_NUMBER_GROUP}[ \t]*UZS")
    _CARD_PATTERN = re.compile(r"86\d{2}[ \t]*\*+[ \t]*\*+[ \t]*(\d{4})")

    def parse(self, text: str) -> Optional[Dict[str, Any]]:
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
            "card_type": "UZCARD",
            "receiver_card_info": f"*{card_match.group(1)}" if card_match else None,
            "source": "UZCARD",
        }
