import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.job import Job
from app.scheduler.job_scheduler import run_job


class JobSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        self.job = {
            "title": "Backend Developer",
            "company": "Example",
            "location": "Remote",
            "url": "https://jobs.example/1",
            "description": "Python APIs",
            "tags": ["Python"],
        }

    def tearDown(self):
        self.engine.dispose()

    def test_existing_job_is_not_notified_again(self):
        with (
            patch("app.scheduler.job_scheduler.SessionLocal", self.session_factory),
            patch("app.scheduler.job_scheduler.fetch_jobs", return_value=[self.job]),
            patch(
                "app.scheduler.job_scheduler.filter_jobs",
                side_effect=lambda jobs: jobs,
            ),
            patch("app.scheduler.job_scheduler.notify_users") as notify,
        ):
            run_job()
            run_job()

        notify.assert_called_once_with(self.job)
        with self.session_factory() as db:
            self.assertEqual(db.query(Job).count(), 1)

    def test_empty_search_does_not_notify(self):
        with (
            patch("app.scheduler.job_scheduler.SessionLocal", self.session_factory),
            patch("app.scheduler.job_scheduler.fetch_jobs", return_value=[]),
            patch(
                "app.scheduler.job_scheduler.filter_jobs",
                side_effect=lambda jobs: jobs,
            ),
            patch("app.scheduler.job_scheduler.notify_users") as notify,
        ):
            run_job()

        notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
