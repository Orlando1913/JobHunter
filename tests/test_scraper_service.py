import unittest
from unittest.mock import Mock, patch

import requests

from app.services import scraper_service
from app.services.scraper_service import fetch_jobs


class ScraperServiceTests(unittest.TestCase):
    def test_computrabajo_parses_current_offer_card_markup(self):
        html = """
        <article class="box_offer">
          <a class="js-o-link" href="/ofertas-de-trabajo/oferta-123">
            Desarrollador Python
          </a>
          <span class="company">Empresa Ejemplo</span>
          <span class="location">Bogotá</span>
          <span class="salary">$5.000.000</span>
        </article>
        """

        jobs = scraper_service._computrabajo_jobs_from_html(html)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Desarrollador Python")
        self.assertEqual(jobs[0]["company"], "Empresa Ejemplo")
        self.assertEqual(jobs[0]["location"], "Bogotá")
        self.assertEqual(
            jobs[0]["url"],
            "https://co.computrabajo.com/ofertas-de-trabajo/oferta-123",
        )
        self.assertEqual(jobs[0]["salary"], "$5.000.000")

    def test_computrabajo_falls_back_to_jobposting_jsonld(self):
        html = """
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "JobPosting",
          "title": "Ingeniero de software",
          "url": "/ofertas-de-trabajo/ingeniero-456",
          "datePosted": "2026-12-10",
          "description": "<p>Desarrolla aplicaciones</p>",
          "hiringOrganization": {"@type": "Organization", "name": "Acme"},
          "jobLocation": {
            "@type": "Place",
            "address": {"addressLocality": "Medellín"}
          },
          "skills": "Python, FastAPI"
        }
        </script>
        """

        jobs = scraper_service._computrabajo_jobs_from_html(html)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["company"], "Acme")
        self.assertEqual(jobs[0]["location"], "Medellín")
        self.assertEqual(jobs[0]["description"], "Desarrolla aplicaciones")
        self.assertEqual(jobs[0]["tags"], ["Python, FastAPI"])

    def test_magneto_parses_semantic_offer_cards(self):
        html = """
        <article aria-label="Desarrollador">
          <h2><a href="/co/empleos/desarrollador-123">Desarrollador</a></h2>
          <h3>Acme Colombia | Término indefinido</h3>
          <p>$5.000.000</p>
          <p>Bogotá</p>
        </article>
        """

        jobs = scraper_service._magneto_jobs_from_html(html)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Desarrollador")
        self.assertEqual(jobs[0]["company"], "Acme Colombia")
        self.assertEqual(jobs[0]["location"], "Bogotá")
        self.assertEqual(jobs[0]["salary"], "$5.000.000")
        self.assertEqual(jobs[0]["tags"], ["Término indefinido"])

    def test_magneto_falls_back_to_itemlist_jsonld(self):
        html = """
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "ItemList",
          "itemListElement": [
            {
              "@type": "ListItem",
              "position": 1,
              "url": "https://www.magneto365.com/co/empleos/analista-789"
            }
          ]
        }
        </script>
        """

        jobs = scraper_service._magneto_jobs_from_html(html)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(
            jobs[0]["url"],
            "https://www.magneto365.com/co/empleos/analista-789",
        )

    def test_himalayas_jobs_are_normalized(self):
        response = Mock()
        response.json.return_value = {
            "jobs": [
                {
                    "title": "Python Developer",
                    "companyName": "Example Co",
                    "locationRestrictions": ["Colombia"],
                    "applicationLink": "https://example.com/apply",
                    "description": "<p>Build APIs &amp; services</p>",
                    "pubDate": 1796937474,
                    "minSalary": 50000,
                    "maxSalary": 70000,
                    "currency": "USD",
                    "salaryPeriod": "annual",
                    "categories": ["Software-Developer"],
                    "parentCategories": ["Developer"],
                }
            ]
        }

        with patch(
            "app.services.scraper_service.http_get",
            return_value=response,
        ):
            jobs = scraper_service._himalayas_jobs()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["company"], "Example Co")
        self.assertEqual(jobs[0]["location"], "Colombia")
        self.assertEqual(jobs[0]["description"], "Build APIs & services")
        self.assertIn("Software-Developer", jobs[0]["tags"])
        self.assertIn("USD", jobs[0]["salary"])
        self.assertNotEqual(jobs[0]["date_posted"], "1796937474")

    def test_arbeitnow_jobs_are_normalized(self):
        response = Mock()
        response.json.return_value = {
            "data": [
                {
                    "title": "IT Administrator",
                    "company_name": "Example GmbH",
                    "location": "Berlin",
                    "remote": False,
                    "url": "https://example.com/job",
                    "description": "<p>Manage Linux servers</p>",
                    "created_at": 1796937474,
                    "tags": ["System Administration"],
                    "job_types": ["Full-time"],
                }
            ]
        }

        with patch(
            "app.services.scraper_service.http_get",
            return_value=response,
        ):
            jobs = scraper_service._arbeitnow_jobs()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "IT Administrator")
        self.assertEqual(jobs[0]["location"], "Berlin")
        self.assertEqual(jobs[0]["description"], "Manage Linux servers")
        self.assertEqual(
            jobs[0]["tags"],
            ["System Administration", "Full-time"],
        )

    def test_greenhouse_jobs_are_normalized(self):
        response = Mock()
        response.json.return_value = {
            "jobs": [
                {
                    "id": 123,
                    "title": "Software Engineer",
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/123",
                    "updated_at": "2026-12-10T12:00:00Z",
                    "location": {"name": "Medellín, Colombia"},
                    "content": (
                        "&amp;lt;p&amp;gt;Build software &amp;amp; "
                        "services&amp;lt;/p&amp;gt;"
                    ),
                    "departments": [{"name": "Engineering"}],
                }
            ]
        }

        with patch(
            "app.services.scraper_service.http_get",
            return_value=response,
        ) as http_get:
            jobs = scraper_service._greenhouse_jobs("acme", "Acme Ltd")

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["company"], "Acme Ltd")
        self.assertEqual(jobs[0]["location"], "Medellín, Colombia")
        self.assertEqual(jobs[0]["description"], "Build software & services")
        self.assertEqual(jobs[0]["tags"], ["Engineering"])
        self.assertEqual(
            jobs[0]["date_posted"],
            "2026-12-10T12:00:00Z",
        )
        self.assertIn(
            "/v1/boards/acme/jobs?content=true",
            http_get.call_args.args[0],
        )

    def test_greenhouse_board_configuration_validates_entries(self):
        self.assertEqual(
            scraper_service._parse_greenhouse_boards(
                "Acme Ltd=acme,Example Corp=example-corp"
            ),
            [("Acme Ltd", "acme"), ("Example Corp", "example-corp")],
        )
        with self.assertRaisesRegex(ValueError, "GREENHOUSE_BOARDS"):
            scraper_service._parse_greenhouse_boards("Acme Ltd=")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            scraper_service._parse_greenhouse_boards(
                "Acme=acme,Another Name=ACME"
            )

    def test_greenhouse_jobs_cache_expires_after_one_hour(self):
        response = Mock()
        response.json.return_value = {"jobs": []}
        cache_key = ("cache test company", "cache-test-board")
        scraper_service._GREENHOUSE_JOB_CACHE.pop(cache_key, None)

        with (
            patch(
                "app.services.scraper_service.http_get",
                return_value=response,
            ) as http_get,
            patch(
                "app.services.scraper_service.monotonic",
                side_effect=[
                    100,
                    200,
                    100 + scraper_service.GREENHOUSE_CACHE_TTL_SECONDS + 1,
                    100 + scraper_service.GREENHOUSE_CACHE_TTL_SECONDS + 2,
                ],
            ),
        ):
            scraper_service._greenhouse_jobs(
                "cache-test-board",
                "Cache Test Company",
            )
            scraper_service._greenhouse_jobs(
                "cache-test-board",
                "Cache Test Company",
            )
            scraper_service._greenhouse_jobs(
                "cache-test-board",
                "Cache Test Company",
            )

        self.assertEqual(http_get.call_count, 2)

    def test_himalayas_follows_cursor_for_more_jobs(self):
        response = Mock()
        response.json.side_effect = [
            {
                "jobs": [
                    {
                        "title": "Backend Developer",
                        "companyName": "Example Inc.",
                        "applicationLink": "https://example.com/job-1",
                    }
                ],
                "nextCursor": "next-page",
            },
            {
                "jobs": [
                    {
                        "title": "Data Engineer",
                        "companyName": "Example Inc.",
                        "guid": "https://example.com/job-2",
                    }
                ],
            },
        ]

        with patch(
            "app.services.scraper_service.http_get",
            side_effect=[response, response],
        ) as http_get:
            jobs = scraper_service._himalayas_jobs()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[1]["title"], "Data Engineer")
        self.assertIn("cursor=next-page", http_get.call_args_list[1].args[0])

    def test_fetch_jobs_keeps_api_results_when_other_sources_fail(self):
        source_jobs = [
            {"title": source, "url": f"https://example.com/{source}"}
            for source in ("Himalayas", "Arbeitnow")
        ]
        with (
            patch(
                "app.services.scraper_service.http_get",
                side_effect=requests.ConnectionError("offline"),
            ),
            patch(
                "app.services.scraper_service._himalayas_jobs",
                return_value=[source_jobs[0]],
            ),
            patch(
                "app.services.scraper_service._arbeitnow_jobs",
                return_value=[source_jobs[1]],
            ),
            self.assertLogs("app.services.scraper_service", level="ERROR"),
        ):
            jobs = fetch_jobs()

        self.assertEqual(
            {job["title"] for job in jobs},
            {"Himalayas", "Arbeitnow"},
        )

    def test_fetch_jobs_keeps_greenhouse_results_when_other_sources_fail(self):
        greenhouse_job = {
            "title": "Software Engineer",
            "company": "Acme",
            "url": "https://boards.greenhouse.io/acme/jobs/123",
        }
        with (
            patch.dict("os.environ", {"GREENHOUSE_BOARDS": "Acme=acme"}),
            patch(
                "app.services.scraper_service.http_get",
                side_effect=requests.ConnectionError("offline"),
            ),
            patch(
                "app.services.scraper_service._himalayas_jobs",
                side_effect=requests.ConnectionError("offline"),
            ),
            patch(
                "app.services.scraper_service._arbeitnow_jobs",
                side_effect=requests.ConnectionError("offline"),
            ),
            patch(
                "app.services.scraper_service._greenhouse_jobs",
                return_value=[greenhouse_job],
            ),
            self.assertLogs("app.services.scraper_service", level="ERROR"),
        ):
            jobs = fetch_jobs()

        self.assertEqual(jobs, [greenhouse_job])

    def test_raises_if_every_source_is_unavailable(self):
        with (
            patch(
                "app.services.scraper_service.http_get",
                side_effect=requests.ConnectionError("offline"),
            ),
            self.assertLogs("app.services.scraper_service", level="ERROR"),
            self.assertRaisesRegex(RuntimeError, "All job sources failed"),
        ):
            fetch_jobs()


if __name__ == "__main__":
    unittest.main()
