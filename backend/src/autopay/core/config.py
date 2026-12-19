from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Auto Payment API"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"

    # Database
    DATABASE_URL: str = "sqlite:///./payment_system.db"

    # Telegram Worker Credentials (get from https://my.telegram.org)
    TELEGRAM_API_ID: int = 0
    TELEGRAM_API_HASH: str = ""
    MANAGEMENT_BOT_TOKEN: str = ""
    ADMIN_TELEGRAM_IDS: str = ""  # Comma-separated list of admin user IDs

    # Security — Fernet key for encrypting secrets/sessions at rest
    # Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    ENCRYPTION_KEY: str = ""
    ALLOW_PRIVATE_WEBHOOKS: bool = False

    # Optional server-only secret to enable HTTP POST /api/v1/webhooks/telegram.
    # Leave empty to keep the endpoint disabled (built-in worker runs in-process).
    INTERNAL_WEBHOOK_SECRET: str = ""

    # WebSocket controls
    WS_TOKEN_TTL_SECONDS: int = 360
    MAX_WS_PER_MERCHANT: int = 200

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")


settings = Settings()
