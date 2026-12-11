from sqlalchemy import Column, DateTime, Integer, JSON, String, Text
from app.database import Base
from datetime import datetime, timezone

class Job(Base):
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String)
    company = Column(String)
    location = Column(String)
    url = Column(String, unique=True)
    description = Column(Text)
    date_posted = Column(String)
    salary = Column(String, nullable=True)
    tags = Column(JSON, nullable=False, default=list)
    published_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )