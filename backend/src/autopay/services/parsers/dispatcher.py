from typing import Any, Dict, Optional

from .humo_parser import HumoParser

_humo_parser = HumoParser()

# Maps known Telegram bot usernames to their dedicated parser
BOT_PARSER_MAP = {
    "humocardbot": _humo_parser,
}

# The known bot usernames we should listen to in the userbot client
KNOWN_BOT_USERNAMES = list(BOT_PARSER_MAP.keys())

# Fallback parser tries all strategies on unknown senders
_generic_parsers = [_humo_parser]


class ParserDispatcher:
    """
    Routes incoming messages to the correct parser based on who sent them.
    If the sender is unknown, it tries each parser in order (generic fallback),
    without running the same parser twice.
    """

    def dispatch(self, sender_username: str, raw_text: str) -> Optional[Dict[str, Any]]:
        username = (sender_username or "").lower()
        tried: set[type] = set()

        dedicated = BOT_PARSER_MAP.get(username)
        if dedicated is not None:
            tried.add(type(dedicated))
            result = dedicated.parse(raw_text)
            if result:
                return result

        for parser in _generic_parsers:
            if type(parser) in tried:
                continue
            tried.add(type(parser))
            result = parser.parse(raw_text)
            if result:
                return result

        return None
