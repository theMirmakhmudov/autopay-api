import re
from typing import Any, Dict, Optional

# Pre-compile regex patterns for amount formatting to improve performance
_WHITESPACE_PATTERN = re.compile(r"\s+")
_NON_DIGIT_PATTERN = re.compile(r"[^\d.]")

# Linear-time (ReDoS-safe) amount token: starts with a digit, optional separators,
# optional space-grouped digit chunks. Disjoint quantifiers prevent backtracking.
AMOUNT_NUMBER_GROUP = r"(\d[\d.,]{0,20}(?:[ \t]+\d[\d.,]{0,6}){0,5})"


class BaseParser:
    """
    Abstract base class for all bot parsers.
    """

    def parse(self, text: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError()

    @staticmethod
    def extract_amount(amount_str: str) -> int:
        """
        Converts Uzbek/European/US amount strings to integer TIYINS.
        This avoids all float precision issues for money comparison.

        Examples:
          "35.000,00" -> 3500000   (35000 UZS in tiyins)
          "35 000,00" -> 3500000
          "1,234.56"  -> 123456
          "500,000"   -> 50000000  (500000 UZS in tiyins, assuming English comma if no dot)
          "35000"     -> 3500000
        """
        amount_str = _WHITESPACE_PATTERN.sub("", amount_str)

        # If it has both dot and comma, treat the rightmost one as the decimal separator
        if "." in amount_str and "," in amount_str:
            if amount_str.rfind(",") > amount_str.rfind("."):
                amount_str = amount_str.replace(".", "").replace(",", ".")
            else:
                amount_str = amount_str.replace(",", "")
        elif "," in amount_str:
            if len(amount_str) >= 3 and amount_str[-3] == ",":
                amount_str = amount_str.replace(",", ".")
            else:
                amount_str = amount_str.replace(",", "")
        elif "." in amount_str:
            if amount_str.count(".") > 1 or len(amount_str.rsplit(".", 1)[1]) == 3:
                amount_str = amount_str.replace(".", "")

        clean_str = _NON_DIGIT_PATTERN.sub("", amount_str)
        try:
            tiyins = round(float(clean_str) * 100)
        except (ValueError, OverflowError):
            return 0
        return tiyins if tiyins > 0 else 0
