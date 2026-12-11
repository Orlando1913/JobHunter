import re
import unicodedata


KEYWORDS = [
    "desarrollador",
    "developer",
    "software",
    "fullstack",
    "frontend",
    "backend",
    "programador",
    "programming",
    "ingeniero de software",
    "ingeniera de software",
    "ingeniero de sistemas",
    "ingeniera de sistemas",
    "analista de sistemas",
    "sistemas informaticos",
    "tecnico en soporte",
    "tecnico de soporte",
    "soporte tecnico",
    "technical support",
    "it support",
    "support engineer",
    "devops",
    "data analyst",
    "data engineer",
    "data scientist",
    "analista de datos",
    "ingeniero de datos",
    "ciencia de datos",
    "machine learning",
    "aprendizaje automatico",
    "inteligencia artificial",
    "artificial intelligence",
    "cloud engineer",
    "ingeniero cloud",
    "ciberseguridad",
    "cybersecurity",
    "base de datos",
    "database administrator",
    "administrador de bases de datos",
    "administrador de sistemas",
    "system administrator",
    "network engineer",
    "ingeniero de redes",
    "qa",
    "quality assurance",
    "tester",
    "testing",
    "tecnologia",
    "informatica",
    "java"
]

TOKEN_KEYWORDS = {"qa"}


def _normalize(value):
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    without_accents = "".join(
        character
        for character in normalized
        if not unicodedata.combining(character)
    )
    return re.sub(r"\s+", " ", without_accents.casefold()).strip()


def _has_technology_keyword(text):
    for keyword in KEYWORDS:
        normalized_keyword = _normalize(keyword)
        if keyword in TOKEN_KEYWORDS:
            if re.search(rf"(?<!\w){re.escape(normalized_keyword)}(?!\w)", text):
                return True
        elif normalized_keyword in text:
            return True
    return False


def filter_jobs(jobs, city=None):
    filtered = []

    for job in jobs:
        tags = job.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        text = _normalize(" ".join(
            str(value or "")
            for value in (
                job.get("title"),
                job.get("company"),
                job.get("description"),
                *tags,
            )
        ))

        if not _has_technology_keyword(text):
            continue

        location = _normalize(job.get("location"))

        if city and _normalize(city) != "medellin":
            if "remote" not in location and "remoto" not in text:
                continue
        elif city:
            if not (
                "remote" in location
                or "remoto" in text
                or "hibrido" in text
            ):
                continue

        filtered.append(job)

    return filtered