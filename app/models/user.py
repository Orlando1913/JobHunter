from sqlalchemy import Column, Integer, String
from app.database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, nullable=False)
    telegram_chat_id = Column(String, nullable=True)
    whatsapp_number = Column(String, nullable=True)
    whatsapp_address = Column(String(255), nullable=True)