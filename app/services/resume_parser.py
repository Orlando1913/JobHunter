from __future__ import annotations

import re
import unicodedata
import zipfile
from io import BytesIO
from pathlib import PurePath

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError, PdfReadError


MAX_RESUME_FILE_BYTES = 5 * 1024 * 1024
MAX_RESUME_PDF_PAGES = 50
MAX_DOCX_ARCHIVE_ENTRIES = 1000
MAX_DOCX_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_RESUME_TEXT_CHARACTERS = 150_000


class UnsupportedResumeFormat(ValueError):
    pass


class ResumeTooLarge(ValueError):
    pass


class ResumeParseError(ValueError):
    pass


SKILLS = (
    "TypeScript",
    "JavaScript",
    "Python",
    "Java",
    "C#",
    "C++",
    "ASP.NET",
    ".NET",
    "Node.js",
    "React Native",
    "React",
    "Angular",
    "Vue.js",
    "Vue",
    "HTML",
    "CSS",
    "SQL",
    "PostgreSQL",
    "MySQL",
    "SQLite",
    "MongoDB",
    "Redis",
    "FastAPI",
    "Django",
    "Flask",
    "Spring",
    "PHP",
    "Laravel",
    "Ruby",
    "Go",
    "Rust",
    "Swift",
    "Kotlin",
    "Flutter",
    "Docker",
    "Kubernetes",
    "AWS",
    "Azure",
    "Google Cloud",
    "Git",
    "Linux",
    "Power BI",
    "Excel",
    "Tableau",
    "Pandas",
    "NumPy",
    "TensorFlow",
    "PyTorch",
    "Machine Learning",
    "Data Analysis",
    "REST APIs",
    "GraphQL",
    "CI/CD",
    "Jenkins",
    "Terraform",
    "Ansible",
    "Selenium",
    "Cypress",
    "Playwright",
    "Scrum",
    "Agile",
)

ROLE_TERMS = (
    (
        "Desarrollador full stack",
        ("full stack", "fullstack", "desarrollador full stack"),
    ),
    (
        "Ingeniero de sistemas",
        ("systems engineer", "ingeniero de sistemas", "ingeniera de sistemas"),
    ),
    (
        "Analista de sistemas",
        ("systems analyst", "analista de sistemas"),
    ),
    (
        "Administrador de bases de datos",
        ("database administrator", "administrador de bases de datos", "dba"),
    ),
    (
        "Administrador de sistemas",
        ("systems administrator", "administrador de sistemas", "sysadmin"),
    ),
    (
        "Ingeniero cloud",
        ("cloud engineer", "ingeniero cloud", "ingeniera cloud"),
    ),
    (
        "Ingeniero de ciberseguridad",
        (
            "cybersecurity engineer",
            "ingeniero de ciberseguridad",
            "ingeniera de ciberseguridad",
        ),
    ),
    (
        "Desarrollador backend",
        ("backend developer", "backend engineer", "desarrollador backend"),
    ),
    (
        "Desarrollador frontend",
        ("frontend developer", "frontend engineer", "desarrollador frontend"),
    ),
    (
        "Desarrollador móvil",
        (
            "mobile developer",
            "android developer",
            "ios developer",
            "desarrollador movil",
        ),
    ),
    (
        "Analista de datos",
        ("data analyst", "analista de datos"),
    ),
    (
        "Ingeniero de datos",
        ("data engineer", "ingeniero de datos"),
    ),
    (
        "Científico de datos",
        ("data scientist", "cientifico de datos"),
    ),
    (
        "Ingeniero de machine learning",
        ("machine learning engineer", "ingeniero de machine learning"),
    ),
    (
        "Analista de inteligencia de negocios",
        ("business intelligence analyst", "analista de inteligencia de negocios"),
    ),
    (
        "Ingeniero DevOps",
        ("devops engineer", "ingeniero devops", "site reliability engineer"),
    ),
    (
        "QA / Tester",
        ("qa engineer", "qa tester", "quality assurance", "analista qa"),
    ),
    (
        "Diseñador UX/UI",
        ("ux/ui designer", "ux designer", "ui designer", "diseñador ux"),
    ),
    (
        "Gerente de producto",
        ("product manager", "gerente de producto"),
    ),
    (
        "Project Manager",
        ("project manager", "gestor de proyectos"),
    ),
    (
        "Contador",
        ("accountant", "contador", "contadora"),
    ),
    (
        "Analista financiero",
        ("financial analyst", "analista financiero", "analista financiera"),
    ),
    (
        "Especialista en marketing digital",
        ("digital marketing specialist", "especialista en marketing digital"),
    ),
    (
        "Especialista en recursos humanos",
        ("human resources specialist", "especialista en recursos humanos"),
    ),
    (
        "Ejecutivo de ventas",
        ("sales executive", "ejecutivo de ventas", "ejecutiva de ventas"),
    ),
    (
        "Representante de servicio al cliente",
        (
            "customer service representative",
            "representante de servicio al cliente",
            "asesor de servicio al cliente",
            "asesora de servicio al cliente",
        ),
    ),
    (
        "Diseñador gráfico",
        ("graphic designer", "diseñador grafico", "diseñadora grafica"),
    ),
    (
        "Asistente administrativo",
        ("administrative assistant", "asistente administrativo", "asistente administrativa"),
    ),
    (
        "Gerente de operaciones",
        ("operations manager", "gerente de operaciones"),
    ),
    (
        "Desarrollador de software",
        (
            "software developer",
            "software engineer",
            "desarrollador de software",
            "ingeniero de software",
            "programador",
        ),
    ),
)

SKILL_SECTION_HEADINGS = {
    "habilidades",
    "habilidades blandas",
    "habilidades tecnicas",
    "competencias",
    "competencias tecnicas",
    "conocimientos",
    "conocimientos tecnicos",
    "tecnologias",
    "tecnologias dominadas",
    "stack tecnologico",
    "tech stack",
    "skills",
    "technical skills",
}

OTHER_SECTION_HEADINGS = {
    "experiencia",
    "experiencia laboral",
    "experiencia profesional",
    "formacion",
    "formacion academica",
    "educacion",
    "estudios",
    "certificaciones",
    "idiomas",
    "perfil profesional",
    "resumen profesional",
    "sobre mi",
    "objetivo profesional",
    "proyectos",
    "referencias",
}

LOCATIONS = (
    "Bogotá",
    "Medellín",
    "Cali",
    "Barranquilla",
    "Cartagena",
    "Bucaramanga",
    "Pereira",
    "Manizales",
    "Santa Marta",
    "Cúcuta",
    "Ibagué",
    "Villavicencio",
    "Pasto",
    "Montería",
    "Armenia",
    "Popayán",
    "Neiva",
    "Sincelejo",
    "Tunja",
    "Valledupar",
    "Colombia",
)

SENIORITY_TERMS = (
    ("Semi-senior", ("semi-senior", "semi senior", "semisenior")),
    ("Junior", ("junior", "jr.")),
    ("Mid-level", ("mid-level", "mid level", "semisenior")),
    ("Senior", ("senior", "sr.")),
    ("Lead", ("tech lead", "team lead", "lead developer")),
    ("Principal", ("principal engineer",)),
)


def _normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    without_accents = "".join(
        character
        for character in normalized
        if not unicodedata.combining(character)
    )
    return re.sub(r"\s+", " ", without_accents.casefold()).strip()


def _contains_term(text: str, term: str) -> bool:
    normalized_term = _normalize(term)
    return bool(
        re.search(
            rf"(?<![a-z0-9]){re.escape(normalized_term)}(?![a-z0-9])",
            text,
        )
    )


def _skills_from_sections(text: str) -> list[str]:
    candidates: list[str] = []
    in_skills_section = False

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue

        heading, separator, remainder = line.partition(":")
        heading_key = _normalize(heading.strip(" \t•*-"))
        full_line_key = _normalize(line.strip(" \t•*-:"))

        if heading_key in SKILL_SECTION_HEADINGS:
            in_skills_section = True
            if separator and remainder.strip():
                candidates.append(remainder)
            continue
        if full_line_key in SKILL_SECTION_HEADINGS:
            in_skills_section = True
            continue
        if full_line_key in OTHER_SECTION_HEADINGS:
            in_skills_section = False
            continue
        if in_skills_section:
            candidates.append(line)

    extracted: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        for item in re.split(r"[,;\n|•]+", candidate):
            item = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", item)
            item = re.sub(
                r"^(?:manejo de|conocimientos en|experiencia con|dominio de)\s+",
                "",
                item,
                flags=re.IGNORECASE,
            )
            for part in re.split(r"\s+(?:y|and)\s+", item, flags=re.IGNORECASE):
                skill = part.strip(" \t:–—-•*.")
                normalized = _normalize(skill)
                if (
                    not skill
                    or len(skill) > 80
                    or len(skill.split()) > 7
                    or normalized in seen
                ):
                    continue
                seen.add(normalized)
                extracted.append(skill)
    return extracted


def _read_pdf(data: bytes) -> str:
    if not data.startswith(b"%PDF-"):
        raise ResumeParseError("El archivo no parece ser un PDF válido.")

    try:
        reader = PdfReader(BytesIO(data), strict=False)
    except (PdfReadError, FileNotDecryptedError, ValueError) as error:
        raise ResumeParseError("No se pudo leer el PDF.") from error

    if reader.is_encrypted:
        raise ResumeParseError("No se admiten PDF protegidos con contraseña.")
    if len(reader.pages) > MAX_RESUME_PDF_PAGES:
        raise ResumeParseError(
            f"El PDF supera el máximo de {MAX_RESUME_PDF_PAGES} páginas."
        )

    try:
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, ValueError) as error:
        raise ResumeParseError("No se pudo extraer texto del PDF.") from error


def _read_docx(data: bytes) -> str:
    stream = BytesIO(data)
    try:
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_DOCX_ARCHIVE_ENTRIES:
                raise ResumeParseError("El DOCX contiene demasiados archivos.")
            if sum(entry.file_size for entry in entries) > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise ResumeParseError("El contenido descomprimido del DOCX es demasiado grande.")
            if "word/document.xml" not in archive.namelist():
                raise ResumeParseError("El archivo no contiene un documento DOCX válido.")
    except zipfile.BadZipFile as error:
        raise ResumeParseError("El archivo no parece ser un DOCX válido.") from error

    try:
        document = Document(BytesIO(data))
    except (PackageNotFoundError, ValueError, KeyError) as error:
        raise ResumeParseError("No se pudo leer el documento DOCX.") from error

    text_parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            text_parts.append(" ".join(cell.text for cell in row.cells))
    return "\n".join(text_parts)


def extract_resume_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_RESUME_FILE_BYTES:
        raise ResumeTooLarge("El CV supera el límite de 5 MB.")
    if not data:
        raise ResumeParseError("El archivo está vacío.")

    suffix = PurePath(filename or "").suffix.casefold()
    if suffix == ".pdf":
        text = _read_pdf(data)
    elif suffix == ".docx":
        text = _read_docx(data)
    else:
        raise UnsupportedResumeFormat("Sube un archivo PDF o DOCX.")

    text = text.replace("\x00", "").strip()
    if not text:
        raise ResumeParseError(
            "No se encontró texto seleccionable. Los PDF escaneados requieren OCR."
        )
    if len(text) > MAX_RESUME_TEXT_CHARACTERS:
        raise ResumeParseError("El texto del CV supera el máximo permitido.")
    return text


def extract_resume_suggestions(filename: str, data: bytes) -> dict[str, object]:
    resume_text = extract_resume_text(filename, data)
    text = _normalize(resume_text)

    target_roles = [
        role
        for role, terms in ROLE_TERMS
        if any(_contains_term(text, term) for term in terms)
    ][:10]
    known_skills = [
        skill
        for skill in SKILLS
        if _contains_term(text, skill)
    ]
    known_by_normalized = {_normalize(skill): skill for skill in SKILLS}
    skills: list[str] = []
    seen_skills: set[str] = set()
    for skill in _skills_from_sections(resume_text) + known_skills:
        normalized = _normalize(skill)
        if normalized in seen_skills:
            continue
        seen_skills.add(normalized)
        skills.append(known_by_normalized.get(normalized, skill))
        if len(skills) == 20:
            break
    locations = [
        location
        for location in LOCATIONS
        if _contains_term(text, location)
    ][:10]
    seniority = next(
        (
            level
            for level, terms in SENIORITY_TERMS
            if any(_contains_term(text, term) for term in terms)
        ),
        None,
    )

    return {
        "target_roles": target_roles,
        "skills": skills,
        "locations": locations,
        "seniority": seniority,
    }
