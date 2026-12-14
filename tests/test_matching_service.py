import unittest
from types import SimpleNamespace

from app.services.matching_service import score_job


class MatchingServiceTests(unittest.TestCase):
    def setUp(self):
        self.profile = SimpleNamespace(
            target_roles=["Backend Developer"],
            skills=["Python", "SQL"],
            locations=["Medellín"],
            base_location=None,
            seniority="senior",
            work_modes=["remoto"],
            minimum_salary=1_200_000,
        )

    def test_scores_matching_job_and_returns_reasons(self):
        job = {
            "title": "Senior Backend Developer",
            "location": "Trabajo remoto",
            "description": "Construir APIs con Python y SQL",
            "salary": "1.500.000 COP",
            "tags": ["Python", "SQL"],
        }

        result = score_job(job, self.profile)

        self.assertEqual(result["score"], 100)
        self.assertEqual(result["matched_skills"], ["Python", "SQL"])

    def test_unknown_salary_does_not_reduce_match_score(self):
        job = {
            "title": "Senior Backend Developer",
            "location": "Remoto - Colombia",
            "description": "Python SQL Medellín",
            "salary": "A convenir",
            "tags": [],
        }

        result = score_job(job, self.profile)

        self.assertGreaterEqual(result["score"], 90)
        self.assertNotIn("salary", result["components"])

    def test_empty_profile_has_zero_score(self):
        profile = SimpleNamespace(
            target_roles=[],
            skills=[],
            locations=[],
            base_location=None,
            seniority=None,
            work_modes=[],
            minimum_salary=None,
        )

        result = score_job({"title": "Developer"}, profile)

        self.assertEqual(result["score"], 0)

    def test_calculates_straight_line_distance_between_supported_cities(self):
        self.profile.base_location = "Medellín"
        job = {
            "title": "Senior Backend Developer",
            "location": "Bogotá, Colombia",
            "description": "Python SQL",
            "tags": [],
        }

        result = score_job(job, self.profile)

        self.assertEqual(result["distance_from"], "Medellín")
        self.assertIsNotNone(result["distance_km"])
        self.assertGreater(result["distance_km"], 200)
        self.assertLess(result["distance_km"], 300)

    def test_does_not_claim_distance_for_remote_or_unknown_locations(self):
        self.profile.base_location = "Medellín"

        for location in ("Remote", "Somewhere, Colombia"):
            with self.subTest(location=location):
                result = score_job(
                    {"title": "Backend Developer", "location": location},
                    self.profile,
                )
                self.assertIsNone(result["distance_km"])


if __name__ == "__main__":
    unittest.main()
