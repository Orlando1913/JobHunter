import re
from typing import Any

from app.models.user_profile import UserProfile


PROMPTS = {
    "target_roles": "¿Qué cargos o tipos de empleo buscas? Sepáralos por coma.",
    "skills": "¿Cuáles son tus habilidades y tecnologías principales? Sepáralas por coma.",
    "locations": "¿En qué ciudades o países buscas? Escribe 'cualquiera' si no tienes preferencia.",
    "seniority": "¿Qué nivel buscas (junior, mid, senior u otro)?",
    "work_modes": "¿Qué modalidad prefieres: remoto, híbrido, presencial o cualquiera?",
    "notification_channels": (
        "¿Por qué canales quieres recibir alertas? Elige Telegram, WhatsApp y/o email."
    ),
    "minimum_salary": "¿Cuál es tu salario mínimo deseado? Escribe una cifra o 'sin mínimo'.",
    "complete": "Tu perfil quedó guardado. Puedes actualizarlo cuando quieras.",
}

CHANNEL_ALIASES = {
    "telegram": "telegram",
    "whatsapp": "whatsapp",
    "email": "email",
    "correo": "email",
    "correo electronico": "email",
}


def current_prompt(profile: UserProfile | None) -> tuple[str, bool]:
    if profile is None:
        return PROMPTS["target_roles"], False
    step = profile.onboarding_step or "target_roles"
    return PROMPTS.get(step, PROMPTS["complete"]), step == "complete"


def _items(message: str) -> list[str]:
    if message.strip().casefold() in {
        "cualquiera",
        "cualquier lugar",
        "ninguna",
        "ninguno",
        "sin preferencia",
        "no tengo preferencia",
        "no aplica",
    }:
        return []
    return [
        item.strip(" \t-*")
        for item in re.split(r"[,;\n]", message)
        if item.strip(" \t-*")
    ]


def _salary(message: str) -> float | None:
    if message.strip().casefold() in {"sin minimo", "sin mínimo", "no", "ninguno"}:
        return None
    digits = re.sub(r"\D", "", message)
    return float(digits) if digits else None


def _channels(message: str) -> list[str]:
    normalized = message.casefold()
    normalized = (
        normalized.replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
    )
    selected = set()
    for alias, channel in CHANNEL_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", normalized):
            selected.add(channel)
    return sorted(selected)


def _record_answer(profile: UserProfile, message: str) -> str:
    step = profile.onboarding_step

    if step in {"target_roles", "skills", "locations", "work_modes"}:
        values = _items(message)
        if not values and step not in {"locations", "work_modes"}:
            return step
        setattr(profile, step, values)
    elif step == "seniority":
        profile.seniority = (
            None if message.strip().casefold() in {"cualquiera", "no", "sin preferencia"}
            else message.strip()
        )
    elif step == "notification_channels":
        selected = _channels(message)
        if not selected:
            return step
        profile.notification_channels = selected
    elif step == "minimum_salary":
        salary = _salary(message)
        if salary is None and message.strip().casefold() not in {
            "sin minimo",
            "sin mínimo",
            "no",
            "ninguno",
        }:
            return step
        profile.minimum_salary = salary
    else:
        return "complete"

    steps = list(PROMPTS)
    current_index = steps.index(step)
    return steps[current_index + 1]


def handle_profile_chat(
    profile: UserProfile | None,
    message: str,
) -> tuple[UserProfile, str]:
    if profile is None:
        profile = UserProfile(onboarding_step="target_roles")
        return profile, PROMPTS[profile.onboarding_step]

    if profile.onboarding_step == "complete":
        return profile, PROMPTS["complete"]

    next_step = _record_answer(profile, message)
    profile.onboarding_step = next_step
    return profile, PROMPTS[next_step]


def profile_to_dict(profile: UserProfile) -> dict[str, Any]:
    return {
        "target_roles": profile.target_roles or [],
        "skills": profile.skills or [],
        "locations": profile.locations or [],
        "base_location": profile.base_location,
        "seniority": profile.seniority,
        "work_modes": profile.work_modes or [],
        "minimum_salary": profile.minimum_salary,
        "notification_channels": profile.notification_channels or [],
        "minimum_match_score": profile.minimum_match_score,
        "onboarding_step": profile.onboarding_step,
    }
