from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.database import Base
from app.models.auth_challenge import utc_now


class PendingRegistration(Base):
    __tablename__ = "pending_registrations"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, nullable=False)
    whatsapp_number = Column(String(32), nullable=False, index=True)
    telegram_chat_id = Column(String, nullable=True)
    code_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utc_now)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    used_at = Column(DateTime, nullable=True)
