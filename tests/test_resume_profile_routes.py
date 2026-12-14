import asyncio
from datetime import timedelta
from io import BytesIO
import unittest
from unittest.mock import patch

from docx import Document
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.datastructures import UploadFile

from app import main
from app.database import Base
from app.models.auth_challenge import utc_now
from app.models.user import User
from app.models.user_profile import UserProfile
from app.models.user_session import UserSession
from app.services import auth_service


class ResumeProfileRouteTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        self.db = self.session_factory()
        self.user = User(
            email="candidate@example.com",
            whatsapp_number="+573001234567",
        )
        self.db.add(self.user)
        self.db.flush()
        self.access_token = "test-session-token"
        self.db.add(UserSession(
            user_id=self.user.id,
            token_hash=auth_service._token_digest(self.access_token),
            created_at=utc_now(),
            expires_at=utc_now() + timedelta(days=1),
        ))
        self.db.commit()
        self.session_patch = patch.object(main, "SessionLocal", self.session_factory)
        self.session_patch.start()

    def tearDown(self):
        self.session_patch.stop()
        self.db.close()
        self.engine.dispose()

    def _docx_upload(self):
        document = Document()
        document.add_paragraph(
            "Desarrollador backend con Python, FastAPI y PostgreSQL en Medellín."
        )
        content = BytesIO()
        document.save(content)
        return UploadFile(
            filename="resume.docx",
            file=BytesIO(content.getvalue()),
        )

    def test_resume_extract_requires_authenticated_user(self):
        with self.assertRaises(HTTPException) as captured:
            asyncio.run(
                main.extract_user_resume(
                    self.user.id,
                    self._docx_upload(),
                    None,
                )
            )

        self.assertEqual(captured.exception.status_code, 401)

    def test_resume_extract_returns_local_profile_suggestions(self):
        result = asyncio.run(
            main.extract_user_resume(
                self.user.id,
                self._docx_upload(),
                f"Bearer {self.access_token}",
            )
        )

        self.assertIn("Python", result["suggestions"]["skills"])
        self.assertEqual(
            result["suggestions"]["target_roles"],
            ["Desarrollador backend"],
        )

    def test_applying_resume_suggestions_preserves_user_preferences(self):
        profile = UserProfile(
            user_id=self.user.id,
            base_location="Medellín",
            work_modes=["remote"],
            minimum_salary=1_200_000,
            notification_channels=["whatsapp"],
            minimum_match_score=75,
            onboarding_step="target_roles",
        )
        self.db.add(profile)
        self.db.commit()

        result = main.apply_resume_profile(
            self.user.id,
            main.ResumeProfileInput(
                target_roles=["Desarrollador backend"],
                skills=["Python", "FastAPI"],
                locations=["Medellín"],
                seniority="Senior",
            ),
            f"Bearer {self.access_token}",
        )

        self.assertEqual(
            result["profile"]["target_roles"],
            ["Desarrollador backend"],
        )
        self.assertEqual(result["profile"]["skills"], ["Python", "FastAPI"])
        self.assertEqual(result["profile"]["work_modes"], ["remote"])
        self.assertEqual(result["profile"]["minimum_salary"], 1_200_000)
        self.assertEqual(
            result["profile"]["notification_channels"],
            ["whatsapp"],
        )
        self.assertEqual(result["profile"]["minimum_match_score"], 75)
        self.assertEqual(result["profile"]["base_location"], "Medellín")
        self.assertEqual(result["profile"]["onboarding_step"], "work_modes")

    def test_profile_update_saves_a_supported_base_city(self):
        result = main.update_user_profile(
            self.user.id,
            main.ProfileInput(base_location="Bogotá, Colombia"),
            f"Bearer {self.access_token}",
        )

        self.assertEqual(result["base_location"], "Bogotá")

    def test_profile_update_without_base_city_preserves_existing_city(self):
        self.db.add(UserProfile(
            user_id=self.user.id,
            base_location="Medellín",
        ))
        self.db.commit()

        result = main.update_user_profile(
            self.user.id,
            main.ProfileInput(),
            f"Bearer {self.access_token}",
        )

        self.assertEqual(result["base_location"], "Medellín")


if __name__ == "__main__":
    unittest.main()
