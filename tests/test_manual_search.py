from datetime import timedelta
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main
from app.database import Base
from app.models.auth_challenge import utc_now
from app.models.job import Job
from app.models.user import User
from app.models.user_profile import UserProfile
from app.models.user_session import UserSession
from app.services import auth_service


class ManualSearchTests(unittest.TestCase):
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
        self.access_token = "manual-search-test-token"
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

    def test_manual_search_requires_a_verified_session(self):
        with (
            patch.object(main, "fetch_jobs") as fetch_jobs,
            self.assertRaises(HTTPException) as captured,
        ):
            main.search_jobs(None)

        self.assertEqual(captured.exception.status_code, 401)
        fetch_jobs.assert_not_called()

    def test_manual_search_lists_and_sends_only_to_the_requesting_user(self):
        job = {
            "title": "Backend Developer",
            "company": "Example",
            "location": "Remote",
            "url": "https://jobs.example/backend",
            "description": "Python APIs",
            "date_posted": "2026-12-10",
            "salary": "",
            "tags": ["Python"],
        }
        digest_result = {
            "status": "sent",
            "matched_jobs": 1,
            "sent_jobs": 1,
            "sent_messages": 1,
            "pending_jobs": 0,
        }
        with (
            patch.object(main, "fetch_jobs", return_value=[job]),
            patch.object(main, "filter_jobs", return_value=[job]),
            patch.object(main, "notify_users") as notify_users,
            patch.object(
                main,
                "send_user_job_digest",
                return_value=digest_result,
            ) as send_digest,
        ):
            result = main.search_jobs(f"Bearer {self.access_token}")

        self.assertEqual(result["new_jobs_saved"], 1)
        self.assertEqual(result["whatsapp_digest"], digest_result)
        notify_users.assert_called_once_with(
            job,
            whatsapp_digest_user_id=self.user.id,
        )
        send_digest.assert_called_once_with(self.user.id, [job])
        self.assertEqual(self.db.query(Job).count(), 1)

    def test_include_all_returns_jobs_below_the_profile_threshold(self):
        self.db.add(UserProfile(
            user_id=self.user.id,
            target_roles=["Backend Developer"],
            skills=["Python"],
            minimum_match_score=90,
        ))
        self.db.add(Job(
            title="Customer Support Specialist",
            company="Example",
            location="Remote",
            url="https://jobs.example/support",
            description="Customer service role",
            tags=[],
        ))
        self.db.commit()

        recommended = main.get_recommended_jobs(
            self.user.id,
            authorization=f"Bearer {self.access_token}",
        )
        all_results = main.get_recommended_jobs(
            self.user.id,
            authorization=f"Bearer {self.access_token}",
            include_all=True,
        )

        self.assertEqual(recommended, [])
        self.assertEqual(len(all_results), 1)
        self.assertEqual(all_results[0]["match"]["score"], 0)

    def test_recommendations_order_by_affinity_then_distance(self):
        self.db.add(UserProfile(
            user_id=self.user.id,
            target_roles=["Backend Developer"],
            skills=["Python"],
            locations=[],
            base_location="Medellín",
            minimum_match_score=0,
        ))
        jobs = [
            Job(
                title="Backend Developer",
                company="Example",
                location=city,
                url=f"https://jobs.example/{city.casefold()}",
                description="Build Python services",
                tags=["Python"],
            )
            for city in ("Cali", "Bogotá", "Medellín")
        ]
        jobs.append(Job(
            title="Customer Support Specialist",
            company="Example",
            location="Medellín",
            url="https://jobs.example/support",
            description="Customer service",
            tags=[],
        ))
        self.db.add_all(jobs)
        self.db.commit()

        result = main.get_recommended_jobs(
            self.user.id,
            authorization=f"Bearer {self.access_token}",
            include_all=True,
        )

        self.assertEqual(result[0]["location"], "Medellín")
        self.assertEqual(result[1]["location"], "Bogotá")
        self.assertEqual(result[2]["location"], "Cali")
        self.assertEqual(result[3]["title"], "Customer Support Specialist")
        self.assertEqual(result[0]["match"]["distance_km"], 0.0)

    def test_manual_search_sends_previously_saved_unsent_results(self):
        job = {
            "title": "Backend Developer",
            "company": "Example",
            "location": "Remote",
            "url": "https://jobs.example/backend",
            "description": "Python APIs",
            "date_posted": "2026-12-10",
            "salary": "",
            "tags": ["Python"],
        }
        self.db.add(Job(**job))
        self.db.commit()
        with (
            patch.object(main, "fetch_jobs", return_value=[job]),
            patch.object(main, "filter_jobs", return_value=[job]),
            patch.object(main, "notify_users") as notify_users,
            patch.object(
                main,
                "send_user_job_digest",
                return_value={"status": "sent", "sent_jobs": 1},
            ) as send_digest,
        ):
            result = main.search_jobs(f"Bearer {self.access_token}")

        self.assertEqual(result["new_jobs_saved"], 0)
        self.assertEqual(result["filtered"], 1)
        notify_users.assert_not_called()
        send_digest.assert_called_once_with(self.user.id, [job])


if __name__ == "__main__":
    unittest.main()
