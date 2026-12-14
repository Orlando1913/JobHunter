import json
import logging
import os
import re
from datetime import datetime, timezone
from html import unescape
from time import monotonic
from typing import Any
from urllib.parse import quote, urlencode, urljoin

import feedparser
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = 10
COMPUTRABAJO_URL = "https://co.computrabajo.com/empleos-de-desarrollador"
MAGNETO_URL = "https://www.magneto365.com/co/empleos"
GREENHOUSE_CACHE_TTL_SECONDS = 60 * 60
_GREENHOUSE_JOB_CACHE: dict[
    tuple[str, str],
    tuple[float, list[dict[str, Any]]],
] = {}


def clean_html(raw_html: str) -> str:
    return BeautifulSoup(
        unescape(raw_html or ""),
        "html.parser",
    ).get_text(" ", strip=True)


def http_get(url: str) -> requests.Response:
    """Fetch a URL using the configured, verified TLS trust store."""
    response = requests.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response


def _as_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [
            item.strip()
            for item in value
            if isinstance(item, str) and item.strip()
        ]
    return []


def _has_schema_type(value: Any, schema_type: str) -> bool:
    types = value if isinstance(value, list) else [value]
    return schema_type in types


def _format_timestamp(value: Any) -> str:
    if isinstance(value, (int, float)) or (
        isinstance(value, str) and value.isdigit()
    ):
        try:
            return datetime.fromtimestamp(
                float(value),
                tz=timezone.utc,
            ).isoformat()
        except (OverflowError, OSError, ValueError):
            return str(value)
    return str(value or "")


def _himalayas_jobs() -> list[dict[str, Any]]:
    jobs = []
    cursor = None
    for _ in range(3):
        query: dict[str, str] = {"limit": "20"}
        if cursor:
            query["cursor"] = cursor
        response = http_get(
            "https://himalayas.app/jobs/api?"
            + urlencode(query)
        )
        data = response.json()
        source_jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(source_jobs, list):
            raise ValueError("Himalayas returned an unexpected response")

        for source_job in source_jobs:
            if not isinstance(source_job, dict):
                continue
            url = source_job.get("applicationLink") or source_job.get("guid")
            title = source_job.get("title")
            if not title or not url:
                continue

            locations = _as_strings(source_job.get("locationRestrictions"))
            categories = (
                _as_strings(source_job.get("categories"))
                + _as_strings(source_job.get("parentCategories"))
            )
            salary_parts = [
                str(source_job[key])
                for key in ("minSalary", "maxSalary")
                if source_job.get(key) is not None
            ]
            salary = " - ".join(salary_parts)
            if salary and source_job.get("currency"):
                salary = f"{salary} {source_job['currency']}"
            if salary and source_job.get("salaryPeriod"):
                salary = f"{salary} / {source_job['salaryPeriod']}"

            jobs.append(
                {
                    "title": title,
                    "company": source_job.get("companyName") or "Unknown",
                    "location": ", ".join(locations) or "Remote",
                    "url": url,
                    "description": clean_html(
                        source_job.get("description")
                        or source_job.get("excerpt", "")
                    )[:500],
                    "date_posted": _format_timestamp(
                        source_job.get("pubDate")
                    ),
                    "salary": salary,
                    "tags": categories,
                }
            )
        cursor = data.get("nextCursor")
        if not cursor:
            break
    return jobs


def _arbeitnow_jobs() -> list[dict[str, Any]]:
    response = http_get(
        "https://www.arbeitnow.com/api/job-board-api?page=1"
    )
    data = response.json()
    source_jobs = data.get("data") if isinstance(data, dict) else None
    if not isinstance(source_jobs, list):
        raise ValueError("Arbeitnow returned an unexpected response")

    jobs = []
    for source_job in source_jobs:
        if not isinstance(source_job, dict):
            continue
        title = source_job.get("title")
        url = source_job.get("url")
        if not title or not url:
            continue

        tags = (
            _as_strings(source_job.get("tags"))
            + _as_strings(source_job.get("job_types"))
        )
        jobs.append(
            {
                "title": title,
                "company": source_job.get("company_name") or "Unknown",
                "location": (
                    "Remote"
                    if source_job.get("remote")
                    else source_job.get("location") or "Unknown"
                ),
                "url": url,
                "description": clean_html(
                    source_job.get("description", "")
                )[:500],
                "date_posted": _format_timestamp(
                    source_job.get("created_at")
                ),
                "salary": "",
                "tags": tags,
            }
        )
    return jobs


def _parse_greenhouse_boards(value: str) -> list[tuple[str, str]]:
    boards = []
    seen_tokens = set()
    if not value.strip():
        return boards

    for entry in value.split(","):
        company, separator, board_token = entry.partition("=")
        company = company.strip()
        board_token = board_token.strip()
        if (
            not separator
            or not company
            or not board_token
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", board_token)
        ):
            raise ValueError(
                "GREENHOUSE_BOARDS must contain comma-separated "
                "'Company name=board_token' entries"
            )
        if board_token.casefold() in seen_tokens:
            raise ValueError("GREENHOUSE_BOARDS contains a duplicate board token")
        seen_tokens.add(board_token.casefold())
        boards.append((company, board_token))

    return boards


def _greenhouse_jobs(
    board_token: str,
    company_name: str,
) -> list[dict[str, Any]]:
    cache_key = (company_name.casefold(), board_token.casefold())
    cached = _GREENHOUSE_JOB_CACHE.get(cache_key)
    if cached and monotonic() - cached[0] < GREENHOUSE_CACHE_TTL_SECONDS:
        return [
            {**job, "tags": list(job.get("tags") or [])}
            for job in cached[1]
        ]

    url = (
        "https://boards-api.greenhouse.io/v1/boards/"
        f"{quote(board_token, safe='')}/jobs?content=true"
    )
    response = http_get(url)
    data = response.json()
    source_jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(source_jobs, list):
        raise ValueError("Greenhouse returned an unexpected response")

    jobs = []
    for source_job in source_jobs:
        if not isinstance(source_job, dict):
            continue
        title = str(source_job.get("title") or "").strip()
        posting_url = str(
            source_job.get("absolute_url") or source_job.get("url") or ""
        ).strip()
        if not title or not posting_url:
            continue

        location = source_job.get("location")
        if isinstance(location, dict):
            location_name = location.get("name")
        elif isinstance(location, str):
            location_name = location
        else:
            location_name = None
        if not location_name:
            offices = source_job.get("offices")
            office_locations = []
            if isinstance(offices, list):
                office_locations = [
                    office.get("location") or office.get("name")
                    for office in offices
                    if isinstance(office, dict)
                ]
            location_name = ", ".join(
                dict.fromkeys(str(item) for item in office_locations if item)
            )

        departments = source_job.get("departments")
        department_names = [
            str(department["name"]).strip()
            for department in departments
            if isinstance(department, dict) and department.get("name")
        ] if isinstance(departments, list) else []

        content = str(source_job.get("content") or "")
        jobs.append(
            {
                "title": title,
                "company": str(
                    source_job.get("company_name") or company_name
                ).strip(),
                "location": str(location_name or "Unknown").strip(),
                "url": str(posting_url).strip(),
                "description": clean_html(unescape(content))[:500],
                "date_posted": _format_timestamp(
                    source_job.get("first_published")
                    or source_job.get("updated_at")
                ),
                "salary": "",
                "tags": department_names,
            }
        )
    _GREENHOUSE_JOB_CACHE[cache_key] = (
        monotonic(),
        [
            {**job, "tags": list(job.get("tags") or [])}
            for job in jobs
        ],
    )
    return jobs


def _computrabajo_jobs_from_html(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    jobs = []
    seen_urls = set()

    for card in soup.select(".box_offer, article"):
        title_element = card.select_one(
            ".js-o-link, a[href*='/ofertas-de-trabajo/']"
        )
        if not title_element:
            continue
        title = title_element.get_text(" ", strip=True)
        href = str(title_element.get("href") or "").strip()
        if not title or not href:
            continue
        url = urljoin(
            COMPUTRABAJO_URL,
            href,
        )
        if url in seen_urls:
            continue
        seen_urls.add(url)

        company_element = card.select_one(
            ".company, [class*='company'], [data-company]"
        )
        location_element = card.select_one(
            ".location, [class*='location'], [data-location]"
        )
        salary_element = card.select_one(
            "[class*='salary'], [data-salary]"
        )
        jobs.append(
            {
                "title": title,
                "company": (
                    company_element.get_text(" ", strip=True)
                    if company_element
                    else "Unknown"
                ),
                "location": (
                    location_element.get_text(" ", strip=True)
                    if location_element
                    else "Colombia"
                ),
                "url": url,
                "description": "",
                "date_posted": "",
                "salary": (
                    salary_element.get_text(" ", strip=True)
                    if salary_element
                    else ""
                ),
                "tags": [],
            }
        )

    if jobs:
        return jobs

    def collect_job_postings(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, list):
            return [
                posting
                for item in value
                for posting in collect_job_postings(item)
            ]
        if not isinstance(value, dict):
            return []
        postings = []
        if _has_schema_type(value.get("@type"), "JobPosting"):
            postings.append(value)
        graph = value.get("@graph")
        if graph:
            postings.extend(collect_job_postings(graph))
        return postings

    seen_urls.clear()
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            structured_data = json.loads(
                script.string or script.get_text()
            )
        except (ValueError, TypeError):
            continue
        for posting in collect_job_postings(structured_data):
            title = str(posting.get("title") or "").strip()
            posting_url = str(
                posting.get("url") or posting.get("@id") or ""
            ).strip()
            if not title or not posting_url:
                continue
            url = urljoin(
                COMPUTRABAJO_URL,
                posting_url,
            )
            if url in seen_urls:
                continue
            seen_urls.add(url)

            organization = posting.get("hiringOrganization") or {}
            locations = posting.get("jobLocation") or []
            if isinstance(locations, dict):
                locations = [locations]
            location_names = []
            for location in locations:
                address = (
                    location.get("address", {})
                    if isinstance(location, dict)
                    else {}
                )
                if isinstance(address, dict):
                    name = address.get("addressLocality") or address.get("addressRegion")
                    if name:
                        location_names.append(str(name))

            jobs.append(
                {
                    "title": title,
                    "company": (
                        organization.get("name", "Unknown")
                        if isinstance(organization, dict)
                        else "Unknown"
                    ),
                    "location": ", ".join(dict.fromkeys(location_names)) or "Colombia",
                    "url": url,
                    "description": clean_html(
                        str(posting.get("description") or "")
                    )[:500],
                    "date_posted": str(posting.get("datePosted") or ""),
                    "salary": "",
                    "tags": _as_strings(posting.get("skills")),
                }
            )
    return jobs


def _magneto_jobs_from_html(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    jobs = []
    seen_urls = set()

    for card in soup.select("article"):
        link = card.select_one(
            "h2 a[href*='/co/empleos/'], a[href*='/co/empleos/']"
        )
        if not link:
            continue
        title = link.get_text(" ", strip=True)
        href = str(link.get("href") or "").strip()
        if not title or not href:
            continue
        url = urljoin(MAGNETO_URL, href)
        if url in seen_urls:
            continue
        seen_urls.add(url)

        company_element = card.select_one("h3")
        company_text = (
            company_element.get_text(" ", strip=True)
            if company_element
            else "Unknown"
        )
        company = company_text.split("|", maxsplit=1)[0].strip() or "Unknown"
        paragraphs = [
            element.get_text(" ", strip=True)
            for element in card.select("p")
            if element.get_text(" ", strip=True)
        ]
        salary = paragraphs[0] if len(paragraphs) > 1 else ""
        location = paragraphs[-1] if len(paragraphs) > 1 else "Colombia"
        employment_type = (
            company_text.split("|", maxsplit=1)[1].strip()
            if "|" in company_text
            else ""
        )

        jobs.append(
            {
                "title": title,
                "company": company,
                "location": location or "Colombia",
                "url": url,
                "description": "",
                "date_posted": "",
                "salary": salary,
                "tags": [employment_type] if employment_type else [],
            }
        )

    if jobs:
        return jobs

    def collect_item_lists(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, list):
            return [
                item_list
                for item in value
                for item_list in collect_item_lists(item)
            ]
        if not isinstance(value, dict):
            return []
        item_lists = (
            [value]
            if _has_schema_type(value.get("@type"), "ItemList")
            else []
        )
        graph = value.get("@graph")
        if graph:
            item_lists.extend(collect_item_lists(graph))
        return item_lists

    seen_urls.clear()
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            structured_data = json.loads(
                script.string or script.get_text()
            )
        except (ValueError, TypeError):
            continue
        for item_list in collect_item_lists(structured_data):
            for item in item_list.get("itemListElement", []):
                if not isinstance(item, dict):
                    continue
                target = item.get("url") or item.get("item")
                if isinstance(target, dict):
                    target = target.get("url") or target.get("@id")
                url = urljoin(MAGNETO_URL, str(target or ""))
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                jobs.append(
                    {
                        "title": str(item.get("name") or "Oferta en Magneto"),
                        "company": "Unknown",
                        "location": "Colombia",
                        "url": url,
                        "description": "",
                        "date_posted": "",
                        "salary": "",
                        "tags": [],
                    }
                )
    return jobs


def fetch_jobs():
    jobs = []
    successful_sources = 0

    # ===========================
    # 1) RSS (remoto)
    # ===========================
    feeds = [
        "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        "https://remoteok.com/remote-dev-jobs.rss",
    ]

    for url in feeds:
        try:
            resp = http_get(url)
            feed = feedparser.parse(resp.content)
            successful_sources += 1

            for entry in feed.entries:
                jobs.append(
                    {
                        "title": entry.get("title", "No title"),
                        "company": entry.get("author", "Unknown"),
                        "location": "Remote",
                        "url": entry.get("link", ""),
                        "description": clean_html(entry.get("summary", ""))[:500],
                        "date_posted": entry.get("published", "Unknown"),
                        "salary": entry.get("salary", "No especificado"),
                        "tags": [tag.term for tag in entry.get("tags", []) if hasattr(tag, "term")],
                    }
                )

        except Exception as exc:
            logger.exception("RSS source failed (%s): %s", url, type(exc).__name__)

    # ===========================
    # 2) Jobicy API (remoto)
    # ===========================
    try:
        api_url = "https://jobicy.com/api/v2/remote-jobs"
        resp = http_get(api_url)
        successful_sources += 1

        if resp.status_code == 200:
            data = resp.json()

            for job in data.get("jobs", []):
                tags = job.get("jobIndustry", [])
                if isinstance(tags, str):
                    tags = [tag.strip() for tag in tags.split(",") if tag.strip()]

                jobs.append(
                    {
                        "title": job.get("jobTitle", "No title"),
                        "company": job.get("companyName", "Unknown"),
                        "location": "Remote",
                        "url": job.get("url", ""),
                        "description": job.get("jobExcerpt", ""),
                        "date_posted": job.get("pubDate", ""),
                        "salary": job.get("salary") or job.get("jobSalary") or "",
                        "tags": tags if isinstance(tags, list) else [],
                    }
                )

    except Exception as exc:
        logger.exception("Jobicy source failed (%s)", type(exc).__name__)

    # ===========================
    # 3) Public remote-job APIs
    # ===========================
    for source_name, source_fetcher in (
        ("Himalayas", _himalayas_jobs),
        ("Arbeitnow", _arbeitnow_jobs),
    ):
        try:
            jobs.extend(source_fetcher())
            successful_sources += 1
        except Exception as exc:
            logger.exception(
                "%s source failed (%s)",
                source_name,
                type(exc).__name__,
            )

    try:
        greenhouse_boards = _parse_greenhouse_boards(
            os.getenv("GREENHOUSE_BOARDS", "")
        )
    except ValueError:
        logger.exception("Greenhouse board configuration is invalid")
        greenhouse_boards = []

    for company_name, board_token in greenhouse_boards:
        try:
            source_jobs = _greenhouse_jobs(board_token, company_name)
            successful_sources += 1
            jobs.extend(source_jobs)
            logger.info(
                "Greenhouse returned %s listings for %s",
                len(source_jobs),
                company_name,
            )
        except Exception as exc:
            logger.exception(
                "Greenhouse source failed for %s (%s)",
                company_name,
                type(exc).__name__,
            )

    # ===========================
    # 4) Computrabajo Colombia
    # ===========================
    try:
        source_jobs = _computrabajo_jobs_from_html(
            http_get(COMPUTRABAJO_URL).text
        )
        if source_jobs:
            successful_sources += 1
            jobs.extend(source_jobs)
            logger.info("Computrabajo returned %s listings", len(source_jobs))
        else:
            logger.warning("Computrabajo returned no parseable job listings")
    except Exception as exc:
        logger.exception("Computrabajo source failed (%s)", type(exc).__name__)

    # ===========================
    # 5) Magneto Empleos
    # ===========================
    try:
        source_jobs = _magneto_jobs_from_html(http_get(MAGNETO_URL).text)
        if source_jobs:
            successful_sources += 1
            jobs.extend(source_jobs)
            logger.info("Magneto returned %s listings", len(source_jobs))
        else:
            logger.warning("Magneto returned no parseable job listings")
    except Exception as exc:
        logger.exception("Magneto source failed (%s)", type(exc).__name__)

    if successful_sources == 0:
        raise RuntimeError("All job sources failed; no search results are available")

    return jobs
