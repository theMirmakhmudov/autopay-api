import argparse
import asyncio
import os
import secrets
import subprocess
import sys
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config

_SENSITIVE_ENV_KEYS = {
    "TELEGRAM_API_HASH",
    "MANAGEMENT_BOT_TOKEN",
    "CLOUDFLARE_TUNNEL_TOKEN",
    "ENCRYPTION_KEY",
    "POSTGRES_PASSWORD",
    "INTERNAL_WEBHOOK_SECRET",
}


def _write_private_file(path: str, content: str) -> None:
    """Write a secret-bearing file with owner-only (0600) permissions."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _mask_secret(value: str) -> str:
    if len(value) <= 6:
        return "****"
    return f"****{value[-4:]}"


def get_alembic_config():
    """Return the programmatic Alembic config."""
    package_dir = Path(__file__).parent
    alembic_ini_path = package_dir / "alembic.ini"
    alembic_cfg = Config(str(alembic_ini_path))
    alembic_cfg.set_main_option("script_location", str(package_dir / "alembic"))
    return alembic_cfg


def init_command(args):
    """Interactive initialization of .env file."""
    if os.path.exists(".env"):
        print("⚠️ A .env file already exists in the current directory.")
        overwrite = input("Do you want to overwrite it? (y/N): ")
        if overwrite.lower() != "y":
            print("Aborted.")
            return

    print("\n🚀 Welcome to AutopayBot Initialization!")
    print("-" * 40)

    api_id = input("1. Enter your TELEGRAM_API_ID (from https://my.telegram.org): ").strip()
    api_hash = input("2. Enter your TELEGRAM_API_HASH: ").strip()
    bot_token = input("3. Enter your MANAGEMENT_BOT_TOKEN (from @BotFather): ").strip()
    admin_ids = input("4. Enter your ADMIN_TELEGRAM_IDS (comma-separated, e.g., 123456789): ").strip()
    if not admin_ids or not bot_token:
        print("MANAGEMENT_BOT_TOKEN and ADMIN_TELEGRAM_IDS are required! Aborting.")
        return

    from cryptography.fernet import Fernet

    encryption_key = Fernet.generate_key().decode()
    print("   ✅ Generated secure Fernet ENCRYPTION_KEY.")

    env_template = f"""# AvtoPaymentBot Environment Variables
DATABASE_URL=sqlite:///./payment_system.db
TELEGRAM_API_ID={api_id or "0"}
TELEGRAM_API_HASH={api_hash}
MANAGEMENT_BOT_TOKEN={bot_token}
ADMIN_TELEGRAM_IDS={admin_ids}
ENCRYPTION_KEY={encryption_key}
SENTRY_DSN=
"""
    _write_private_file(".env", env_template)

    print("-" * 40)
    print("✅ .env file successfully created (permissions: 0600)!")
    print("Next steps:")
    print("  1. Run 'autopay upgrade' to initialize the database.")
    print("  2. Run 'autopay start' to boot the server and background worker.\n")


def deploy_command(args):
    """Generate a production-ready deployment stack for AutopayBot."""

    if os.path.exists("docker-compose.yml"):
        print("⚠️ A docker-compose.yml file already exists in the current directory.")
        overwrite = input("Do you want to run the wizard again and overwrite it? (y/N): ")
        if overwrite.lower() != "y":
            print("Aborted. If you just want to update, run: autopay update")
            return

    # Parse existing .env if present
    env_data = {}
    if os.path.exists(".env"):
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    env_data[key.strip()] = val.strip()

    def prompt_env(prompt_msg, key_name):
        default_val = env_data.get(key_name, "")
        if default_val:
            shown_default = (
                _mask_secret(default_val) if key_name in _SENSITIVE_ENV_KEYS else default_val
            )
            display_prompt = f"{prompt_msg} [{shown_default}]: "
        else:
            display_prompt = f"{prompt_msg}: "

        user_input = input(display_prompt).strip()
        return user_input if user_input else default_val

    print("\n" + "═" * 70)
    print(" 🛠️  STEP 1: TELEGRAM BOT CONFIGURATION")
    print("═" * 70)
    print("Welcome to the Autopay Deploy Wizard. We'll set up your environment step-by-step.\n")

    print("ℹ️ Get your API_ID and API_HASH from https://my.telegram.org (App API ID)")
    api_id = prompt_env("👉 TELEGRAM_API_ID (e.g. 12345678)", "TELEGRAM_API_ID")

    print("\nℹ️ The hash is a long string of letters and numbers from my.telegram.org")
    api_hash = prompt_env("👉 TELEGRAM_API_HASH (e.g. abc123def...)", "TELEGRAM_API_HASH")

    print("\nℹ️ Get your Bot Token by creating a new bot with @BotFather on Telegram")
    bot_token = prompt_env(
        "👉 MANAGEMENT_BOT_TOKEN (e.g. 12345:ABC-DEF...)", "MANAGEMENT_BOT_TOKEN"
    )

    print("\nℹ️ Your personal Telegram User ID (e.g. from @userinfobot) to access the Admin Panel")
    admin_id = prompt_env("👉 ADMIN_TELEGRAM_IDS (e.g. 987654321)", "ADMIN_TELEGRAM_IDS")

    print("\n" + "═" * 70)
    print(" ☁️  STEP 2: CLOUDFLARE TUNNEL (Remotely Managed)")
    print("═" * 70)
    domain = input(
        "👉 What is your full domain name? (e.g. api.cerifynow.uz) [leave empty to skip]: "
    ).strip()
    # Parse domain dynamically
    parts = domain.split(".")
    if len(parts) > 2:
        subdomain = parts[0]
        root_domain = ".".join(parts[1:])
    else:
        subdomain = "(leave blank)"
        root_domain = domain if domain else "<your-domain>"

    if domain:
        print("\nTo connect your server to your domain without opening ports:")
        print("  1. Go to: https://dash.cloudflare.com/ -> Networking -> Tunnels")
        print("  2. Click 'Create a tunnel' -> Select 'Cloudflared' -> Name it (e.g. autopay_api)")
        print("  3. Copy the long Token (starts with eyJh...) from the 'Install connector' step.")
        print("  4. Click Next (or go to Configure -> Routes -> Add public hostname)")
        print("  5. Fill in the published application form EXACTLY like this:")
        print(f"       - Subdomain (optional) : {subdomain}")
        print(f"       - Domain               : {root_domain}")
        print("       - Service Type         : HTTP")
        print("       - Service URL          : autopay_nginx:80")
        print("  6. Click 'Save hostname'\n")

    tunnel_token = prompt_env(
        "👉 Paste your Cloudflare Tunnel Token (eyJh...)", "CLOUDFLARE_TUNNEL_TOKEN"
    )

    from cryptography.fernet import Fernet

    encryption_key = env_data.get("ENCRYPTION_KEY") or Fernet.generate_key().decode()
    postgres_password = env_data.get("POSTGRES_PASSWORD") or secrets.token_urlsafe(24)

    compose_template = """version: '3.8'

services:
  db:
    image: postgres:15-alpine
    container_name: autopay_db
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      POSTGRES_DB: autopay
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 5s
      retries: 5
    restart: unless-stopped

  migrate:
    image: ghcr.io/themirmakhmudov/autopaybot:main
    container_name: autopay_migrate
    command: autopay upgrade
    env_file:
      - .env
    environment:
      - DATABASE_URL=postgresql://postgres:${POSTGRES_PASSWORD}@db:5432/autopay
    depends_on:
      db:
        condition: service_healthy
    restart: "no"

  api:
    image: ghcr.io/themirmakhmudov/autopaybot:main
    container_name: autopay_api
    command: autopay web
    env_file:
      - .env
    environment:
      - DATABASE_URL=postgresql://postgres:${POSTGRES_PASSWORD}@db:5432/autopay
    depends_on:
      migrate:
        condition: service_completed_successfully
    restart: unless-stopped

  worker:
    image: ghcr.io/themirmakhmudov/autopaybot:main
    container_name: autopay_worker
    command: autopay worker
    env_file:
      - .env
    environment:
      - DATABASE_URL=postgresql://postgres:${POSTGRES_PASSWORD}@db:5432/autopay
    depends_on:
      migrate:
        condition: service_completed_successfully
    restart: unless-stopped

  nginx:
    image: nginx:alpine
    container_name: autopay_nginx
    ports:
      - "127.0.0.1:8088:80"
    volumes:
      - ./nginx/nginx.conf:/etc/nginx/nginx.conf:ro
    depends_on:
      - api
    restart: unless-stopped

  cloudflared:
    image: cloudflare/cloudflared:latest
    container_name: autopay_tunnel
    restart: always
    command: tunnel --no-autoupdate run
    environment:
      - TUNNEL_TOKEN=${CLOUDFLARE_TUNNEL_TOKEN}
    depends_on:
      - nginx

volumes:
  postgres_data:
"""

    nginx_template = """events {}

http {
    server {
        listen 80;
        server_name _;

        location / {
            proxy_pass http://api:8000;
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto https;
            proxy_read_timeout 360s;
        }
    }
}
"""

    env_template = f"""TELEGRAM_API_ID={api_id}
TELEGRAM_API_HASH={api_hash}
MANAGEMENT_BOT_TOKEN={bot_token}
ADMIN_TELEGRAM_IDS={admin_id}
ENCRYPTION_KEY={encryption_key}
POSTGRES_PASSWORD={postgres_password}
CLOUDFLARE_TUNNEL_TOKEN={tunnel_token}
"""

    # Write files
    os.makedirs("nginx", exist_ok=True)

    with open("docker-compose.yml", "w", encoding="utf-8") as f:
        f.write(compose_template)
    with open("nginx/nginx.conf", "w", encoding="utf-8") as f:
        f.write(nginx_template)

    if not os.path.exists(".env"):
        _write_private_file(".env", env_template)
    else:
        overwrite_env = input(
            "⚠️ A .env file already exists. Do you want to overwrite it with these new credentials? (y/N): "
        )
        if overwrite_env.lower() == "y":
            _write_private_file(".env", env_template)

    print("\n✅ Production deployment files generated successfully!")
    print("\n⚠️ IMPORTANT: You are using a Remotely Managed Cloudflare Tunnel.")
    print(
        f"Make sure you added the Public Hostname in your Cloudflare dashboard for {domain} pointing to http://autopay_nginx:80"
    )
    print("\nTo start your bot in production, run:")
    print("  docker compose up -d --force-recreate")


def update_command(args):
    """Pulls the latest images and restarts the docker containers."""
    if not os.path.exists("docker-compose.yml"):
        print("❌ No docker-compose.yml found. Please run 'autopay deploy' first.")
        return

    print("\n🔄 Updating AutopayBot to the latest version...")
    try:
        subprocess.run(["docker", "compose", "pull"], check=True)
        subprocess.run(["docker", "compose", "up", "-d"], check=True)
        subprocess.run(["docker", "compose", "restart", "nginx", "cloudflared"], check=True)
    except subprocess.CalledProcessError as ex:
        print(f"❌ Update failed with exit code {ex.returncode}.")
        return
    print("✅ Update complete!\n")


def start_command(args):
    """Start both the FastAPI backend and the background worker simultaneously."""
    print("🚀 Starting AutopayBot Full System...")

    web_process = subprocess.Popen(
        [sys.executable, "-m", "autopay", "web", "--host", args.host, "--port", str(args.port)]
    )
    worker_process = subprocess.Popen([sys.executable, "-m", "autopay", "worker"])

    try:
        web_process.wait()
        worker_process.wait()
    except KeyboardInterrupt:
        print("\nStopping AutopayBot...")
        web_process.terminate()
        worker_process.terminate()
        web_process.wait()
        worker_process.wait()
        print("✅ System cleanly shutdown.")


def upgrade_command(args):
    """Run database migrations."""
    alembic_cfg = get_alembic_config()
    command.upgrade(alembic_cfg, "head")
    print("✅ Database upgraded successfully.")


def web_command(args):
    """Start the FastAPI backend."""
    uvicorn.run("autopay.app:app", host=args.host, port=args.port, reload=args.reload)


def worker_command(args):
    """Start the Telethon userbot background worker."""
    from autopay.worker.main import main as run_worker

    print("Starting Autopay background worker...")
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        print("\nWorker stopped by user.")


def main():
    parser = argparse.ArgumentParser(description="Autopay Bot Management CLI")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # init
    subparsers.add_parser("init", help="Interactive .env configuration wizard")

    # deploy
    subparsers.add_parser(
        "deploy", help="Generate docker-compose.yml for production deployment"
    )

    # start
    parser_start = subparsers.add_parser(
        "start", help="Boot both Web API and Background Worker simultaneously"
    )
    parser_start.add_argument("--host", default="0.0.0.0", help="Host to bind (default: 0.0.0.0)")
    parser_start.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")

    # upgrade
    subparsers.add_parser("upgrade", help="Run database migrations")

    # web
    parser_web = subparsers.add_parser("web", help="Start the FastAPI web server only")
    parser_web.add_argument("--host", default="0.0.0.0", help="Host to bind (default: 0.0.0.0)")
    parser_web.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    parser_web.add_argument("--reload", action="store_true", help="Enable auto-reload")

    # worker
    subparsers.add_parser("worker", help="Start the background worker only")

    # update
    subparsers.add_parser(
        "update", help="Pull latest images and restart Docker containers"
    )

    args = parser.parse_args()

    if args.command == "init":
        init_command(args)
    elif args.command == "deploy":
        deploy_command(args)
    elif args.command == "update":
        update_command(args)
    elif args.command == "start":
        start_command(args)
    elif args.command == "upgrade":
        upgrade_command(args)
    elif args.command == "web":
        web_command(args)
    elif args.command == "worker":
        worker_command(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
