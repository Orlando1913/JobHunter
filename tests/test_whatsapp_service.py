import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.services import whatsapp_service


class WhatsAppServiceTests(unittest.TestCase):
    def test_send_logs_sid_and_masks_recipient_without_logging_message(self):
        response = SimpleNamespace(sid="SMabcdef12345", status="queued")
        with (
            patch.object(whatsapp_service, "ACCOUNT_SID", "AC-test"),
            patch.object(whatsapp_service, "AUTH_TOKEN", "secret-test"),
            patch.object(whatsapp_service, "WHATSAPP_FROM", "+14155238886"),
            patch.object(whatsapp_service, "Client") as client,
            patch.object(whatsapp_service.threading, "Thread") as thread,
            self.assertLogs(whatsapp_service.logger, level="INFO") as captured,
        ):
            client.return_value.messages.create.return_value = response
            sid = whatsapp_service.send_whatsapp_with_delivery_tracking(
                "Your OTP is 987654",
                "+573226445832",
            )

        self.assertEqual(sid, "SMabcdef12345")
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()
        logs = "\n".join(captured.output)
        self.assertIn("SMabcdef12345", logs)
        self.assertIn("status=queued", logs)
        self.assertIn("***5832", logs)
        self.assertNotIn("+573226445832", logs)
        self.assertNotIn("987654", logs)

    def test_delivery_monitor_logs_twilio_failure_code(self):
        with (
            patch.object(whatsapp_service, "ACCOUNT_SID", "AC-test"),
            patch.object(whatsapp_service, "AUTH_TOKEN", "secret-test"),
            patch.object(whatsapp_service, "Client") as client,
            patch.object(whatsapp_service.time, "sleep"),
            self.assertLogs(whatsapp_service.logger, level="ERROR") as captured,
        ):
            client.return_value.messages.return_value.fetch.side_effect = [
                SimpleNamespace(status="queued", error_code=None),
                SimpleNamespace(status="failed", error_code=63015),
            ]
            whatsapp_service._monitor_delivery(
                "SM1234567890",
                "+573226445832",
            )

        logs = "\n".join(captured.output)
        self.assertIn("63015", logs)
        self.assertIn("status=failed", logs)
        self.assertNotIn("+573226445832", logs)


if __name__ == "__main__":
    unittest.main()
