import unittest

from app.services.filter_service import filter_jobs


class FilterServiceTests(unittest.TestCase):
    def test_includes_technical_support_role_from_job_boards(self):
        jobs = [
            {
                "title": "Técnico en soporte",
                "company": "Empresa",
                "location": "Bogotá",
                "tags": [],
            }
        ]

        self.assertEqual(filter_jobs(jobs), jobs)

    def test_does_not_include_remote_non_technology_roles(self):
        jobs = [
            {
                "title": "Asesor comercial",
                "company": "Empresa",
                "location": "Remote",
                "tags": ["Junior"],
            }
        ]

        self.assertEqual(filter_jobs(jobs), [])

    def test_matches_technology_keywords_without_accent_sensitivity(self):
        jobs = [
            {
                "title": "Ingeniero de ciberseguridad",
                "company": "Empresa",
                "location": "Medellín",
                "tags": [],
            }
        ]

        self.assertEqual(filter_jobs(jobs), jobs)


if __name__ == "__main__":
    unittest.main()
