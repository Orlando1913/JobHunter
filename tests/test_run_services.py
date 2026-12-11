import unittest

from scripts.run_services import (
    build_webhook_url,
    normalize_ngrok_domain,
)


class RunServicesTests(unittest.TestCase):
    def test_normalizes_ngrok_assigned_hostname(self):
        self.assertEqual(
            normalize_ngrok_domain("https://jobs.example.ngrok.app/"),
            "jobs.example.ngrok.app",
        )

    def test_builds_exact_twilio_webhook_url(self):
        self.assertEqual(
            build_webhook_url("https://jobs.example.ngrok.app/"),
            "https://jobs.example.ngrok.app/webhooks/twilio/whatsapp",
        )

    def test_rejects_ngrok_domain_with_path(self):
        with self.assertRaisesRegex(RuntimeError, "solo el hostname"):
            normalize_ngrok_domain("jobs.example.ngrok.app/webhooks")
