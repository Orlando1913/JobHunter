from sqlalchemy import Column, DateTime, Integer, String

from app.database import Base
from app.models.auth_challenge import utc_now


class WhatsAppIdentity(Base):
    __tablename__ = "whatsapp_identities"

    id = Column(Integer, primary_key=True, index=True)
    phone_number = Column(String(32), nullable=False, unique=True, index=True)
    whatsapp_address = Column(String(255), nullable=False, unique=True)
    created_at = Column(DateTime, nullable=False, default=utc_now)

