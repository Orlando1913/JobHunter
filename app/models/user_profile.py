from sqlalchemy import Boolean, Column, Float, ForeignKey, Integer, JSON, String

from app.database import Base


class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    target_roles = Column(JSON, nullable=False, default=list)
    skills = Column(JSON, nullable=False, default=list)
    locations = Column(JSON, nullable=False, default=list)
    base_location = Column(String(100), nullable=True)
    seniority = Column(String, nullable=True)
    work_modes = Column(JSON, nullable=False, default=list)
    minimum_salary = Column(Float, nullable=True)
    notification_channels = Column(JSON, nullable=False, default=list)
    minimum_match_score = Column(Integer, nullable=False, default=50)
    onboarding_step = Column(String, nullable=False, default="target_roles")
