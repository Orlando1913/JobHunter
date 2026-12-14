from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = "sqlite:///./jobs.db"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


def ensure_sqlite_schema() -> None:
    """Apply lightweight schema updates for local SQLite databases."""
    if not DATABASE_URL.startswith("sqlite"):
        return

    with engine.begin() as conn:
        columns_result = conn.execute(text("PRAGMA table_info(jobs)"))
        existing_columns = {row[1] for row in columns_result}

        if "description" not in existing_columns:
            conn.execute(text("ALTER TABLE jobs ADD COLUMN description TEXT"))

        if "date_posted" not in existing_columns:
            conn.execute(text("ALTER TABLE jobs ADD COLUMN date_posted VARCHAR"))

        if "salary" not in existing_columns:
            conn.execute(text("ALTER TABLE jobs ADD COLUMN salary VARCHAR"))

        if "tags" not in existing_columns:
            conn.execute(text("ALTER TABLE jobs ADD COLUMN tags JSON NOT NULL DEFAULT '[]'"))

        user_columns = conn.execute(text("PRAGMA table_info(users)"))
        existing_user_columns = {row[1] for row in user_columns}
        if "whatsapp_address" not in existing_user_columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN whatsapp_address VARCHAR(255)"))

        profile_columns = conn.execute(text("PRAGMA table_info(user_profiles)"))
        existing_profile_columns = {row[1] for row in profile_columns}
        if "base_location" not in existing_profile_columns:
            conn.execute(
                text("ALTER TABLE user_profiles ADD COLUMN base_location VARCHAR(100)")
            )
