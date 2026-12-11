import asyncio
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request
from fastapi import BackgroundTasks, HTTPException
from twilio.request_validator import RequestValidator

from app import main
from app.database import Base
from app.main import twilio_whatsapp_webhook
from app.models.job import Job
from app.models.user import User
from app.models.user_profile import UserProfile
from app.services.twilio_webhook_service import validate_twilio_signature


class TwilioWebhookServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.session_factory = sessionmaker(bind=self.engine)
        self.public_url = "https://example.ngrok.app/webhooks/twilio/whatsapp"
        self.auth_token = "test-auth-token"
        self.account_sid = "AC123"

    def tearDown(self):
        self.engine.dispose()

    def _request(self, parameters, signature):
        body = urlencode(parameters).encode("utf-8")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/webhooks/twilio/whatsapp",
            "raw_path": b"/webhooks/twilio/whatsapp",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/x-www-form-urlencoded"),
                (b"x-twilio-signature", signature.encode("ascii")),
            ],
            "server": ("testserver", 8001),
            "client": ("127.0.0.1", 12345),
        }
        received = False

        async def receive():
            nonlocal received
            if received:
                return {"type": "http.disconnect"}
            received = True
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive)

    def _parameters(self, body):
        return {
            "AccountSid": self.account_sid,
            "From": "whatsapp:CO.1235929222433422",
            "WaId": "573226445832",
            "Body": body,
        }

    def _signature(self, parameters):
        return RequestValidator(self.auth_token).compute_signature(
            self.public_url,
            parameters,
        )

    def test_accepts_valid_twilio_signature(self):
        parameters = self._parameters("vincular")
        signature = self._signature(parameters)

        self.assertTrue(validate_twilio_signature(
            self.auth_token,
            self.public_url,
            parameters,
            signature,
        ))

    def test_rejects_invalid_twilio_signature(self):
        self.assertFalse(validate_twilio_signature(
            self.auth_token,
            self.public_url,
            {"WaId": "573226445832"},
            "invalid-signature",
        ))

    def test_signed_link_message_associates_twilio_address_with_phone(self):
        with self.session_factory() as db:
            user = User(
                email="candidate@example.com",
                whatsapp_number="+573226445832",
            )
            db.add(user)
            db.commit()
            user_id = user.id

        parameters = self._parameters("vincular")
        signature = self._signature(parameters)
        with (
            patch.dict("os.environ", {
                "TWILIO_AUTH_TOKEN": self.auth_token,
                "TWILIO_ACCOUNT_SID": self.account_sid,
                "TWILIO_WEBHOOK_PUBLIC_URL": self.public_url,
            }),
            patch("app.main.SessionLocal", self.session_factory),
        ):
            response = asyncio.run(twilio_whatsapp_webhook(
                self._request(parameters, signature),
                BackgroundTasks(),
            ))

        self.assertIn("WhatsApp vinculado", response.body.decode("utf-8"))
        with self.session_factory() as db:
            linked_user = db.query(User).filter_by(id=user_id).one()
            self.assertEqual(
                linked_user.whatsapp_address,
                "whatsapp:CO.1235929222433422",
            )

    def test_unknown_user_gets_account_creation_guidance(self):
        parameters = self._parameters("frighten-sky")
        signature = self._signature(parameters)
        with (
            patch.dict("os.environ", {
                "TWILIO_AUTH_TOKEN": self.auth_token,
                "TWILIO_ACCOUNT_SID": self.account_sid,
                "TWILIO_WEBHOOK_PUBLIC_URL": self.public_url,
            }),
            patch("app.main.SessionLocal", self.session_factory),
        ):
            response = asyncio.run(twilio_whatsapp_webhook(
                self._request(parameters, signature),
                BackgroundTasks(),
            ))

        self.assertIn("Crea tu perfil en la app", response.body.decode("utf-8"))
        with self.session_factory() as db:
            self.assertEqual(db.query(User).count(), 0)

    def test_incoming_message_answers_guided_profile_chat(self):
        with self.session_factory() as db:
            user = User(
                email="candidate@example.com",
                whatsapp_number="+573226445832",
            )
            db.add(user)
            db.commit()
            user_id = user.id

        parameters = self._parameters("Backend developer")
        signature = self._signature(parameters)
        with (
            patch.dict("os.environ", {
                "TWILIO_AUTH_TOKEN": self.auth_token,
                "TWILIO_ACCOUNT_SID": self.account_sid,
                "TWILIO_WEBHOOK_PUBLIC_URL": self.public_url,
            }),
            patch("app.main.SessionLocal", self.session_factory),
        ):
            response = asyncio.run(twilio_whatsapp_webhook(
                self._request(parameters, signature),
                BackgroundTasks(),
            ))

        self.assertIn("habilidades", response.body.decode("utf-8"))
        with self.session_factory() as db:
            profile = db.query(UserProfile).filter_by(user_id=user_id).one()
            linked_user = db.query(User).filter_by(id=user_id).one()
            self.assertEqual(profile.target_roles, ["Backend developer"])
            self.assertEqual(profile.onboarding_step, "skills")
            self.assertEqual(
                linked_user.whatsapp_address,
                "whatsapp:CO.1235929222433422",
            )

    def test_greetings_with_punctuation_receive_a_welcome_and_commands(self):
        with self.session_factory() as db:
            user = User(
                email="candidate@example.com",
                whatsapp_number="+573226445832",
            )
            db.add(user)
            db.flush()
            db.add(UserProfile(user_id=user.id, onboarding_step="complete"))
            db.commit()

        with (
            patch.dict("os.environ", {
                "TWILIO_AUTH_TOKEN": self.auth_token,
                "TWILIO_ACCOUNT_SID": self.account_sid,
                "TWILIO_WEBHOOK_PUBLIC_URL": self.public_url,
            }),
            patch("app.main.SessionLocal", self.session_factory),
        ):
            for greeting in ("hola", "¡Hola!", "Hola, buenos días."):
                with self.subTest(greeting=greeting):
                    parameters = self._parameters(greeting)
                    response = asyncio.run(twilio_whatsapp_webhook(
                        self._request(
                            parameters,
                            self._signature(parameters),
                        ),
                        BackgroundTasks(),
                    ))

                    reply = response.body.decode("utf-8")
                    self.assertIn("Hola, soy Jobhunter", reply)
                    self.assertIn("Tu perfil está completo", reply)
                    self.assertIn("buscar empleos", reply)

    def test_search_command_schedules_background_job_search(self):
        with self.session_factory() as db:
            user = User(
                email="candidate@example.com",
                whatsapp_number="+573226445832",
            )
            db.add(user)
            db.flush()
            db.add(UserProfile(
                user_id=user.id,
                target_roles=["Backend Developer"],
                skills=["Python"],
                locations=["Medellín"],
                seniority="Senior",
                work_modes=["remote"],
                notification_channels=["whatsapp"],
                onboarding_step="complete",
            ))
            db.commit()
            user_id = user.id

        parameters = self._parameters("buscar empleos")
        signature = self._signature(parameters)
        background_tasks = BackgroundTasks()
        with (
            patch.dict("os.environ", {
                "TWILIO_AUTH_TOKEN": self.auth_token,
                "TWILIO_ACCOUNT_SID": self.account_sid,
                "TWILIO_WEBHOOK_PUBLIC_URL": self.public_url,
            }),
            patch("app.main.SessionLocal", self.session_factory),
        ):
            response = asyncio.run(twilio_whatsapp_webhook(
                self._request(parameters, signature),
                background_tasks,
            ))

        self.assertIn("Estoy buscando ofertas", response.body.decode("utf-8"))
        self.assertEqual(len(background_tasks.tasks), 1)
        self.assertEqual(
            background_tasks.tasks[0].func,
            main._run_whatsapp_job_search,
        )
        self.assertEqual(background_tasks.tasks[0].args, (user_id,))

    def test_background_search_saves_offers_and_sends_digest(self):
        with self.session_factory() as db:
            user = User(
                email="candidate@example.com",
                whatsapp_number="+573226445832",
            )
            db.add(user)
            db.commit()
            user_id = user.id

        jobs = [{
            "title": "Backend Developer",
            "company": "Example",
            "location": "Remote",
            "url": "https://jobs.example/backend",
            "description": "Python APIs",
            "date_posted": "2026-12-11",
            "salary": "",
            "tags": ["Python"],
        }]
        with (
            patch("app.main.SessionLocal", self.session_factory),
            patch("app.main.fetch_jobs", return_value=jobs),
            patch("app.main.filter_jobs", return_value=jobs),
            patch(
                "app.main.send_user_job_digest",
                return_value={"status": "sent", "sent_jobs": 1},
            ) as send_digest,
        ):
            main._run_whatsapp_job_search(user_id)

        with self.session_factory() as db:
            self.assertEqual(db.query(Job).count(), 1)
        send_digest.assert_called_once_with(user_id, jobs)

    def test_invalid_signature_is_rejected(self):
        parameters = self._parameters("vincular")
        with (
            patch.dict("os.environ", {
                "TWILIO_AUTH_TOKEN": self.auth_token,
                "TWILIO_ACCOUNT_SID": self.account_sid,
                "TWILIO_WEBHOOK_PUBLIC_URL": self.public_url,
            }),
            patch("app.main.SessionLocal", self.session_factory),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(twilio_whatsapp_webhook(
                self._request(parameters, "invalid-signature"),
                BackgroundTasks(),
            ))

        self.assertEqual(raised.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
