import logging
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from autopay.core.database import SessionLocal
from autopay.models.payment import BotUserPreference

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = ("en", "ru", "uz")
DEFAULT_LANGUAGE = "en"

LANGUAGE_LABELS: dict[str, str] = {
    "en": "🇬🇧 English",
    "ru": "🇷🇺 Русский",
    "uz": "🇺🇿 O'zbekcha",
}

LANGUAGE_PICKER_PROMPT = "🌐 **Choose your language / Выберите язык / Tilni tanlang**"

_lang_cache: dict[int, str] = {}


def clear_lang_cache() -> None:
    """Clear the in-memory language cache."""
    _lang_cache.clear()


def get_user_lang(user_id: int | None) -> str:
    """Return the preferred language for a Telegram user, falling back to DEFAULT_LANGUAGE."""
    if user_id is None:
        return DEFAULT_LANGUAGE
    cached = _lang_cache.get(user_id)
    if cached in SUPPORTED_LANGUAGES:
        return cached
    db = SessionLocal()
    try:
        pref = (
            db.query(BotUserPreference)
            .filter(BotUserPreference.telegram_id == str(user_id))
            .first()
        )
        if pref and pref.language in SUPPORTED_LANGUAGES:
            lang = str(pref.language)
            _lang_cache[user_id] = lang
            return lang
    except Exception as ex:
        logger.warning(f"Failed to load language preference for {user_id}: {ex}")
    finally:
        db.close()
    return DEFAULT_LANGUAGE


def set_user_lang(user_id: int, lang: str) -> str:
    """Persist and cache the user's preferred language."""
    normalized = lang if lang in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE
    _lang_cache[user_id] = normalized
    db = SessionLocal()
    try:
        pref = (
            db.query(BotUserPreference)
            .filter(BotUserPreference.telegram_id == str(user_id))
            .first()
        )
        if pref:
            pref.language = normalized
        else:
            db.add(BotUserPreference(telegram_id=str(user_id), language=normalized))
        db.commit()
    except Exception as ex:
        logger.warning(f"Failed to persist language preference for {user_id}: {ex}")
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()
    return normalized


def get_language_keyboard(prefix: str = "lang_start_") -> InlineKeyboardMarkup:
    """Return a single-row inline keyboard to select EN, RU, or UZ."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=f"{prefix}{code}")
                for code, label in LANGUAGE_LABELS.items()
            ]
        ]
    )


TRANSLATIONS: dict[str, dict[str, str]] = {
    # Navigation & buttons
    "btn_stats": {
        "en": "Stats",
        "ru": "Статистика",
        "uz": "Statistika",
    },
    "btn_merchants": {
        "en": "Merchants",
        "ru": "Мерчанты",
        "uz": "Merchantlar",
    },
    "btn_revenue": {
        "en": "Revenue",
        "ru": "Выручка",
        "uz": "Daromad",
    },
    "btn_recent": {
        "en": "Recent",
        "ru": "Последние",
        "uz": "Oxirgi",
    },
    "btn_errors": {
        "en": "Errors",
        "ru": "Ошибки",
        "uz": "Xatolar",
    },
    "btn_broadcast": {
        "en": "Broadcast",
        "ru": "Рассылка",
        "uz": "Xabar yuborish",
    },
    "btn_view_all_payments": {
        "en": "View All Payments",
        "ru": "Все платежи",
        "uz": "Barcha to'lovlar",
    },
    "btn_add_merchant": {
        "en": "Add Merchant",
        "ru": "Добавить мерчанта",
        "uz": "Merchant qo'shish",
    },
    "btn_close": {
        "en": "Close",
        "ru": "Закрыть",
        "uz": "Yopish",
    },
    "btn_back": {
        "en": "🔙 Back",
        "ru": "🔙 Назад",
        "uz": "🔙 Orqaga",
    },
    "btn_cancel": {
        "en": "🔙 Cancel",
        "ru": "🔙 Отмена",
        "uz": "🔙 Bekor qilish",
    },
    "btn_prev": {
        "en": "Prev",
        "ru": "Назад",
        "uz": "Oldingi",
    },
    "btn_next": {
        "en": "Next",
        "ru": "Далее",
        "uz": "Keyingi",
    },
    "btn_keypad_backup": {
        "en": "🔢 Use Keypad (Backup)",
        "ru": "🔢 Клавиатура (запасной)",
        "uz": "🔢 Klaviatura (zaxira)",
    },
    "btn_keypad_clear": {
        "en": "🧹 Clear",
        "ru": "🧹 Очистить",
        "uz": "🧹 Tozalash",
    },
    "btn_keypad_cancel": {
        "en": "❌ Cancel",
        "ru": "❌ Отмена",
        "uz": "❌ Bekor qilish",
    },
    # Language & access
    "language_updated": {
        "en": "{icon} **Language updated:** English",
        "ru": "{icon} **Язык изменён:** Русский",
        "uz": "{icon} **Til o'zgartirildi:** O'zbekcha",
    },
    "access_denied": {
        "en": (
            "{icon} **Access Denied.**\n\n"
            "You are not an authorized merchant. Please contact the administrator."
        ),
        "ru": (
            "{icon} **Доступ запрещён.**\n\n"
            "Вы не являетесь авторизованным мерчантом. Пожалуйста, свяжитесь с администратором."
        ),
        "uz": (
            "{icon} **Ruxsat berilmadi.**\n\n"
            "Siz tasdiqlangan merchant emassiz. Iltimos, administratorga murojaat qiling."
        ),
    },
    "access_denied_short": {
        "en": "Access denied",
        "ru": "Доступ запрещён",
        "uz": "Ruxsat yo'q",
    },
    "admin_no_permission": {
        "en": "{icon} **Sorry!** You do not have permission to perform this action.",
        "ru": "{icon} **Извините!** У вас нет прав для выполнения этого действия.",
        "uz": "{icon} **Kechirasiz!** Ushbu amalni bajarish uchun huquqingiz yo'q.",
    },
    "admin_panel_title": {
        "en": "**{icon} Admin Control Panel**",
        "ru": "**{icon} Панель администратора**",
        "uz": "**{icon} Admin boshqaruv paneli**",
    },
    # Merchant flow & commands
    "merchant_welcome_phone": {
        "en": (
            "**👋 Welcome to Auto Payment Gateway!**\n\n"
            "Send your Uzbek phone number to link your account:\n"
            "Example: `+998901234567`"
        ),
        "ru": (
            "**👋 Добро пожаловать в Auto Payment Gateway!**\n\n"
            "Отправьте ваш узбекский номер телефона для привязки аккаунта:\n"
            "Пример: `+998901234567`"
        ),
        "uz": (
            "**👋 Auto Payment Gateway tizimiga xush kelibsiz!**\n\n"
            "Hisobingizni ulash uchun O'zbekiston telefon raqamingizni yuboring:\n"
            "Namuna: `+998901234567`"
        ),
    },
    "not_connected_start": {
        "en": "{icon} **You are not connected!**\nPlease connect using /start.",
        "ru": "{icon} **Вы не подключены!**\nПожалуйста, подключитесь через /start.",
        "uz": "{icon} **Tizimga ulanmagansiz!**\nIltimos, /start orqali ulaning.",
    },
    "not_connected_short": {
        "en": "{icon} **You are not connected.**",
        "ru": "{icon} **Вы не подключены.**",
        "uz": "{icon} **Siz tizimga ulanmagansiz.**",
    },
    "not_set": {
        "en": "Not Set",
        "ru": "Не задан",
        "uz": "O'rnatilmagan",
    },
    "credentials_body": {
        "en": (
            "**{lock} Your Credentials**\n\n"
            "**{id} Merchant ID:** `{merchant_id}`\n"
            "**{shield} Webhook Secret:** `{webhook_secret}`\n"
            "**{globe} Webhook URL:** `{webhook_url}`\n\n"
            "{warning} *Note: API Key is hashed and cannot be shown again. Contact admin to reset.*"
        ),
        "ru": (
            "**{lock} Ваши учётные данные**\n\n"
            "**{id} Merchant ID:** `{merchant_id}`\n"
            "**{shield} Webhook Secret:** `{webhook_secret}`\n"
            "**{globe} Webhook URL:** `{webhook_url}`\n\n"
            "{warning} *Примечание: API-ключ хранится в хешированном виде. "
            "Для сброса обратитесь к администратору.*"
        ),
        "uz": (
            "**{lock} Sizning ma'lumotlaringiz**\n\n"
            "**{id} Merchant ID:** `{merchant_id}`\n"
            "**{shield} Webhook Secret:** `{webhook_secret}`\n"
            "**{globe} Webhook URL:** `{webhook_url}`\n\n"
            "{warning} *Eslatma: API kalit xeshlangan holda saqlanadi. "
            "Qayta tiklash uchun adminga murojaat qiling.*"
        ),
    },
    "setcard_usage": {
        "en": "Usage: /setcard *4183",
        "ru": "Использование: /setcard *4183",
        "uz": "Foydalanish: /setcard *4183",
    },
    "setcard_invalid": {
        "en": (
            "{icon} **Invalid format!**\n"
            "Please enter the last 4 digits of your card (e.g. `*4183`)."
        ),
        "ru": (
            "{icon} **Неверный формат!**\n"
            "Пожалуйста, введите последние 4 цифры карты (например, `*4183`)."
        ),
        "uz": (
            "{icon} **Noto'g'ri format!**\n"
            "Iltimos, kartaning oxirgi 4 raqamini kiriting (masalan, `*4183`)."
        ),
    },
    "setcard_saved": {
        "en": "💳 **Saved successfully!**\nCard filter set to: `{mask}`.",
        "ru": "💳 **Успешно сохранено!**\nФильтр карты установлен: `{mask}`.",
        "uz": "💳 **Muvaffaqiyatli saqlandi!**\nKarta filtri: `{mask}` etib belgilandi.",
    },
    "profile_not_found": {
        "en": "{icon} **Sorry!** Your profile was not found.",
        "ru": "{icon} **Извините!** Ваш профиль не найден.",
        "uz": "{icon} **Afsuski!** Sizning profilingiz topilmadi.",
    },
    "unsetcard_done": {
        "en": "{icon} **Card filter removed!**",
        "ru": "{icon} **Фильтр карты удалён!**",
        "uz": "{icon} **Karta filtri o'chirildi!**",
    },
    "not_registered": {
        "en": "{icon} **You are not registered in the system.**",
        "ru": "{icon} **Вы не зарегистрированы в системе.**",
        "uz": "{icon} **Siz tizimdan ro'yxatdan o'tmagansiz.**",
    },
    "setwebhook_usage": {
        "en": "Usage: /setwebhook https://...",
        "ru": "Использование: /setwebhook https://...",
        "uz": "Foydalanish: /setwebhook https://...",
    },
    "setwebhook_invalid": {
        "en": "{icon} **Invalid Webhook URL!**\n{reason}",
        "ru": "{icon} **Неверный Webhook URL!**\n{reason}",
        "uz": "{icon} **Noto'g'ri Webhook manzili!**\n{reason}",
    },
    "setwebhook_saved": {
        "en": "{icon} **Webhook saved:**\n`{url}`",
        "ru": "{icon} **Webhook сохранён:**\n`{url}`",
        "uz": "{icon} **Webhook saqlandi:**\n`{url}`",
    },
    "disconnect_done": {
        "en": (
            "🔌 **Session stopped!**\n"
            "The bot will no longer read your payment messages."
        ),
        "ru": (
            "🔌 **Сессия остановлена!**\n"
            "Бот больше не будет читать ваши сообщения о платежах."
        ),
        "uz": (
            "🔌 **Sessiya to'xtatildi!**\n"
            "Bot endi to'lov xabarlaringizni o'qimaydi."
        ),
    },
    "phone_invalid": {
        "en": "{icon} **Invalid phone number!**\nFormat: `+998901234567`",
        "ru": "{icon} **Неверный номер телефона!**\nФормат: `+998901234567`",
        "uz": "{icon} **Telefon raqam noto'g'ri!**\nFormat: `+998901234567`",
    },
    "sending_code": {
        "en": "{icon} **Sending verification code...**",
        "ru": "{icon} **Отправляем код подтверждения...**",
        "uz": "{icon} **Tasdiqlash kodi yuborilmoqda...**",
    },
    "code_sent_prompt": {
        "en": (
            "{icon} **Code sent!**\n\n"
            "Reply with the code split by `-` or `+` so Telegram doesn't block it:\n"
            "`123-45` or `123+45` (or `1-2-3-4-5`)\n\n"
            "*Or tap **Use Keypad (Backup)** below.*"
        ),
        "ru": (
            "{icon} **Код отправлен!**\n\n"
            "Отправьте код, разделив его через `-` или `+`, чтобы Telegram его не заблокировал:\n"
            "`123-45` или `123+45` (или `1-2-3-4-5`)\n\n"
            "*Или нажмите **Клавиатура (запасной)** ниже.*"
        ),
        "uz": (
            "{icon} **Kod yuborildi!**\n\n"
            "Telegram bloklamasligi uchun kodni `-` yoki `+` bilan ajratib yuboring:\n"
            "`123-45` yoki `123+45` (yoki `1-2-3-4-5`)\n\n"
            "*Yoki quyidagi **Klaviatura (zaxira)** tugmasini bosing.*"
        ),
    },
    "code_send_error": {
        "en": "{icon} Failed to send verification code. Please try again with /start.",
        "ru": "{icon} Ошибка при отправке кода. Попробуйте снова через /start.",
        "uz": "{icon} Kod yuborishda xatolik yuz berdi. /start orqali qayta urinib ko'ring.",
    },
    "session_not_found": {
        "en": "{icon} Error: Session not found. Send /start",
        "ru": "{icon} Ошибка: сессия не найдена. Отправьте /start",
        "uz": "{icon} Xatolik: Sessiya topilmadi. /start",
    },
    "session_expired_alert": {
        "en": "Session expired. Send /start",
        "ru": "Сессия истекла. Отправьте /start",
        "uz": "Sessiya tugagan. /start yuboring",
    },
    "session_expired_msg": {
        "en": "{icon} **Session expired.** Send /start to try again.",
        "ru": "{icon} **Сессия истекла.** Отправьте /start, чтобы начать заново.",
        "uz": "{icon} **Sessiya tugagan.** Qaytadan boshlash uchun /start yuboring.",
    },
    "ask_2fa": {
        "en": "{icon} Two-step verification (2FA) is enabled. Please send your password:",
        "ru": "{icon} Включена двухэтапная аутентификация (2FA). Отправьте пароль:",
        "uz": "{icon} Ikki bosqichli parol (2FA) o'rnatilgan. Parolni yuboring:",
    },
    "ask_2fa_text_only": {
        "en": "{icon} Please send your password as text.",
        "ru": "{icon} Пожалуйста, отправьте пароль текстом.",
        "uz": "{icon} Iltimos, parolni matn ko'rinishida yuboring.",
    },
    "code_invalid_keypad": {
        "en": "{icon} **Invalid code!** Please re-enter it.",
        "ru": "{icon} **Неверный код!** Введите его снова.",
        "uz": "{icon} **Kod noto'g'ri!** Qaytadan kiriting.",
    },
    "code_invalid_retry": {
        "en": "{icon} **Invalid code!** Please try again using `123-45` or `123+45`:",
        "ru": "{icon} **Неверный код!** Попробуйте снова в формате `123-45` или `123+45`:",
        "uz": (
            "{icon} **Kod noto'g'ri!** Qaytadan `123-45` yoki `123+45` ko'rinishida yuboring:"
        ),
    },
    "code_expired_blocked": {
        "en": (
            "{icon} **Code expired or was blocked by Telegram.**\n\n"
            "Send /start to try again (use `123-45` or **Use Keypad (Backup)**)."
        ),
        "ru": (
            "{icon} **Код истёк или был заблокирован Telegram.**\n\n"
            "Отправьте /start и попробуйте снова "
            "(используйте `123-45` или **Клавиатура (запасной)**)."
        ),
        "uz": (
            "{icon} **Kod eskirgan yoki Telegram tomonidan bloklangan.**\n\n"
            "/start orqali qaytadan urinib ko'ring "
            "(`123-45` yoki **Klaviatura (zaxira)** dan foydalaning)."
        ),
    },
    "sign_in_failed": {
        "en": "{icon} **Connection error occurred.** Please try again with /start.",
        "ru": "{icon} **Ошибка подключения.** Попробуйте снова через /start.",
        "uz": "{icon} **Ulanishda xatolik yuz berdi.** /start orqali qayta urinib ko'ring.",
    },
    "sign_in_2fa_failed": {
        "en": "{icon} **Incorrect 2FA password or connection error.** Please try again with /start.",
        "ru": "{icon} **Неверный 2FA пароль или ошибка подключения.** Попробуйте снова через /start.",
        "uz": (
            "{icon} **2FA paroli noto'g'ri yoki xatolik yuz berdi.** "
            "/start orqali qayta urinib ko'ring."
        ),
    },
    "code_format_hint": {
        "en": "{icon} **Format:**\n`123-45` or `123+45` (5 digits)",
        "ru": "{icon} **Формат:**\n`123-45` или `123+45` (5 цифр)",
        "uz": "{icon} **Format:**\n`123-45` yoki `123+45` (5 ta raqam)",
    },
    "keypad_title": {
        "en": "🔢 **Backup Keypad**",
        "ru": "🔢 **Запасная клавиатура**",
        "uz": "🔢 **Zaxira klaviaturasi**",
    },
    "keypad_code_line": {
        "en": "Code: `{code}`",
        "ru": "Код: `{code}`",
        "uz": "Kod: `{code}`",
    },
    "keypad_hint": {
        "en": "*Tap digits to avoid Telegram's shared-code block.*",
        "ru": "*Нажимайте цифры, чтобы избежать блокировки кода в Telegram.*",
        "uz": "*Telegram kodni bloklamasligi uchun raqamlarni bosing.*",
    },
    "keypad_cancelled": {
        "en": "{icon} **Cancelled.** Send /start to begin again.",
        "ru": "{icon} **Отменено.** Отправьте /start, чтобы начать заново.",
        "uz": "{icon} **Bekor qilindi.** Qaytadan boshlash uchun /start yuboring.",
    },
    "keypad_enter_5_alert": {
        "en": "Enter all 5 digits first",
        "ru": "Сначала введите все 5 цифр",
        "uz": "Avval barcha 5 ta raqamni kiriting",
    },
    "keypad_verifying": {
        "en": "⏳ **Verifying code...**",
        "ru": "⏳ **Проверяем код...**",
        "uz": "⏳ **Kod tekshirilmoqda...**",
    },
    "login_success_header": {
        "en": "{icon} **Great! Your account is connected.**",
        "ru": "{icon} **Отлично! Ваш аккаунт подключён.**",
        "uz": "{icon} **Ajoyib! Hisobingiz ulandi.**",
    },
    "login_merchant_id": {
        "en": "{icon} **Merchant ID:** `{merchant_id}`",
        "ru": "{icon} **Merchant ID:** `{merchant_id}`",
        "uz": "{icon} **Merchant ID:** `{merchant_id}`",
    },
    "login_api_key": {
        "en": "{icon} **API Key:** `{api_key}`",
        "ru": "{icon} **API Ключ:** `{api_key}`",
        "uz": "{icon} **API Kalit:** `{api_key}`",
    },
    "login_api_key_warning": {
        "en": "{icon} *Save your API Key now. It will not be shown again!*",
        "ru": "{icon} *Сохраните API-ключ прямо сейчас. Больше он показан не будет!*",
        "uz": "{icon} *API Kalitni hoziroq saqlab oling. Boshqa ko'rsatilmaydi!*",
    },
    # Admin panel & tables
    "stats_title": {
        "en": "**{icon} Admin Stats**",
        "ru": "**{icon} Статистика системы**",
        "uz": "**{icon} Tizim statistikasi**",
    },
    "col_metric": {
        "en": "Metric",
        "ru": "Показатель",
        "uz": "Ko'rsatkich",
    },
    "col_active_paid": {
        "en": "Active / Paid",
        "ru": "Актив / Оплачено",
        "uz": "Faol / To'langan",
    },
    "col_total": {
        "en": "Total",
        "ru": "Всего",
        "uz": "Jami",
    },
    "row_merchants": {
        "en": "{icon} Merchants",
        "ru": "{icon} Мерчанты",
        "uz": "{icon} Merchantlar",
    },
    "row_intents": {
        "en": "{icon} Intents",
        "ru": "{icon} Заявки",
        "uz": "{icon} To'lov so'rovlari",
    },
    "row_payments": {
        "en": "{icon} Payments",
        "ru": "{icon} Платежи",
        "uz": "{icon} To'lovlar",
    },
    "merchants_title": {
        "en": " Registered Merchants",
        "ru": " Зарегистрированные мерчанты",
        "uz": " Ro'yxatdan o'tgan merchantlar",
    },
    "merchants_none": {
        "en": "No merchants found.",
        "ru": "Мерчанты не найдены.",
        "uz": "Merchantlar topilmadi.",
    },
    "col_phone": {
        "en": "Phone",
        "ru": "Телефон",
        "uz": "Telefon",
    },
    "col_id": {
        "en": "ID",
        "ru": "ID",
        "uz": "ID",
    },
    "col_status": {
        "en": "Status",
        "ru": "Статус",
        "uz": "Holat",
    },
    "unknown_phone": {
        "en": "Unknown Phone",
        "ru": "Неизвестный номер",
        "uz": "Noma'lum raqam",
    },
    "view_merchants_summary": {
        "en": "View Merchants",
        "ru": "Показать мерчантов",
        "uz": "Merchantlarni ko'rish",
    },
    "ban_provide_id": {
        "en": "Please provide merchant ID.",
        "ru": "Укажите ID мерчанта.",
        "uz": "Iltimos, merchant ID kiriting.",
    },
    "ban_success": {
        "en": "{icon} **Done!** Merchant `{merchant_id}` has been banned and disconnected.",
        "ru": "{icon} **Готово!** Мерчант `{merchant_id}` заблокирован и отключён.",
        "uz": "{icon} **Bajarildi!** Merchant `{merchant_id}` bloklandi va tizimdan uzildi.",
    },
    "revenue_title": {
        "en": "**{icon} Revenue Tracker**",
        "ru": "**{icon} Отслеживание выручки**",
        "uz": "**{icon} Daromad statistikasi**",
    },
    "col_value": {
        "en": "Value",
        "ru": "Значение",
        "uz": "Qiymat",
    },
    "revenue_total_volume": {
        "en": "Total Volume",
        "ru": "Общий объём",
        "uz": "Umumiy hajm",
    },
    "revenue_footnote": {
        "en": "*(Sum of all successfully paid intents)*",
        "ru": "*(Сумма всех успешно оплаченных заявок)*",
        "uz": "*(Muvaffaqiyatli to'langan barcha so'rovlar summasi)*",
    },
    "recent_title": {
        "en": "**{icon} Recent Transactions**",
        "ru": "**{icon} Последние транзакции**",
        "uz": "**{icon} Oxirgi tranzaksiyalar**",
    },
    "recent_none": {
        "en": "*No transactions yet.*",
        "ru": "*Транзакций пока нет.*",
        "uz": "*Hozircha tranzaksiyalar yo'q.*",
    },
    "col_source": {
        "en": "Source",
        "ru": "Источник",
        "uz": "Manba",
    },
    "col_amount_uzs": {
        "en": "Amount (UZS)",
        "ru": "Сумма (UZS)",
        "uz": "Summa (UZS)",
    },
    "col_date": {
        "en": "Date",
        "ru": "Дата",
        "uz": "Sana",
    },
    "errors_title": {
        "en": "**{icon} Recent Unparsed Messages (DLQ)**",
        "ru": "**{icon} Нераспознанные сообщения (DLQ)**",
        "uz": "**{icon} O'qilmagan xabarlar (DLQ)**",
    },
    "errors_all_normal": {
        "en": "{icon} *All systems normal.*",
        "ru": "{icon} *Все системы работают штатно.*",
        "uz": "{icon} *Barcha tizimlar me'yorida.*",
    },
    "col_error": {
        "en": "Error",
        "ru": "Ошибка",
        "uz": "Xato",
    },
    "col_text": {
        "en": "Text",
        "ru": "Текст",
        "uz": "Matn",
    },
    "broadcast_mode": {
        "en": "**{icon} Broadcast Mode Activated**\n\nSend the message you want to broadcast.",
        "ru": "**{icon} Режим рассылки включён**\n\nОтправьте сообщение для рассылки всем мерчантам.",
        "uz": "**{icon} Xabar yuborish rejimi yoqildi**\n\nBarcha merchantlarga yuboriladigan xabarni yozing.",
    },
    "broadcast_send_text": {
        "en": "{icon} **Please send a text message!**",
        "ru": "{icon} **Пожалуйста, отправьте текстовое сообщение!**",
        "uz": "{icon} **Iltimos, matnli xabar yuboring!**",
    },
    "broadcast_empty": {
        "en": "{icon} **Message is empty!**",
        "ru": "{icon} **Сообщение пустое!**",
        "uz": "{icon} **Xabar bo'sh!**",
    },
    "broadcast_sending": {
        "en": "{icon} **Sending to all merchants...**",
        "ru": "{icon} **Отправка всем мерчантам...**",
        "uz": "{icon} **Barcha merchantlarga yuborilmoqda...**",
    },
    "broadcast_announcement": {
        "en": "{icon} **Announcement from Admin**",
        "ru": "{icon} **Объявление от администратора**",
        "uz": "{icon} **Administrator e'loni**",
    },
    "broadcast_sent_count": {
        "en": "{icon} **Announcement sent!** Total: {count}.",
        "ru": "{icon} **Рассылка завершена!** Отправлено: {count}.",
        "uz": "{icon} **E'lon yuborildi!** Jami: {count} ta.",
    },
    "invalid_page_alert": {
        "en": "Invalid page",
        "ru": "Неверная страница",
        "uz": "Noto'g'ri sahifa",
    },
    "payments_title": {
        "en": "**{icon} Payments Database (Page {page})**",
        "ru": "**{icon} База платежей (Страница {page})**",
        "uz": "**{icon} To'lovlar bazasi ({page}-sahifa)**",
    },
    "payments_none": {
        "en": "*No payments found.*",
        "ru": "*Платежи не найдены.*",
        "uz": "*To'lovlar topilmadi.*",
    },
    "col_merchant": {
        "en": "Merchant",
        "ru": "Мерчант",
        "uz": "Merchant",
    },
    "col_amount": {
        "en": "Amount",
        "ru": "Сумма",
        "uz": "Summa",
    },
    "payments_total_records": {
        "en": "*Total records: {count}*",
        "ru": "*Всего записей: {count}*",
        "uz": "*Jami yozuvlar: {count}*",
    },
    "add_merchant_title": {
        "en": "**{icon} Add a New Merchant**\n\nPlease reply with the Telegram User ID of the new merchant.",
        "ru": "**{icon} Добавить мерчанта**\n\nОтправьте Telegram User ID нового мерчанта.",
        "uz": "**{icon} Yangi merchant qo'shish**\n\nYangi merchantning Telegram User ID raqamini yuboring.",
    },
    "invalid_telegram_id": {
        "en": "{icon} **Invalid Telegram ID!**",
        "ru": "{icon} **Неверный Telegram ID!**",
        "uz": "{icon} **Noto'g'ri Telegram ID!**",
    },
    "merchant_already_added": {
        "en": "{icon} **Already added!**",
        "ru": "{icon} **Уже добавлен!**",
        "uz": "{icon} **Oldin qo'shilgan!**",
    },
    "merchant_added_can_connect": {
        "en": "{icon} **Merchant added!** `{telegram_id}` can now connect.",
        "ru": "{icon} **Мерчант добавлен!** `{telegram_id}` теперь может подключиться.",
        "uz": "{icon} **Merchant qo'shildi!** `{telegram_id}` endi ulanishi mumkin.",
    },
}


def t(key: str, lang: str = DEFAULT_LANGUAGE, **kwargs: Any) -> str:
    """Look up a localized template by key and language and format placeholders."""
    entry = TRANSLATIONS[key]
    template = entry.get(lang) or entry[DEFAULT_LANGUAGE]
    return template.format(**kwargs) if kwargs else template
