import smtplib
import ssl
from email.message import EmailMessage

import httpx
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Notification


def send(engine: Engine, settings: Settings, key: str, subject: str, text: str) -> list[str]:
    if not settings.notification_enabled:
        return []
    channels = []
    if settings.smtp_host and settings.notification_from and settings.notification_to:
        channels.append("email")
    if settings.telegram_bot_token.get_secret_value() and settings.telegram_chat_id:
        channels.append("telegram")
    results = []
    for channel in channels:
        notification_key = f"{key}:{channel}"
        with Session(engine) as session, session.begin():
            existing = session.scalar(select(Notification).filter_by(key=notification_key))
            if existing is not None:
                continue
            record = Notification(key=notification_key, channel=channel, status="sending")
            session.add(record)
        status = "sent"
        try:
            if channel == "email":
                message = EmailMessage()
                message["Subject"], message["From"], message["To"] = (
                    subject,
                    settings.notification_from,
                    settings.notification_to,
                )
                message.set_content(text)
                with smtplib.SMTP_SSL(
                    settings.smtp_host,
                    settings.smtp_port,
                    timeout=30,
                    context=ssl.create_default_context(),
                ) as client:
                    if settings.smtp_username:
                        client.login(settings.smtp_username, settings.smtp_password.get_secret_value())
                    client.send_message(message)
            else:
                token = settings.telegram_bot_token.get_secret_value()
                with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
                    response = client.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        json={"chat_id": settings.telegram_chat_id, "text": text[:3900]},
                    )
                if response.status_code != 200 or not response.json().get("ok"):
                    status = "provider_error"
        except (ValueError, smtplib.SMTPException, OSError, httpx.HTTPError):
            status = "delivery_uncertain"
        with Session(engine) as session, session.begin():
            existing = session.scalar(select(Notification).filter_by(key=notification_key))
            if existing:
                existing.status = status
        results.append(f"{channel}: {status}")
    return results
