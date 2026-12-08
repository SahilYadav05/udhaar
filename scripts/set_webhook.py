"""Point Telegram at your webhook.

    python scripts/set_webhook.py https://<your-tunnel>.trycloudflare.com

Uses TELEGRAM_BOT_TOKEN and TELEGRAM_WEBHOOK_SECRET from .env.
"""

import sys

from udhaar.config import get_settings
from udhaar.telegram import TelegramClient


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    base = sys.argv[1].rstrip("/")
    settings = get_settings()
    client = TelegramClient(settings.telegram_bot_token)
    client.set_webhook(f"{base}/telegram/webhook", settings.telegram_webhook_secret)
    print(f"Webhook set to {base}/telegram/webhook for @{client.bot_username}")


if __name__ == "__main__":
    main()
