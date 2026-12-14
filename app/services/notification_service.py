import logging
import re
import time
from typing import Any

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.notification_preference import NotificationPreference
from app.models.sent_job import SentJob
from app.models.sent_job_channel import SentJobChannel
from app.models.user import User
from app.models.user_profile import UserProfile
from app.services.email_service import send_email
from app.services.auth_service import whatsapp_recipient
from app.services.job_identity import canonicalize_job_url
from app.services.matching_service import match_sort_key, score_job
from app.services.telegram_service import send_telegram_message
from app.services.whatsapp_service import (
    WHATSAPP_FROM,
    send_whatsapp,
    send_whatsapp_with_delivery_tracking,
)

logger = logging.getLogger(__name__)
WHATSAPP_DIGEST_JOBS_PER_MESSAGE = 5
WHATSAPP_DIGEST_MAX_CHARACTERS = 1400
WHATSAPP_SANDBOX_MIN_INTERVAL_SECONDS = 3


def _whatsapp_min_interval() -> int:
    sender_digits = re.sub(r"\D", "", WHATSAPP_FROM or "")
    return (
        WHATSAPP_SANDBOX_MIN_INTERVAL_SECONDS
        if sender_digits == "14155238886"
        else 0
    )


def _legacy_keyword_match(job: dict[str, Any], preferences: list[NotificationPreference]) -> bool:
    tags = job.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    job_text = " ".join(
        str(value or "")
        for value in (
            job.get("title"),
            job.get("company"),
            job.get("location"),
            job.get("description"),
            " ".join(tags),
        )
    ).casefold()
    return any(pref.keyword.casefold() in job_text for pref in preferences)


def _message_for_job(job: dict[str, Any], score: dict[str, Any] | None) -> str:
    tags = job.get("tags") or []
    if isinstance(tags, str):
        tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
    message = f"""Nueva oferta de empleo

Cargo: {job.get('title', 'Sin título')}
Empresa: {job.get('company', 'Sin empresa')}
Ubicación: {job.get('location', 'No especificada')}
Publicado: {job.get('date_posted', 'No disponible')}
Habilidades: {', '.join(tags) or 'No especificadas'}
Enlace: {job.get('url', '')}
"""
    if score:
        message += f"\nCompatibilidad: {score['score']}%"
        if score["matched_skills"]:
            message += "\nHabilidades coincidentes: " + ", ".join(score["matched_skills"])
        if score.get("distance_km") is not None:
            message += (
                f"\nDistancia aproximada: {score['distance_km']:.1f} km "
                f"en línea recta desde {score['distance_from']}"
            )
    description = job.get("description")
    if description:
        message += f"\n\n{str(description)[:500]}"
    return message


def _digest_entry(index: int, item: dict[str, Any]) -> str:
    job = item["job"]
    match = item["match"]
    title = str(job.get("title") or "Oferta")[:120]
    company = str(job.get("company") or "Empresa no especificada")[:80]
    location = str(job.get("location") or "Ubicación no especificada")[:80]
    distance_km = match.get("distance_km")
    distance = (
        f" · ~{distance_km:.1f} km desde {match['distance_from']}"
        if distance_km is not None
        else ""
    )
    return (
        f"{index}. {title} — {company}\n"
        f"{location}{distance} · Compatibilidad: {match['score']}%\n"
        f"{job['url']}"
    )


def _whatsapp_digest_batches(
    jobs: list[dict[str, Any]],
) -> list[tuple[str, list[dict[str, Any]]]]:
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    reserved_header_characters = 64

    for item in jobs:
        candidate = current + [item]
        candidate_length = reserved_header_characters + sum(
            len(_digest_entry(index, batch_item)) + 2
            for index, batch_item in enumerate(candidate, start=1)
        )
        if current and (
            len(candidate) > WHATSAPP_DIGEST_JOBS_PER_MESSAGE
            or candidate_length > WHATSAPP_DIGEST_MAX_CHARACTERS
        ):
            batches.append(current)
            current = [item]
        else:
            current = candidate
    if current:
        batches.append(current)

    messages = []
    total_batches = len(batches)
    for batch_number, batch in enumerate(batches, start=1):
        first_job_index = sum(len(previous) for previous in batches[:batch_number - 1])
        entries = [
            _digest_entry(first_job_index + index, item)
            for index, item in enumerate(batch, start=1)
        ]
        body = (
            f"Jobhunter · Ofertas {batch_number}/{total_batches} "
            f"({len(jobs)} en total)\n\n"
            + "\n\n".join(entries)
        )
        if len(body) > WHATSAPP_DIGEST_MAX_CHARACTERS:
            raise ValueError("A WhatsApp job digest message exceeds its size limit")
        messages.append((body, batch))
    return messages


def send_user_job_digest(
    user_id: int,
    jobs: list[dict[str, Any]],
) -> dict[str, Any]:
    db: Session = SessionLocal()
    try:
        user = db.query(User).filter_by(id=user_id).first()
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        if not user or not profile:
            return {
                "status": "profile_missing",
                "matched_jobs": 0,
                "sent_jobs": 0,
                "sent_messages": 0,
                "pending_jobs": 0,
            }

        matched_jobs = []
        for job in jobs:
            job_url = canonicalize_job_url(str(job.get("url") or ""))
            if not job_url:
                continue
            job["url"] = job_url
            match = score_job(job, profile)
            was_sent = db.query(SentJobChannel).filter_by(
                user_id=user_id,
                job_url=job_url,
                channel="whatsapp_digest",
            ).first()
            if not was_sent:
                matched_jobs.append({"job": job, "match": match})

        matched_jobs.sort(key=lambda item: match_sort_key(item["match"]))
        if not matched_jobs:
            return {
                "status": "no_new_jobs",
                "matched_jobs": 0,
                "sent_jobs": 0,
                "sent_messages": 0,
                "pending_jobs": 0,
            }

        if not user.whatsapp_number:
            return {
                "status": "whatsapp_unavailable",
                "matched_jobs": len(matched_jobs),
                "sent_jobs": 0,
                "sent_messages": 0,
                "pending_jobs": len(matched_jobs),
            }
        phone_number = whatsapp_recipient(db, user.whatsapp_number)

        batches = _whatsapp_digest_batches(matched_jobs)
        sent_jobs = 0
        sent_messages = 0
        min_interval = _whatsapp_min_interval()
        for batch_number, (message, batch) in enumerate(batches, start=1):
            try:
                if batch_number > 1 and min_interval:
                    time.sleep(min_interval)
                send_whatsapp_with_delivery_tracking(message, phone_number)
            except Exception as exc:
                logger.exception(
                    "WhatsApp job digest failed for user %s at batch %s (%s)",
                    user_id,
                    batch_number,
                    type(exc).__name__,
                )
                db.rollback()
                return {
                    "status": "partial_failure" if sent_messages else "failed",
                    "matched_jobs": len(matched_jobs),
                    "sent_jobs": sent_jobs,
                    "sent_messages": sent_messages,
                    "pending_jobs": len(matched_jobs) - sent_jobs,
                }

            for item in batch:
                db.add(SentJobChannel(
                    user_id=user_id,
                    job_url=item["job"]["url"],
                    channel="whatsapp_digest",
                ))
                already_notified = db.query(SentJobChannel).filter_by(
                    user_id=user_id,
                    job_url=item["job"]["url"],
                    channel="whatsapp",
                ).first()
                if not already_notified:
                    db.add(SentJobChannel(
                        user_id=user_id,
                        job_url=item["job"]["url"],
                        channel="whatsapp",
                    ))
            db.commit()
            sent_jobs += len(batch)
            sent_messages += 1

        return {
            "status": "sent",
            "matched_jobs": len(matched_jobs),
            "sent_jobs": sent_jobs,
            "sent_messages": sent_messages,
            "pending_jobs": 0,
        }
    finally:
        db.close()


def _deliver(
    channel: str,
    user: User,
    message: str,
    title: str,
    db: Session,
) -> None:
    if channel == "telegram":
        if not user.telegram_chat_id:
            raise RuntimeError("Telegram chat ID is not configured for this user")
        send_telegram_message(message, user.telegram_chat_id)
        return
    if channel == "whatsapp":
        if not user.whatsapp_number:
            raise RuntimeError("WhatsApp number is not configured for this user")
        send_whatsapp(
            message,
            whatsapp_recipient(db, user.whatsapp_number),
        )
        return
    if channel == "email":
        if not user.email:
            raise RuntimeError("Email address is not configured for this user")
        send_email(message, user.email, f"Nuevo empleo: {title}")
        return
    raise RuntimeError(f"Unsupported notification channel: {channel}")


def notify_users(
    job: dict[str, Any],
    *,
    whatsapp_digest_user_id: int | None = None,
) -> dict[str, int]:
    job_url = str(job.get("url") or "").strip()
    if not job_url:
        logger.warning("Skipping a job without a URL")
        return {"matched": 0, "delivered": 0, "failed": 0}

    db: Session = SessionLocal()
    matched_count = 0
    delivered_count = 0
    failed_count = 0

    try:
        users = db.query(User).all()
        for user in users:
            profile = db.query(UserProfile).filter_by(user_id=user.id).first()
            preferences = db.query(NotificationPreference).filter_by(
                user_id=user.id
            ).all()

            match_details = None
            if profile:
                match_details = score_job(job, profile)
                if match_details["score"] < profile.minimum_match_score:
                    continue
                channels = list(profile.notification_channels or [])
            else:
                if not preferences or not _legacy_keyword_match(job, preferences):
                    continue
                channels = []
                if user.telegram_chat_id:
                    channels.append("telegram")
                if user.whatsapp_number:
                    channels.append("whatsapp")

            channels = list(dict.fromkeys(channels))
            if not channels:
                continue
            delivery_channels = channels
            if (
                profile
                and user.id == whatsapp_digest_user_id
                and "whatsapp" in channels
            ):
                delivery_channels = [
                    channel for channel in channels
                    if channel != "whatsapp"
                ]

            already_complete = db.query(SentJob).filter_by(
                user_id=user.id,
                job_url=job_url,
            ).first()
            if already_complete:
                continue

            matched_count += 1
            message = _message_for_job(job, match_details)

            for channel in delivery_channels:
                delivered = db.query(SentJobChannel).filter_by(
                    user_id=user.id,
                    job_url=job_url,
                    channel=channel,
                ).first()
                if delivered:
                    continue

                try:
                    _deliver(
                        channel,
                        user,
                        message,
                        str(job.get("title") or "Oferta"),
                        db,
                    )
                    db.add(SentJobChannel(
                        user_id=user.id,
                        job_url=job_url,
                        channel=channel,
                    ))
                    db.commit()
                    delivered_count += 1
                except Exception as exc:
                    db.rollback()
                    failed_count += 1
                    logger.exception(
                        "Delivery failed for user %s via %s (%s)",
                        user.id,
                        channel,
                        type(exc).__name__,
                    )

            delivered_channels = {
                row.channel
                for row in db.query(SentJobChannel).filter_by(
                    user_id=user.id,
                    job_url=job_url,
                ).all()
            }
            if set(channels).issubset(delivered_channels):
                db.add(SentJob(user_id=user.id, job_url=job_url))
                db.commit()

        return {
            "matched": matched_count,
            "delivered": delivered_count,
            "failed": failed_count,
        }
    finally:
        db.close()
