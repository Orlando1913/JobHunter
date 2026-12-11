import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from app.models.auth_challenge import AuthChallenge, utc_now
from app.models.pending_registration import PendingRegistration
from app.models.user import User
from app.models.user_session import UserSession
from app.models.whatsapp_identity import WhatsAppIdentity
from app.services.whatsapp_service import send_whatsapp_with_delivery_tracking

load_dotenv()

logger = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=10)
SESSION_TTL = timedelta(days=7)
REQUEST_COOLDOWN = timedelta(seconds=60)
MAX_CODE_REQUESTS_PER_HOUR = 5
MAX_CODE_ATTEMPTS = 5


def _read_otp_rate_limit_enabled() -> bool:
    value = os.getenv("OTP_RATE_LIMIT_ENABLED", "true").strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise RuntimeError(
        "OTP_RATE_LIMIT_ENABLED must be true/false, 1/0, yes/no, or on/off"
    )


OTP_RATE_LIMIT_ENABLED = _read_otp_rate_limit_enabled()
if not OTP_RATE_LIMIT_ENABLED:
    logger.warning(
        "OTP rate limits are disabled; use only for local testing."
    )


def normalize_phone(phone_number: str) -> str:
    digits = re.sub(r"\D", "", phone_number or "")
    if not 8 <= len(digits) <= 15:
        raise ValueError("Enter a phone number with country code")
    return f"+{digits}"


def _secret_key() -> bytes:
    secret = os.getenv("OTP_SECRET") or os.getenv("TWILIO_AUTH_TOKEN")
    if not secret:
        raise RuntimeError("Configure OTP_SECRET or TWILIO_AUTH_TOKEN")
    return secret.encode("utf-8")


def _code_digest(code: str) -> str:
    return hmac.new(_secret_key(), code.encode("ascii"), hashlib.sha256).hexdigest()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _masked_phone_number(phone_number: str) -> str:
    digits = re.sub(r"\D", "", phone_number)
    return f"***{digits[-4:]}" if digits else "***"


def _users_for_phone(db: Session, phone_number: str) -> list[User]:
    normalized = normalize_phone(phone_number)
    matches = []
    for user in db.query(User).filter(User.whatsapp_number.is_not(None)).all():
        try:
            if normalize_phone(user.whatsapp_number) == normalized:
                matches.append(user)
        except ValueError:
            continue
    return matches


def get_unique_user_for_phone(db: Session, phone_number: str) -> User | None:
    users = _users_for_phone(db, phone_number)
    return users[0] if len(users) == 1 else None


def get_whatsapp_address(db: Session, phone_number: str) -> str | None:
    normalized_phone = normalize_phone(phone_number)
    identity = db.query(WhatsAppIdentity).filter_by(
        phone_number=normalized_phone
    ).first()
    return identity.whatsapp_address if identity else None


def associate_whatsapp_identity(
    db: Session,
    phone_number: str,
    whatsapp_address: str,
) -> bool:
    normalized_phone = normalize_phone(phone_number)
    address = whatsapp_address.strip()
    if (
        not address.startswith("whatsapp:")
        or len(address) > 255
        or any(character.isspace() for character in address)
    ):
        raise ValueError("Invalid Twilio WhatsApp address")

    address_owner = db.query(WhatsAppIdentity).filter_by(
        whatsapp_address=address
    ).first()
    if address_owner and address_owner.phone_number != normalized_phone:
        logger.warning(
            "WhatsApp identity not linked: reason=address_already_associated phone=%s",
            _masked_phone_number(normalized_phone),
        )
        return False

    identity = db.query(WhatsAppIdentity).filter_by(
        phone_number=normalized_phone
    ).first()
    if identity:
        identity.whatsapp_address = address
    else:
        db.add(WhatsAppIdentity(
            phone_number=normalized_phone,
            whatsapp_address=address,
        ))

    for user in _users_for_phone(db, normalized_phone):
        user.whatsapp_address = address
    db.commit()
    logger.info(
        "WhatsApp identity linked to phone=%s",
        _masked_phone_number(normalized_phone),
    )
    return True


def whatsapp_recipient(db: Session, phone_number: str) -> str:
    return get_whatsapp_address(db, phone_number) or normalize_phone(phone_number)


def request_login_code(db: Session, phone_number: str) -> bool:
    users = _users_for_phone(db, phone_number)
    if len(users) != 1:
        logger.warning(
            "WhatsApp OTP not sent: reason=no_unique_account recipient=%s",
            _masked_phone_number(phone_number),
        )
        return False

    user = users[0]
    now = utc_now()
    if OTP_RATE_LIMIT_ENABLED:
        recent_challenges = db.query(AuthChallenge).filter(
            AuthChallenge.user_id == user.id,
            AuthChallenge.created_at >= now - timedelta(hours=1),
        ).order_by(AuthChallenge.created_at.desc()).all()
        if len(recent_challenges) >= MAX_CODE_REQUESTS_PER_HOUR:
            logger.warning(
                "WhatsApp OTP not sent: reason=hourly_limit recipient=%s",
                _masked_phone_number(phone_number),
            )
            return False
        if (
            recent_challenges
            and now - recent_challenges[0].created_at < REQUEST_COOLDOWN
        ):
            logger.warning(
                "WhatsApp OTP not sent: reason=request_cooldown recipient=%s",
                _masked_phone_number(phone_number),
            )
            return False

    code = f"{secrets.randbelow(1_000_000):06d}"
    db.query(AuthChallenge).filter(
        AuthChallenge.user_id == user.id,
        AuthChallenge.used_at.is_(None),
    ).update(
        {AuthChallenge.used_at: now},
        synchronize_session=False,
    )
    challenge = AuthChallenge(
        user_id=user.id,
        code_hash=_code_digest(code),
        created_at=now,
        expires_at=now + CODE_TTL,
    )
    db.add(challenge)
    db.commit()

    try:
        if not user.whatsapp_number:
            raise RuntimeError("WhatsApp number is not configured for this user")
        send_whatsapp_with_delivery_tracking(
            f"Tu código de acceso a Jobhunter es {code}. "
            "Vence en 10 minutos. No lo compartas.",
            whatsapp_recipient(db, user.whatsapp_number),
        )
    except Exception:
        challenge.used_at = utc_now()
        db.commit()
        raise
    return True


def request_registration_code(
    db: Session,
    email: str,
    phone_number: str,
    telegram_chat_id: str | None = None,
) -> bool:
    normalized_phone = normalize_phone(phone_number)
    users = _users_for_phone(db, normalized_phone)
    if len(users) == 1:
        return request_login_code(db, normalized_phone)
    if users or db.query(User).filter(User.email.ilike(email)).first():
        return False

    now = utc_now()
    if OTP_RATE_LIMIT_ENABLED:
        recent = db.query(PendingRegistration).filter(
            PendingRegistration.whatsapp_number == normalized_phone,
            PendingRegistration.created_at >= now - timedelta(hours=1),
        ).order_by(PendingRegistration.created_at.desc()).all()
        if len(recent) >= MAX_CODE_REQUESTS_PER_HOUR:
            return False
        if recent and now - recent[0].created_at < REQUEST_COOLDOWN:
            return False

    code = f"{secrets.randbelow(1_000_000):06d}"
    db.query(PendingRegistration).filter(
        PendingRegistration.whatsapp_number == normalized_phone,
        PendingRegistration.used_at.is_(None),
    ).update(
        {PendingRegistration.used_at: now},
        synchronize_session=False,
    )
    pending = PendingRegistration(
        email=email.strip().casefold(),
        whatsapp_number=normalized_phone,
        telegram_chat_id=telegram_chat_id,
        code_hash=_code_digest(code),
        created_at=now,
        expires_at=now + CODE_TTL,
    )
    db.add(pending)
    db.commit()

    try:
        send_whatsapp_with_delivery_tracking(
            f"Tu código para crear tu cuenta de Jobhunter es {code}. "
            "Vence en 10 minutos. No lo compartas.",
            whatsapp_recipient(db, normalized_phone),
        )
    except Exception:
        pending.used_at = utc_now()
        db.commit()
        raise
    return True


def verify_login_code(
    db: Session,
    phone_number: str,
    code: str,
) -> tuple[User, str] | None:
    users = _users_for_phone(db, phone_number)
    now = utc_now()
    if len(users) > 1:
        return None

    registration = False
    if users:
        user = users[0]
        challenge = db.query(AuthChallenge).filter(
            AuthChallenge.user_id == user.id,
            AuthChallenge.used_at.is_(None),
            AuthChallenge.expires_at > now,
            AuthChallenge.attempts < MAX_CODE_ATTEMPTS,
        ).order_by(AuthChallenge.created_at.desc()).first()
    else:
        normalized_phone = normalize_phone(phone_number)
        challenge = db.query(PendingRegistration).filter(
            PendingRegistration.whatsapp_number == normalized_phone,
            PendingRegistration.used_at.is_(None),
            PendingRegistration.expires_at > now,
            PendingRegistration.attempts < MAX_CODE_ATTEMPTS,
        ).order_by(PendingRegistration.created_at.desc()).first()
        registration = True

    if not challenge:
        return None

    if not hmac.compare_digest(challenge.code_hash, _code_digest(code)):
        challenge.attempts += 1
        if challenge.attempts >= MAX_CODE_ATTEMPTS:
            challenge.used_at = now
        db.commit()
        return None

    if registration:
        email_exists = db.query(User).filter(
            User.email.ilike(challenge.email)
        ).first()
        if email_exists:
            challenge.used_at = now
            db.commit()
            return None
        user = User(
            email=challenge.email,
            whatsapp_number=challenge.whatsapp_number,
            telegram_chat_id=challenge.telegram_chat_id,
            whatsapp_address=get_whatsapp_address(
                db,
                challenge.whatsapp_number,
            ),
        )
        db.add(user)
        db.flush()

    challenge.used_at = now
    token = secrets.token_urlsafe(32)
    db.add(UserSession(
        user_id=user.id,
        token_hash=_token_digest(token),
        created_at=now,
        expires_at=now + SESSION_TTL,
    ))
    db.commit()
    return user, token


def authenticate_token(db: Session, token: str) -> User | None:
    if not token:
        return None
    now = utc_now()
    session = db.query(UserSession).filter(
        UserSession.token_hash == _token_digest(token),
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > now,
    ).first()
    if not session:
        return None
    return db.query(User).filter(User.id == session.user_id).first()


def revoke_token(db: Session, token: str) -> None:
    if not token:
        return
    session = db.query(UserSession).filter_by(
        token_hash=_token_digest(token),
        revoked_at=None,
    ).first()
    if session:
        session.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
