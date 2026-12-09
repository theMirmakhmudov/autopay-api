import logging
from typing import Optional

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from autopay.core.config import settings
from autopay.worker.routers.admin_router import router as admin_router
from autopay.worker.routers.merchant_router import router as merchant_router

logger = logging.getLogger(__name__)

_client_manager = None


def set_client_manager(manager):
    global _client_manager
    _client_manager = manager


bot: Optional[Bot] = (
    Bot(token=settings.MANAGEMENT_BOT_TOKEN, default=DefaultBotProperties())
    if settings.MANAGEMENT_BOT_TOKEN
    else None
)
dp = Dispatcher()

dp.include_router(admin_router)
dp.include_router(merchant_router)


async def set_menus():
    if bot is None:
        return
    user_cmds = [
        BotCommand(command="start", description="Start the bot and link account"),
        BotCommand(command="language", description="Change language (EN / RU / UZ)"),
        BotCommand(command="credentials", description="View your Merchant ID and Secrets"),
        BotCommand(command="setcard", description="Set receiving card last 4 digits"),
        BotCommand(command="unsetcard", description="Remove receiving card filter"),
        BotCommand(command="setwebhook", description="Set your webhook URL"),
        BotCommand(command="disconnect", description="Disconnect your Telegram account"),
    ]
    await bot.set_my_commands(user_cmds, scope=BotCommandScopeDefault())
    if settings.ADMIN_TELEGRAM_IDS:
        admin_cmds = [
            BotCommand(command="start", description="Open Admin Control Panel"),
            BotCommand(command="stats", description="View system statistics"),
            BotCommand(command="merchants", description="List all connected merchants"),
            BotCommand(command="ban", description="Ban a merchant"),
        ]
        admin_ids = [
            int(x.strip()) for x in settings.ADMIN_TELEGRAM_IDS.split(",") if x.strip().isdigit()
        ]
        for aid in admin_ids:
            try:
                await bot.set_my_commands(
                    admin_cmds + user_cmds, scope=BotCommandScopeChat(chat_id=aid)
                )
            except Exception as ex:
                logger.warning(f"Could not set admin commands for {aid}: {ex}")
