import re
import unicodedata
from typing import Any

from app.services.location_service import distance_between_locations, find_city


WEIGHTS = {
    "roles": 0.35,
    "skills": 0.40,
    "locations": 0.10,
    "seniority": 0.075,
    "work_modes": 0.075,
}


def _normalize(value: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    without_accents = "".join(
        character for character in normalized
        if not unicodedata.combining(character)
    )
    return re.sub(r"\s+", " ", without_accents.casefold()).strip()


def _as_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value if str(item).strip()]


def _job_text(job: dict[str, Any]) -> str:
    tags = " ".join(_as_list(job.get("tags")))
    fields = (
        job.get("title", ""),
        job.get("company", ""),
        job.get("location", ""),
        job.get("description", ""),
        tags,
    )
    return _normalize(" ".join(str(field or "") for field in fields))


def _role_score(roles: list[str], title: str) -> float:
    if not roles:
        return 0.0

    normalized_title = _normalize(title)
    title_words = set(re.findall(r"[a-z0-9+#.]+", normalized_title))
    best_score = 0.0

    for role in roles:
        normalized_role = _normalize(role)
        if not normalized_role:
            continue
        if normalized_role in normalized_title:
            return 1.0

        role_words = set(re.findall(r"[a-z0-9+#.]+", normalized_role))
        if role_words:
            best_score = max(
                best_score,
                len(role_words & title_words) / len(role_words),
            )

    return best_score


def _work_mode_matches(work_modes: list[str], job_text: str) -> bool:
    if not work_modes:
        return True

    if any(_normalize(mode) in {"any", "cualquiera", "sin preferencia"} for mode in work_modes):
        return True

    remote = any(term in job_text for term in ("remote", "remoto", "teletrabajo"))
    hybrid = any(term in job_text for term in ("hybrid", "hibrido"))
    onsite = any(term in job_text for term in ("on-site", "onsite", "presencial"))
    detected_modes = set()
    if remote:
        detected_modes.add("remote")
    if hybrid:
        detected_modes.add("hybrid")
    if onsite:
        detected_modes.add("onsite")

    aliases = {
        "remote": {"remote", "remoto", "remota", "teletrabajo"},
        "hybrid": {"hybrid", "hibrido", "hibrida"},
        "onsite": {"onsite", "on-site", "presencial"},
    }
    preferred = {
        mode
        for value in work_modes
        for mode, names in aliases.items()
        if _normalize(value) in names
    }
    return bool(preferred & detected_modes)


def score_job(job: dict[str, Any], profile: Any) -> dict[str, Any]:
    """Score a job from 0 to 100 and explain which profile criteria matched."""
    title = _normalize(job.get("title", ""))
    location = _normalize(job.get("location", ""))
    job_text = _job_text(job)
    roles = _as_list(profile.target_roles)
    skills = _as_list(profile.skills)
    locations = _as_list(profile.locations)
    base_location = getattr(profile, "base_location", None)
    distance_km = distance_between_locations(
        base_location,
        str(job.get("location") or ""),
    )
    distance_from = find_city(base_location) if distance_km is not None else None

    if not roles and not skills:
        return {
            "score": 0,
            "matched_skills": [],
            "role_score": 0,
            "components": {},
            "distance_km": distance_km,
            "distance_from": distance_from,
        }

    matched_skills = [
        skill for skill in skills
        if _normalize(skill) and _normalize(skill) in job_text
    ]
    role_score = _role_score(roles, title)
    skill_score = len(matched_skills) / len(skills) if skills else 0.0

    location_score = 0.0
    if locations:
        remote_job = any(
            term in job_text for term in ("remote", "remoto", "teletrabajo")
        )
        remote_allowed = any(
            _normalize(mode) in {"remote", "remoto", "remota", "teletrabajo"}
            for mode in _as_list(profile.work_modes)
        )
        location_score = float(
            any(_normalize(item) in location for item in locations)
            or (remote_job and remote_allowed)
        )

    seniority = _normalize(profile.seniority)
    seniority_score = float(not seniority or seniority in job_text)
    work_modes = _as_list(profile.work_modes)
    work_mode_score = float(_work_mode_matches(work_modes, job_text))
    minimum_salary = profile.minimum_salary
    salary_value = _minimum_posted_salary(job.get("salary"))
    salary_score = (
        float(salary_value >= minimum_salary)
        if minimum_salary is not None and salary_value is not None
        else None
    )

    components = {
        "roles": role_score,
        "skills": skill_score,
        "locations": location_score,
        "seniority": seniority_score,
        "work_modes": work_mode_score,
    }
    active_weights = {
        "roles": WEIGHTS["roles"] if roles else 0.0,
        "skills": WEIGHTS["skills"] if skills else 0.0,
        "locations": WEIGHTS["locations"] if locations else 0.0,
        "seniority": WEIGHTS["seniority"] if seniority else 0.0,
        "work_modes": WEIGHTS["work_modes"] if work_modes else 0.0,
    }
    if salary_score is not None:
        components["salary"] = salary_score
        active_weights["salary"] = 0.10
    weight_total = sum(active_weights.values())
    score = (
        sum(components[key] * weight for key, weight in active_weights.items())
        / weight_total
        if weight_total
        else 0.0
    )

    return {
        "score": round(score * 100),
        "matched_skills": matched_skills,
        "role_score": round(role_score * 100),
        "distance_km": distance_km,
        "distance_from": distance_from,
        "components": {
            key: round(value * 100) for key, value in components.items()
        },
    }


def match_sort_key(match: dict[str, Any]) -> tuple[int, bool, float]:
    distance_km = match.get("distance_km")
    return (
        -match["score"],
        distance_km is None,
        distance_km if distance_km is not None else float("inf"),
    )


def _minimum_posted_salary(value: Any) -> float | None:
    if not value:
        return None
    amounts = re.findall(r"\d[\d.,]*", str(value))
    if not amounts:
        return None
    digits = re.sub(r"\D", "", amounts[0])
    return float(digits) if digits else None
