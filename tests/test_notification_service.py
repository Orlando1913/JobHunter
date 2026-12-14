import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.sent_job import SentJob
from app.models.sent_job_channel import SentJobChannel
from app.models.user import User
from app.models.user_profile import UserProfile
from app.models.whatsapp_identity import WhatsAppIdentity
from app.services import notification_service


class NotificationServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        self.original_session_factory = notification_service.SessionLocal
        notification_service.SessionLocal = self.session_factory

        with self.session_factory() as db:
            user = User(email="candidate@example.com", telegram_chat_id="chat-1")
            db.add(user)
            db.flush()
            db.add(UserProfile(
                user_id=user.id,
                target_roles=["Backend Developer"],
                skills=["Python"],
                locations=[],
                seniority=None,
                work_modes=[],
                minimum_salary=None,
                notification_channels=["telegram"],
                minimum_match_score=50,
                onboarding_step="complete",
            ))
            db.commit()

        self.job = {
            "title": "Backend Developer",
            "company": "Example",
            "location": "Remote",
            "url": "https://jobs.example/1",
            "description": "Python APIs",
            "tags": ["Python"],
        }

    def tearDown(self):
        notification_service.SessionLocal = self.original_session_factory
        self.engine.dispose()

    def test_whatsapp_delivery_uses_linked_twilio_address(self):
        whatsapp_address = "whatsapp:CO.1235929222433422"
        with self.session_factory() as db:
            user = db.query(User).first()
            user.whatsapp_number = "+573226445832"
            user.whatsapp_address = whatsapp_address
            db.add(WhatsAppIdentity(
                phone_number=user.whatsapp_number,
                whatsapp_address=whatsapp_address,
            ))
            db.commit()
            db.refresh(user)

            with patch.object(notification_service, "send_whatsapp") as send:
                notification_service._deliver(
                    "whatsapp",
                    user,
                    "New job",
                    "Developer",
                    db,
                )

        send.assert_called_once_with("New job", whatsapp_address)

    def test_successful_delivery_is_not_repeated(self):
        with patch.object(
            notification_service,
            "send_telegram_message",
            return_value="message-1",
        ) as send_message:
            first = notification_service.notify_users(self.job)
            second = notification_service.notify_users(self.job)

        self.assertEqual(first["delivered"], 1)
        self.assertEqual(second["matched"], 0)
        send_message.assert_called_once()

        with self.session_factory() as db:
            self.assertEqual(db.query(SentJobChannel).count(), 1)
            self.assertEqual(db.query(SentJob).count(), 1)

    def test_whatsapp_digest_sends_all_matches_in_batches_without_duplicates(self):
        whatsapp_address = "whatsapp:CO.1235929222433422"
        with self.session_factory() as db:
            user = db.query(User).first()
            user.whatsapp_number = "+573001234567"
            db.add(WhatsAppIdentity(
                phone_number=user.whatsapp_number,
                whatsapp_address=whatsapp_address,
            ))
            db.commit()
            user_id = user.id

        jobs = [
            {
                **self.job,
                "url": f"https://jobs.example/{index}",
                "title": f"Backend Developer {index}",
            }
            for index in range(11)
        ]
        with self.session_factory() as db:
            db.add(SentJobChannel(
                user_id=user_id,
                job_url=jobs[0]["url"],
                channel="whatsapp",
            ))
            db.commit()
        with (
            patch.object(
                notification_service,
                "send_whatsapp_with_delivery_tracking",
            ) as send,
            patch.object(
                notification_service,
                "WHATSAPP_FROM",
                "whatsapp:+14155238886",
            ),
            patch.object(notification_service.time, "sleep") as sleep,
        ):
            first = notification_service.send_user_job_digest(user_id, jobs)
            second = notification_service.send_user_job_digest(user_id, jobs)

        self.assertEqual(first["status"], "sent")
        self.assertEqual(first["sent_jobs"], 11)
        self.assertEqual(first["sent_messages"], 3)
        self.assertEqual(second["status"], "no_new_jobs")
        self.assertEqual(send.call_count, 3)
        sleep.assert_called_with(
            notification_service.WHATSAPP_SANDBOX_MIN_INTERVAL_SECONDS
        )
        self.assertTrue(all(
            call.args[1] == whatsapp_address
            for call in send.call_args_list
        ))
        self.assertTrue(all(
            len(call.args[0]) <= notification_service.WHATSAPP_DIGEST_MAX_CHARACTERS
            for call in send.call_args_list
        ))

        with self.session_factory() as db:
            self.assertEqual(
                db.query(SentJobChannel).filter_by(
                    channel="whatsapp_digest"
                ).count(),
                11,
            )
            self.assertEqual(
                db.query(SentJobChannel).filter_by(channel="whatsapp").count(),
                11,
            )

    def test_whatsapp_digest_reports_partial_delivery(self):
        with self.session_factory() as db:
            user = db.query(User).first()
            user.whatsapp_number = "+573001234567"
            db.commit()
            user_id = user.id

        jobs = [
            {
                **self.job,
                "url": f"https://jobs.example/{index}",
                "title": f"Backend Developer {index}",
            }
            for index in range(6)
        ]
        with (
            patch.object(
                notification_service,
                "send_whatsapp_with_delivery_tracking",
                side_effect=[None, RuntimeError("Twilio unavailable")],
            ) as send,
            patch.object(notification_service.time, "sleep"),
            self.assertLogs(notification_service.logger, level="ERROR"),
        ):
            result = notification_service.send_user_job_digest(user_id, jobs)

        self.assertEqual(result["status"], "partial_failure")
        self.assertEqual(result["sent_jobs"], 5)
        self.assertEqual(result["pending_jobs"], 1)
        self.assertEqual(send.call_count, 2)

        with self.session_factory() as db:
            self.assertEqual(
                db.query(SentJobChannel).filter_by(
                    channel="whatsapp_digest"
                ).count(),
                5,
            )
            self.assertEqual(
                db.query(SentJobChannel).filter_by(channel="whatsapp").count(),
                5,
            )

    def test_whatsapp_digest_reports_missing_phone(self):
        with self.session_factory() as db:
            user_id = db.query(User).first().id
        with patch.object(
            notification_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            result = notification_service.send_user_job_digest(
                user_id,
                [self.job],
            )

        self.assertEqual(result["status"], "whatsapp_unavailable")
        self.assertEqual(result["pending_jobs"], 1)
        send.assert_not_called()

    def test_whatsapp_digest_includes_low_compatibility_new_jobs(self):
        with self.session_factory() as db:
            user = db.query(User).first()
            user.whatsapp_number = "+573001234567"
            db.commit()
            user_id = user.id

        unrelated_job = {
            "title": "Customer Support Specialist",
            "company": "Example",
            "location": "Remote",
            "url": "https://jobs.example/support",
            "description": "Customer service role",
            "tags": [],
        }
        with patch.object(
            notification_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            result = notification_service.send_user_job_digest(
                user_id,
                [unrelated_job],
            )

        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["sent_jobs"], 1)
        send.assert_called_once()

    def test_digest_orders_equal_matches_by_distance(self):
        with self.session_factory() as db:
            user = db.query(User).first()
            user.whatsapp_number = "+573001234567"
            profile = db.query(UserProfile).filter_by(user_id=user.id).first()
            profile.base_location = "Medellín"
            db.commit()
            user_id = user.id

        jobs = [
            {
                **self.job,
                "url": f"https://jobs.example/{city.casefold()}",
                "location": city,
            }
            for city in ("Bogotá", "Medellín")
        ]
        with patch.object(
            notification_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            notification_service.send_user_job_digest(user_id, jobs)

        message = send.call_args.args[0]
        self.assertLess(message.index("Medellín"), message.index("Bogotá"))

    def test_failed_channel_is_retried_without_repeating_successful_channel(self):
        with self.session_factory() as db:
            user = db.query(User).first()
            profile = db.query(UserProfile).filter_by(user_id=user.id).first()
            profile.notification_channels = ["telegram", "email"]
            db.commit()

        with (
            patch.object(
                notification_service,
                "send_telegram_message",
                return_value="message-1",
            ) as send_telegram,
            patch.object(
                notification_service,
                "send_email",
                side_effect=[RuntimeError("SMTP unavailable"), None],
            ) as send_email,
            self.assertLogs(notification_service.logger, level="ERROR"),
        ):
            first = notification_service.notify_users(self.job)
            second = notification_service.notify_users(self.job)

        self.assertEqual(first["delivered"], 1)
        self.assertEqual(first["failed"], 1)
        self.assertEqual(second["delivered"], 1)
        self.assertEqual(second["failed"], 0)
        send_telegram.assert_called_once()
        self.assertEqual(send_email.call_count, 2)

        with self.session_factory() as db:
            self.assertEqual(db.query(SentJobChannel).count(), 2)
            self.assertEqual(db.query(SentJob).count(), 1)


if __name__ == "__main__":
    unittest.main()
