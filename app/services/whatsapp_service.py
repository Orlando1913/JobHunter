import logging
import os
import threading
import time
from typing import Final

from dotenv import load_dotenv
from twilio.base.exceptions import TwilioException
from twilio.rest import Client

load_dotenv()

logger = logging.getLogger(__name__)

ACCOUNT_SID: Final[str | None] = os.getenv("TWILIO_ACCOUNT_SID")
AUTH_TOKEN: Final[str | None] = os.getenv("TWILIO_AUTH_TOKEN")
WHATSAPP_FROM: Final[str | None] = os.getenv("TWILIO_WHATSAPP_FROM")

DELIVERY_POLL_ATTEMPTS = 10
DELIVERY_POLL_INTERVAL_SECONDS = 2
FINAL_DELIVERY_STATUSES = {"delivered", "read", "failed", "undelivered"}


def _masked_phone_number(phone_number: str) -> str:
    digits = "".join(character for character in phone_number if character.isdigit())
    return f"***{digits[-4:]}" if digits else "***"


def _monitor_delivery(message_sid: str, phone_number: str) -> None:
    client = Client(ACCOUNT_SID, AUTH_TOKEN)
    last_status = None

    for attempt in range(DELIVERY_POLL_ATTEMPTS):
        try:
            message = client.messages(message_sid).fetch()
        except TwilioException as exc:
            logger.warning(
                "Twilio delivery status lookup failed: sid=%s code=%s http_status=%s",
                message_sid,
                exc.code,
                exc.status,
            )
            return

        if message.status != last_status:
            logger.info(
                "Twilio WhatsApp delivery update: sid=%s status=%s recipient=%s",
                message_sid,
                message.status,
                _masked_phone_number(phone_number),
            )
            last_status = message.status

        if message.status in FINAL_DELIVERY_STATUSES:
            if message.status in {"failed", "undelivered"}:
                logger.error(
                    "Twilio WhatsApp delivery failed: sid=%s status=%s error_code=%s recipient=%s",
                    message_sid,
                    message.status,
                    message.error_code,
                    _masked_phone_number(phone_number),
                )
            return

        if attempt < DELIVERY_POLL_ATTEMPTS - 1:
            time.sleep(DELIVERY_POLL_INTERVAL_SECONDS)

    logger.warning(
        "Twilio WhatsApp delivery is still pending: sid=%s last_status=%s recipient=%s",
        message_sid,
        last_status,
        _masked_phone_number(phone_number),
    )


def _send_whatsapp(
    message: str,
    phone_number: str,
    *,
    track_delivery: bool,
) -> str:
    missing = [
        name
        for name, value in (
            ("TWILIO_ACCOUNT_SID", ACCOUNT_SID),
            ("TWILIO_AUTH_TOKEN", AUTH_TOKEN),
            ("TWILIO_WHATSAPP_FROM", WHATSAPP_FROM),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(f"Missing Twilio configuration: {', '.join(missing)}")

    if not ACCOUNT_SID or not AUTH_TOKEN or not WHATSAPP_FROM:
        raise RuntimeError("Twilio configuration is incomplete")

    from_number = WHATSAPP_FROM
    if not from_number.startswith("whatsapp:"):
        from_number = f"whatsapp:{from_number}"

    to_number = phone_number
    if not to_number.startswith("whatsapp:"):
        to_number = f"whatsapp:{to_number}"

    client = Client(ACCOUNT_SID, AUTH_TOKEN)
    try:
        response = client.messages.create(
            body=message,
            from_=from_number,
            to=to_number,
        )
    except TwilioException as exc:
        logger.error(
            "Twilio rejected WhatsApp message: code=%s http_status=%s recipient=%s",
            exc.code,
            exc.status,
            _masked_phone_number(phone_number),
        )
        raise

    logger.info(
        "Twilio accepted WhatsApp message: sid=%s status=%s recipient=%s",
        response.sid,
        response.status,
        _masked_phone_number(phone_number),
    )
    if track_delivery:
        threading.Thread(
            target=_monitor_delivery,
            args=(response.sid, phone_number),
            daemon=True,
        ).start()

    return response.sid


def send_whatsapp(message: str, phone_number: str) -> str:
    return _send_whatsapp(message, phone_number, track_delivery=False)


def send_whatsapp_with_delivery_tracking(
    message: str,
    phone_number: str,
) -> str:
    return _send_whatsapp(message, phone_number, track_delivery=True)