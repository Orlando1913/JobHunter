import os
import smtplib
import ssl
from email.message import EmailMessage

from dotenv import load_dotenv

load_dotenv()


def send_email(message: str, email_address: str, subject: str) -> None:
    host = os.getenv("SMTP_HOST")
    username = os.getenv("SMTP_USERNAME")
    password = os.getenv("SMTP_PASSWORD")
    sender = os.getenv("SMTP_FROM", username or "")
    port = int(os.getenv("SMTP_PORT", "587"))

    if not host or not sender:
        raise RuntimeError("SMTP_HOST and SMTP_FROM must be configured")

    email = EmailMessage()
    email["Subject"] = subject
    email["From"] = sender
    email["To"] = email_address
    email.set_content(message)
    context = ssl.create_default_context()

    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=15) as server:
            if username and password:
                server.login(username, password)
            server.send_message(email)
        return

    with smtplib.SMTP(host, port, timeout=15) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        if username and password:
            server.login(username, password)
        server.send_message(email)
