import unittest
from types import SimpleNamespace

from app.services.matching_service import score_job


class MatchingServiceTests(unittest.TestCase):
    def setUp(self):
        self.profile = SimpleNamespace(
            target_roles=["Backend Developer"],
            skills=["Python", "SQL"],
            locations=["Medellín"],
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
            seniority=None,
            work_modes=[],
            minimum_salary=None,
        )

        result = score_job({"title": "Developer"}, profile)

        self.assertEqual(result["score"], 0)


if __name__ == "__main__":
    unittest.main()
