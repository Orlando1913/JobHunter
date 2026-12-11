import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from twilio.base.exceptions import TwilioRestException

from app import main


class AuthRouteTests(unittest.TestCase):
    def test_daily_twilio_limit_returns_clear_service_unavailable_for_otp_routes(self):
        routes = (
            (
                main.create_user,
                "request_registration_code",
                main.RegistrationInput(
                    email="candidate@example.com",
                    whatsapp_number="+573001234567",
                ),
            ),
            (
                main.request_whatsapp_code,
                "request_login_code",
                main.PhoneInput(phone_number="+573001234567"),
            ),
        )

        for route, service_name, payload in routes:
            with self.subTest(route=route.__name__):
                db = Mock()
                twilio_error = TwilioRestException(
                    status=429,
                    uri="/Messages",
                    msg="Account exceeded the 50 daily messages limit",
                    code=63038,
                )
                with (
                    patch.object(main, "SessionLocal", return_value=db),
                    patch.object(main, service_name, side_effect=twilio_error),
                    self.assertLogs(main.logger, level="WARNING") as captured,
                    self.assertRaises(HTTPException) as raised,
                ):
                    route(payload)

                self.assertEqual(raised.exception.status_code, 503)
                self.assertIn("límite diario", raised.exception.detail)
                self.assertIn("limit reached", captured.output[0])
                db.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
