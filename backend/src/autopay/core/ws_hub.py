import asyncio
import logging
from typing import Any, Optional

import asyncpg

from autopay.core.config import settings

logger = logging.getLogger(__name__)


def _asyncpg_dsn(url: str) -> Optional[str]:
    """Convert SQLAlchemy DB URL to an asyncpg DSN, or None if not PostgreSQL."""
    if not url:
        return None
    if url.startswith("postgresql+"):
        return "postgresql://" + url.split("://", 1)[1]
    if url.startswith("postgres://"):
        return "postgresql://" + url.split("://", 1)[1]
    if url.startswith("postgresql://"):
        return url
    return None


class PaymentNotificationHub:
    """
    Multiplexes PostgreSQL LISTEN/NOTIFY updates over a single shared asyncpg
    connection to all connected WebSocket clients.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = {}
        self._conn: Optional[asyncpg.Connection] = None
        self._lock = asyncio.Lock()

    def publish(self, payment_id: str, status: str) -> None:
        """Push a status update to all local subscribers for payment_id."""
        for queue in list(self._subscribers.get(payment_id, ())):
            queue.put_nowait(status)

    def _on_notify(
        self, connection: Any, pid: int, channel: str, payload: str
    ) -> None:
        if ":" in payload:
            payment_id, status = payload.split(":", 1)
        else:
            payment_id, status = payload, "PAID"
        self.publish(payment_id, status)

    async def _ensure_listener(self) -> None:
        dsn = _asyncpg_dsn(settings.DATABASE_URL)
        if not dsn:
            return

        async with self._lock:
            if self._conn is not None and not self._conn.is_closed():
                return
            try:
                self._conn = await asyncpg.connect(dsn)
                await self._conn.add_listener("payment_updates", self._on_notify)
            except Exception as ex:
                logger.warning(f"Could not attach PostgreSQL WebSocket listener: {ex}")
                self._conn = None

    async def subscribe(self, payment_id: str) -> asyncio.Queue[str]:
        await self._ensure_listener()
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._subscribers.setdefault(payment_id, set()).add(queue)
        return queue

    def unsubscribe(self, payment_id: str, queue: asyncio.Queue[str]) -> None:
        queues = self._subscribers.get(payment_id)
        if not queues:
            return
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(payment_id, None)

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                try:
                    await self._conn.remove_listener("payment_updates", self._on_notify)
                    await self._conn.close()
                except Exception as ex:
                    logger.debug(f"Error closing PostgreSQL WebSocket listener: {ex}")
                finally:
                    self._conn = None


payment_ws_hub = PaymentNotificationHub()
