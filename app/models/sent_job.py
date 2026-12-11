from sqlalchemy import Column, Integer, String, UniqueConstraint
from app.database import Base


class SentJob(Base):
    __tablename__ = "sent_jobs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False)
    job_url = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint('user_id', 'job_url', name='uq_user_job'),
    )