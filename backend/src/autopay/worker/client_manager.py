import asyncio
import logging
from typing import Dict

from telethon import TelegramClient, errors, events
from telethon.sessions import StringSession

from autopay.core.config import settings
from autopay.core.database import SessionLocal
from autopay.core.encryption import decrypt_session
from autopay.models.payment import Merchant
from autopay.schemas.payload import TelegramWebhookPayload
from autopay.services.parsers.dispatcher import KNOWN_BOT_USERNAMES
from autopay.services.payment_service import PaymentService, fire_webhook_with_retry

logger = logging.getLogger(__name__)


class ClientManager:
    def __init__(self, api_id: int, api_hash: str):
        self.api_id = api_id
        self.api_hash = api_hash
        self.clients: Dict[str, TelegramClient] = {}
        self._webhook_tasks: set[asyncio.Task] = set()

    async def start_all_clients(self):
        db = SessionLocal()
        try:
            merchants = (
                db.query(Merchant)
                .filter(
                    Merchant.is_connected == True,
                    Merchant.is_banned == False,
                    Merchant.encrypted_session != None,
                )
                .all()
            )
            for merchant in merchants:
                await self.start_client(merchant)
        finally:
            db.close()

    async def start_client(self, merchant: Merchant):
        if merchant.id in self.clients:
            return
        if merchant.is_banned or not merchant.encrypted_session:
            return

        merchant_id = str(merchant.id)

        try:
            plain_session = decrypt_session(merchant.encrypted_session)
            client = TelegramClient(StringSession(plain_session), self.api_id, self.api_hash)

            @client.on(events.NewMessage(incoming=True))
            async def handler(event):
                sender = await event.get_sender()
                sender_username = (getattr(sender, "username", None) or "").lower()

                if sender_username not in KNOWN_BOT_USERNAMES:
                    return

                logger.info(f"[{merchant_id}] Notification from @{sender_username}")
                await self._handle_message(event, merchant_id, sender_username)

            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(f"Session unauthorized/revoked for merchant {merchant_id}")
                await client.disconnect()
                return

            self.clients[merchant_id] = client
            logger.info(f"Userbot started for merchant {merchant_id}")
        except Exception as e:
            logger.error(f"Failed to start userbot for {merchant_id}: {e}")

    async def stop_client(self, merchant_id: str):
        client = self.clients.pop(merchant_id, None)
        if client:
            await client.disconnect()
            logger.info(f"Userbot stopped for merchant {merchant_id}")

    async def _handle_message(self, event, merchant_id: str, sender_username: str):
        db = SessionLocal()
        try:
            payload = TelegramWebhookPayload(
                message_id=event.id,
                chat_username=sender_username,
                raw_text=(event.raw_text or "")[:4096],
                date_received=event.date,
            )

            service = PaymentService(db)
            result = service.process_telegram_webhook(payload, merchant_id)

            if result["status"] == "PROCESSED_AND_MATCHED":
                payment = result["payment"]
                intent_id = result["intent_id"]
                webhook_url = result.get("webhook_url")
                webhook_secret = result.get("webhook_secret")

                logger.info(
                    f"[{merchant_id}] MATCHED intent={intent_id} amount={payment.amount} UZS"
                )

                if webhook_url:
                    task = asyncio.create_task(
                        fire_webhook_with_retry(
                            webhook_url,
                            str(payment.id),
                            str(intent_id),
                            int(payment.amount_tiyins),
                            webhook_secret,
                        )
                    )
                    self._webhook_tasks.add(task)
                    task.add_done_callback(self._webhook_tasks.discard)

            elif result["status"] == "PROCESSED_UNMATCHED":
                logger.warning(
                    f"[{merchant_id}] Unmatched payment — no open intent for this amount"
                )

        except Exception as e:
            logger.error(f"Error handling message for {merchant_id}: {e}", exc_info=True)
        finally:
            db.close()

    async def health_check_clients(self):
        db = SessionLocal()
        from autopay.worker.aiogram_bot import bot

        admin_ids = [
            int(x.strip()) for x in settings.ADMIN_TELEGRAM_IDS.split(",") if x.strip().isdigit()
        ]

        try:
            for merchant_id, client in list(self.clients.items()):
                try:
                    if not client.is_connected():
                        await client.connect()
                    await client.get_me()
                except errors.UnauthorizedError:
                    logger.warning(f"Session revoked or unauthorized for merchant {merchant_id}")

                    merchant = db.query(Merchant).filter(Merchant.id == merchant_id).first()
                    if merchant:
                        merchant.is_connected = False
                        db.commit()

                        raw_tg_id = merchant.telegram_id
                        if not raw_tg_id and merchant.name.startswith("Merchant_"):
                            raw_tg_id = merchant.name.split("_", 1)[1]
                        if bot is not None and raw_tg_id and raw_tg_id.isdigit():
                            telegram_user_id = int(raw_tg_id)
                            alert_msg = "⚠️ <b>CRITICAL ALERT</b> ⚠️\n\nYour Telegram session was disconnected or revoked! The bot can no longer read incoming payments.\n\nPlease use /start to reconnect your account immediately."
                            try:
                                await bot.send_message(
                                    chat_id=telegram_user_id, text=alert_msg, parse_mode="HTML"
                                )
                            except Exception as e:
                                logger.error(
                                    f"Failed to notify merchant {merchant_id} of disconnect: {e}"
                                )

                        if bot is not None:
                            admin_msg = f"🚨 <b>Merchant Disconnected</b>\n\nMerchant ID: <code>{merchant.id}</code>\nPhone: <code>{merchant.phone_number}</code>\n\nThe userbot session was terminated. They have been automatically marked as disconnected."
                            for admin_id in admin_ids:
                                try:
                                    await bot.send_message(
                                        chat_id=admin_id, text=admin_msg, parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logger.warning(
                                        f"Failed to notify admin {admin_id} of disconnect: {e}"
                                    )

                    await self.stop_client(merchant_id)
                except Exception as e:
                    logger.error(f"Error during health check for {merchant_id}: {e}")
        finally:
            db.close()
