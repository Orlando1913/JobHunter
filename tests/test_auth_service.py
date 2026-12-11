import re
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.auth_challenge import AuthChallenge
from app.models.pending_registration import PendingRegistration
from app.models.user import User
from app.models.user_session import UserSession
from app.services import auth_service


class AuthServiceTests(unittest.TestCase):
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
        self.db.commit()
        self.db.refresh(self.user)
        self.secret_patch = patch.dict(
            "os.environ",
            {"OTP_SECRET": "test-only-secret"},
        )
        self.secret_patch.start()
        self.rate_limit_patch = patch.object(
            auth_service,
            "OTP_RATE_LIMIT_ENABLED",
            True,
        )
        self.rate_limit_patch.start()

    def tearDown(self):
        self.rate_limit_patch.stop()
        self.secret_patch.stop()
        self.db.close()
        self.engine.dispose()

    def test_unknown_phone_does_not_send_code(self):
        with patch.object(
            auth_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            requested = auth_service.request_login_code(
                self.db,
                "+573009999999",
            )

        self.assertFalse(requested)
        send.assert_not_called()

    def test_hourly_limit_is_logged_and_does_not_send_another_code(self):
        now = auth_service.utc_now()
        self.db.add_all([
            AuthChallenge(
                user_id=self.user.id,
                code_hash="0" * 64,
                created_at=now,
                expires_at=now + auth_service.CODE_TTL,
            )
            for _ in range(auth_service.MAX_CODE_REQUESTS_PER_HOUR)
        ])
        self.db.commit()

        with (
            patch.object(
                auth_service,
                "send_whatsapp_with_delivery_tracking",
            ) as send,
            self.assertLogs(auth_service.logger, level="WARNING") as captured,
        ):
            requested = auth_service.request_login_code(
                self.db,
                self.user.whatsapp_number,
            )

        self.assertFalse(requested)
        send.assert_not_called()
        self.assertIn("reason=hourly_limit", captured.output[0])
        self.assertNotIn(self.user.whatsapp_number, captured.output[0])

    def test_disabled_rate_limits_allow_login_code_requests(self):
        now = auth_service.utc_now()
        self.db.add_all([
            AuthChallenge(
                user_id=self.user.id,
                code_hash="0" * 64,
                created_at=now,
                expires_at=now + auth_service.CODE_TTL,
            )
            for _ in range(auth_service.MAX_CODE_REQUESTS_PER_HOUR)
        ])
        self.db.commit()

        with (
            patch.object(auth_service, "OTP_RATE_LIMIT_ENABLED", False),
            patch.object(
                auth_service,
                "send_whatsapp_with_delivery_tracking",
            ) as send,
        ):
            requested = auth_service.request_login_code(
                self.db,
                self.user.whatsapp_number,
            )

        self.assertTrue(requested)
        send.assert_called_once()

    def test_disabled_rate_limits_allow_registration_code_requests(self):
        phone_number = "+573009876543"
        now = auth_service.utc_now()
        self.db.add_all([
            PendingRegistration(
                email="new-candidate@example.com",
                whatsapp_number=phone_number,
                code_hash="0" * 64,
                created_at=now,
                expires_at=now + auth_service.CODE_TTL,
            )
            for _ in range(auth_service.MAX_CODE_REQUESTS_PER_HOUR)
        ])
        self.db.commit()

        with (
            patch.object(auth_service, "OTP_RATE_LIMIT_ENABLED", False),
            patch.object(
                auth_service,
                "send_whatsapp_with_delivery_tracking",
            ) as send,
        ):
            requested = auth_service.request_registration_code(
                self.db,
                "new-candidate@example.com",
                phone_number,
            )

        self.assertTrue(requested)
        send.assert_called_once()

    def test_existing_user_otp_uses_linked_twilio_address(self):
        whatsapp_address = "whatsapp:CO.1235929222433422"
        self.assertTrue(auth_service.associate_whatsapp_identity(
            self.db,
            self.user.whatsapp_number,
            whatsapp_address,
        ))

        with patch.object(
            auth_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            requested = auth_service.request_login_code(
                self.db,
                self.user.whatsapp_number,
            )

        self.assertTrue(requested)
        self.assertEqual(send.call_args.args[1], whatsapp_address)

    def test_registration_creates_account_only_after_code_verification(self):
        phone_number = "+573009876543"
        with patch.object(
            auth_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            requested = auth_service.request_registration_code(
                self.db,
                "new-candidate@example.com",
                phone_number,
            )

        self.assertTrue(requested)
        self.assertIsNone(
            self.db.query(User).filter_by(
                email="new-candidate@example.com"
            ).first()
        )
        code = re.search(r"\b\d{6}\b", send.call_args.args[0]).group()
        result = auth_service.verify_login_code(self.db, phone_number, code)

        self.assertIsNotNone(result)
        user, token = result
        self.assertEqual(user.email, "new-candidate@example.com")
        self.assertEqual(user.whatsapp_number, phone_number)
        self.assertIsNotNone(auth_service.authenticate_token(self.db, token))

    def test_registration_uses_existing_twilio_identity(self):
        phone_number = "+573009876543"
        whatsapp_address = "whatsapp:CO.987654321"
        auth_service.associate_whatsapp_identity(
            self.db,
            phone_number,
            whatsapp_address,
        )

        with patch.object(
            auth_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            auth_service.request_registration_code(
                self.db,
                "linked-candidate@example.com",
                phone_number,
            )

        self.assertEqual(send.call_args.args[1], whatsapp_address)
        code = re.search(r"\b\d{6}\b", send.call_args.args[0]).group()
        result = auth_service.verify_login_code(self.db, phone_number, code)

        self.assertIsNotNone(result)
        user, _ = result
        self.assertEqual(user.whatsapp_address, whatsapp_address)

    def test_code_verification_creates_revocable_session(self):
        with patch.object(
            auth_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            requested = auth_service.request_login_code(
                self.db,
                "whatsapp:+57 300 123 4567",
            )

        self.assertTrue(requested)
        message = send.call_args.args[0]
        code = re.search(r"\b\d{6}\b", message).group()
        authenticated = auth_service.verify_login_code(
            self.db,
            "+573001234567",
            code,
        )
        self.assertIsNotNone(authenticated)
        user, token = authenticated
        self.assertEqual(user.id, self.user.id)
        self.assertEqual(auth_service.authenticate_token(self.db, token).id, user.id)

        auth_service.revoke_token(self.db, token)

        self.assertIsNone(auth_service.authenticate_token(self.db, token))
        self.assertEqual(self.db.query(UserSession).count(), 1)

    def test_invalid_code_attempts_are_limited(self):
        with patch.object(
            auth_service,
            "send_whatsapp_with_delivery_tracking",
        ) as send:
            auth_service.request_login_code(self.db, self.user.whatsapp_number)
        code = re.search(r"\b\d{6}\b", send.call_args.args[0]).group()
        wrong_code = "000000" if code != "000000" else "000001"

        for _ in range(auth_service.MAX_CODE_ATTEMPTS):
            self.assertIsNone(auth_service.verify_login_code(
                self.db,
                self.user.whatsapp_number,
                wrong_code,
            ))

        challenge = self.db.query(AuthChallenge).first()
        self.assertEqual(challenge.attempts, auth_service.MAX_CODE_ATTEMPTS)
        self.assertIsNotNone(challenge.used_at)


if __name__ == "__main__":
    unittest.main()
