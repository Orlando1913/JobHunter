import os

import requests
from dotenv import load_dotenv

load_dotenv()


def send_telegram_message(message: str, chat_id: str | None = None) -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
    if not chat_id:
        raise RuntimeError("A Telegram chat ID is required")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        response = requests.post(
            url,
            json={"chat_id": chat_id, "text": message},
            timeout=15,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        status = exc.response.status_code if exc.response is not None else None
        detail = f"HTTP {status}" if status else "network or TLS error"
        raise RuntimeError(f"Telegram delivery failed: {detail}") from None

    result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Telegram API rejected the message")
    return str(result["result"]["message_id"])