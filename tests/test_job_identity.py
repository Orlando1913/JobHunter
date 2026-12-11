import unittest

from app.services.job_identity import canonicalize_job_url


class JobIdentityTests(unittest.TestCase):
    def test_removes_tracking_parameters_and_fragment(self):
        self.assertEqual(
            canonicalize_job_url(
                "HTTPS://Jobs.Example/role/?utm_source=mail&id=7#details"
            ),
            "https://jobs.example/role?id=7",
        )

    def test_preserves_non_http_relative_links(self):
        self.assertEqual(
            canonicalize_job_url("/empleos/backend"),
            "/empleos/backend",
        )


if __name__ == "__main__":
    unittest.main()
