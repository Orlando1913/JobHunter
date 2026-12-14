import truststore

truststore.inject_into_ssl()

import logging
import os
import unicodedata
from typing import Annotated, Any
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape

from fastapi import (
    APIRouter,
    FastAPI,
    BackgroundTasks,
    Body,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, Response
import ngrok_fastapi
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy.orm import Session
from dotenv import load_dotenv
from twilio.base.exceptions import TwilioRestException

from app.database import SessionLocal, engine, Base, ensure_sqlite_schema

# Models
from app.models.job import Job
from app.models.user import User
from app.models.notification_preference import NotificationPreference
from app.models.user_profile import UserProfile
from app.models.sent_job_channel import SentJobChannel

# Services
from app.services.scraper_service import fetch_jobs
from app.services.filter_service import filter_jobs
from app.services.matching_service import match_sort_key, score_job
from app.services.location_service import SUPPORTED_CITIES, find_city
from app.services.profile_chat_service import (
    current_prompt,
    handle_profile_chat,
    profile_to_dict,
)
from app.services.resume_parser import (
    MAX_RESUME_FILE_BYTES,
    ResumeParseError,
    ResumeTooLarge,
    UnsupportedResumeFormat,
    extract_resume_suggestions,
)
from app.services.job_identity import canonicalize_job_url
from app.services.notification_service import (
    notify_users,
    send_user_job_digest,
)
from app.services.auth_service import (
    associate_whatsapp_identity,
    authenticate_token,
    get_unique_user_for_phone,
    request_registration_code,
    request_login_code,
    revoke_token,
    verify_login_code,
    whatsapp_recipient,
)
from app.services.twilio_webhook_service import validate_twilio_signature
from app.services.whatsapp_service import send_whatsapp_with_delivery_tracking

# Scheduler
from app.scheduler.job_scheduler import start_scheduler, stop_scheduler

logger = logging.getLogger(__name__)

load_dotenv()

app = FastAPI()
twilio_webhook_app = FastAPI()
twilio_webhook_router = APIRouter()

ngrok_fastapi.attach(
    twilio_webhook_app,
    ngrok_fastapi.Config(
        port=8001,
        url=os.getenv("NGROK_DOMAIN") or None,
    ),
)


class ProfileInput(BaseModel):
    target_roles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    base_location: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=100),
    ] | None = None
    seniority: str | None = None
    work_modes: list[str] = Field(default_factory=list)
    minimum_salary: float | None = Field(default=None, ge=0)
    notification_channels: list[str] = Field(default_factory=list)
    minimum_match_score: int = Field(default=50, ge=0, le=100)

    @field_validator("base_location")
    @classmethod
    def validate_base_location(cls, value: str | None) -> str | None:
        if value is None or not value:
            return None
        city = find_city(value)
        if city is None:
            raise ValueError(
                "Choose a supported Colombian city to calculate distances"
            )
        return city


ResumeItems = Annotated[
    list[
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=120,
            ),
        ]
    ],
    Field(max_length=20),
]


class ResumeProfileInput(BaseModel):
    target_roles: ResumeItems | None = None
    skills: ResumeItems | None = None
    locations: ResumeItems | None = None
    seniority: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=100),
    ] | None = None


class ChatMessage(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class PhoneInput(BaseModel):
    phone_number: str = Field(min_length=8, max_length=32)


class RegistrationInput(BaseModel):
    email: str = Field(
        min_length=3,
        max_length=255,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )
    whatsapp_number: str = Field(min_length=8, max_length=32)
    telegram_chat_id: str | None = None


class VerifyCodeInput(PhoneInput):
    code: str = Field(pattern=r"^\d{6}$")


def _authenticated_user(db: Session, authorization: str | None) -> User:
    scheme, separator, token = (authorization or "").partition(" ")
    if scheme.casefold() != "bearer" or not separator or not token:
        raise HTTPException(
            status_code=401,
            detail="WhatsApp verification is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = authenticate_token(db, token)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Session is invalid or expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def _authorize_user_id(
    db: Session,
    user_id: int,
    authorization: str | None,
) -> User:
    user = _authenticated_user(db, authorization)
    if user.id != user_id:
        raise HTTPException(status_code=403, detail="Access denied")
    return user


def _twiml_message(message: str) -> Response:
    escaped_message = escape(message)
    return Response(
        content=f"<Response><Message>{escaped_message}</Message></Response>",
        media_type="application/xml",
    )


def _normalize_whatsapp_message(message: str) -> str:
    normalized = unicodedata.normalize("NFKD", message)
    without_accents = "".join(
        character
        for character in normalized
        if not unicodedata.combining(character)
    )
    words = "".join(
        character if character.isalnum() or character.isspace() else " "
        for character in without_accents.casefold()
    )
    return " ".join(words.split())


def _collect_and_store_jobs(
    db: Session,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    jobs = fetch_jobs()
    filtered = []
    seen_urls = set()
    new_jobs = []

    for job_data in filter_jobs(jobs):
        if not job_data.get("url"):
            continue
        job_data["url"] = canonicalize_job_url(job_data["url"])
        if job_data["url"] in seen_urls:
            continue
        seen_urls.add(job_data["url"])
        filtered.append(job_data)
        existing = db.query(Job).filter(Job.url == job_data["url"]).first()
        if existing:
            continue
        db.add(Job(
            title=job_data["title"],
            company=job_data["company"],
            location=job_data["location"],
            url=job_data["url"],
            description=job_data.get("description"),
            date_posted=job_data.get("date_posted"),
            salary=job_data.get("salary"),
            tags=job_data.get("tags", []),
        ))
        new_jobs.append(job_data)

    db.commit()
    return len(jobs), filtered, new_jobs


def _run_whatsapp_job_search(user_id: int) -> None:
    db: Session = SessionLocal()
    try:
        _, jobs, _ = _collect_and_store_jobs(db)
        result = send_user_job_digest(user_id, jobs)
        if result["status"] == "sent":
            return

        user = db.query(User).filter_by(id=user_id).first()
        if not user or not user.whatsapp_number:
            logger.warning(
                "WhatsApp search result could not be reported: user=%s",
                user_id,
            )
            return
        messages = {
            "no_new_jobs": "No encontré ofertas nuevas para enviarte. "
            "Inténtalo más tarde.",
            "whatsapp_unavailable": "No pude enviar las ofertas porque tu "
            "número de WhatsApp no está configurado.",
            "profile_missing": "Primero completa tu perfil en Jobhunter "
            "para recibir ofertas personalizadas.",
            "failed": "Encontré ofertas, pero Twilio no pudo enviarlas. "
            "Inténtalo más tarde.",
            "partial_failure": (
                f"Envié {result['sent_jobs']} ofertas; "
                f"quedaron {result['pending_jobs']} pendientes."
            ),
        }
        reply = messages.get(
            result["status"],
            "No pude completar la búsqueda. Inténtalo más tarde.",
        )
        send_whatsapp_with_delivery_tracking(
            reply,
            whatsapp_recipient(db, user.whatsapp_number),
        )
    except Exception:
        db.rollback()
        logger.exception("WhatsApp-triggered job search failed for user %s", user_id)
        try:
            user = db.query(User).filter_by(id=user_id).first()
            if user and user.whatsapp_number:
                send_whatsapp_with_delivery_tracking(
                    "No pude completar la búsqueda de empleos. "
                    "Inténtalo más tarde.",
                    whatsapp_recipient(db, user.whatsapp_number),
                )
        except Exception:
            logger.exception(
                "Could not report WhatsApp job-search failure for user %s",
                user_id,
            )
    finally:
        db.close()


# Crear todas las tablas (jobs, users, preferences)
Base.metadata.create_all(bind=engine)
ensure_sqlite_schema()


@app.get("/", response_class=HTMLResponse)
def assistant_home():
    page = """<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Jobhunter - Asistente laboral</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 760px; margin: 2rem auto; padding: 0 1rem; color: #172033; }
    form, #chat { border: 1px solid #d5dbea; border-radius: 12px; padding: 1rem; margin: 1rem 0; }
    label { display: block; margin: .7rem 0 .25rem; }
    input, select, button { font: inherit; padding: .65rem; }
    input, select { box-sizing: border-box; width: 100%; }
    textarea { box-sizing: border-box; font: inherit; padding: .65rem; width: 100%; }
    button { cursor: pointer; margin-top: .75rem; }
    #messages { min-height: 120px; max-height: 50vh; overflow-y: auto; }
    .message { padding: .7rem; margin: .5rem 0; border-radius: 8px; white-space: pre-wrap; background: #f0f3f9; }
    .user { background: #e5f4ec; }
    .job { border-top: 1px solid #d5dbea; padding: .8rem 0; }
    #status { color: #9b1c1c; }
    #cv-import { border-top: 1px solid #d5dbea; margin-top: 1rem; padding-top: 1rem; }
    #cv-status { min-height: 1.5rem; }
  </style>
</head>
<body>
  <h1>Asistente laboral</h1>
  <p>Cuéntame qué trabajo buscas. Crearé tu perfil y ordenaré las ofertas por compatibilidad.</p>
  <form id="account">
    <label for="email">Correo</label>
    <input id="email" type="email" required autocomplete="email">
    <label for="whatsapp">Número de WhatsApp con código de país</label>
    <input id="whatsapp" type="tel" required pattern="\\+[1-9][0-9]{7,14}" placeholder="+573001234567">
    <label for="telegram">Chat ID de Telegram (opcional)</label>
    <input id="telegram" type="text">
    <button type="submit">Crear perfil e iniciar</button>
  </form>
  <form id="resume">
    <label for="existing-phone">¿Ya tienes cuenta? Ingresa el teléfono asociado</label>
    <input id="existing-phone" type="tel" required pattern="\\+[1-9][0-9]{7,14}" placeholder="+573001234567">
    <button type="submit">Enviar código por WhatsApp</button>
  </form>
  <p id="status" role="status"></p>
  <form id="verify-code" hidden>
    <label for="code">Código de verificación de seis dígitos</label>
    <input id="code" type="text" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" required autocomplete="one-time-code">
    <button type="submit">Verificar y continuar</button>
    <button id="resend-code" type="button">Reenviar código</button>
    <button id="back-to-account" type="button">Volver</button>
  </form>
  <section id="chat" hidden>
    <button id="logout" type="button">Cerrar sesión</button>
    <section id="cv-import">
      <h2>Completa tu perfil desde tu CV</h2>
      <p>El archivo se analiza localmente y no se conserva en tu perfil. Revisa los datos sugeridos antes de aplicarlos.</p>
      <form id="cv-upload-form">
        <label for="cv-file">Selecciona tu CV (PDF o DOCX, máximo 5 MB)</label>
        <input id="cv-file" type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" required>
        <button type="submit">Analizar CV</button>
      </form>
      <p id="cv-status" role="status"></p>
      <form id="cv-preview-form" hidden>
        <p>Verifica los cargos, habilidades y ubicaciones. Las preferencias de modalidad, salario y notificaciones no se modifican.</p>
        <label for="cv-target-roles">Cargos sugeridos</label>
        <textarea id="cv-target-roles" rows="3"></textarea>
        <label for="cv-skills">Habilidades sugeridas</label>
        <textarea id="cv-skills" rows="4"></textarea>
        <label for="cv-locations">Ubicaciones sugeridas</label>
        <textarea id="cv-locations" rows="3"></textarea>
        <label for="cv-seniority">Nivel sugerido</label>
        <input id="cv-seniority" type="text" maxlength="100">
        <button type="submit">Aplicar al perfil</button>
        <button id="cv-cancel" type="button">Cancelar</button>
      </form>
    </section>
    <div id="messages" aria-live="polite"></div>
    <form id="reply">
      <label for="answer">Tu respuesta</label>
      <input id="answer" required maxlength="2000" autocomplete="off">
      <button type="submit">Enviar</button>
    </form>
  </section>
  <section id="recommendations" hidden>
    <h2 id="recommendations-title">Ofertas recomendadas</h2>
    <form id="base-location-form">
      <label for="base-location">Ciudad base para ordenar por cercanía (opcional)</label>
      <select id="base-location">
        <option value="">Sin ciudad base</option>
        <!--BASE_CITY_OPTIONS-->
      </select>
      <p>Distancias aproximadas en línea recta entre centros de ciudades. No se ocultan ofertas lejanas.</p>
      <button type="submit">Guardar ciudad base</button>
      <p id="base-location-status" role="status"></p>
    </form>
    <button id="search-now" type="button">Buscar empleos ahora</button>
    <div id="jobs"></div>
  </section>
  <script>
    const accountForm = document.querySelector("#account");
    const resumeForm = document.querySelector("#resume");
    const cvUploadForm = document.querySelector("#cv-upload-form");
    const cvPreviewForm = document.querySelector("#cv-preview-form");
    const verifyForm = document.querySelector("#verify-code");
    const replyForm = document.querySelector("#reply");
    const chat = document.querySelector("#chat");
    const status = document.querySelector("#status");
    const cvStatus = document.querySelector("#cv-status");
    const baseLocationForm = document.querySelector("#base-location-form");
    const baseLocationInput = document.querySelector("#base-location");
    const baseLocationStatus = document.querySelector("#base-location-status");
    const messages = document.querySelector("#messages");
    let sessionToken = sessionStorage.getItem("jobhunterToken") || "";
    let pendingPhone = "";
    let userId = null;
    let profileState = null;

    function addMessage(text, role) {
      const item = document.createElement("div");
      item.className = "message " + role;
      item.textContent = text;
      messages.appendChild(item);
      messages.scrollTop = messages.scrollHeight;
    }

    async function request(url, options = {}) {
      const headers = new Headers(options.headers || {});
      if (sessionToken) headers.set("Authorization", `Bearer ${sessionToken}`);
      const response = await fetch(url, {...options, headers});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "La solicitud no pudo completarse.");
      return body;
    }

    async function requestCode(phone) {
      pendingPhone = phone;
      const result = await request("/auth/whatsapp/request-code", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({phone_number: phone})
      });
      showCodeEntry(phone, result.message);
    }

    function showCodeEntry(phone, message) {
      pendingPhone = phone;
      accountForm.hidden = true;
      resumeForm.hidden = true;
      verifyForm.hidden = false;
      status.textContent = message;
      document.querySelector("#code").focus();
    }

    function listFromTextarea(value) {
      return value.split(String.fromCharCode(10))
        .flatMap(line => line.split(/[,;]/))
        .map(item => item.trim())
        .filter(Boolean);
    }

    function showResumePreview(suggestions) {
      const current = profileState || {};
      const values = {
        target_roles: suggestions.target_roles.length ? suggestions.target_roles : current.target_roles || [],
        skills: suggestions.skills.length ? suggestions.skills : current.skills || [],
        locations: suggestions.locations.length ? suggestions.locations : current.locations || [],
        seniority: suggestions.seniority || current.seniority || ""
      };
      document.querySelector("#cv-target-roles").value = values.target_roles.join(String.fromCharCode(10));
      document.querySelector("#cv-skills").value = values.skills.join(String.fromCharCode(10));
      document.querySelector("#cv-locations").value = values.locations.join(String.fromCharCode(10));
      document.querySelector("#cv-seniority").value = values.seniority;
      cvPreviewForm.hidden = false;
      cvStatus.textContent = "Revisa las sugerencias; el análisis automático puede equivocarse.";
    }

    async function startChat() {
      const state = await request(`/users/${userId}/chat/start`, {method: "POST"});
      profileState = state.profile;
      accountForm.hidden = true;
      resumeForm.hidden = true;
      verifyForm.hidden = true;
      chat.hidden = false;
      messages.replaceChildren();
      addMessage(state.reply, "assistant");
      if (state.complete) await loadRecommendations();
      else document.querySelector("#answer").focus();
    }

    async function sendChatMessage(message) {
      addMessage(message, "user");
      const result = await request(`/users/${userId}/chat`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({message})
      });
      profileState = result.profile;
      addMessage(result.reply, "assistant");
      if (result.complete) await loadRecommendations();
    }

    async function loadRecommendations(includeAll = false) {
      document.querySelector("#recommendations").hidden = false;
      baseLocationInput.value = profileState?.base_location || "";
      document.querySelector("#recommendations-title").textContent =
        includeAll ? "Empleos encontrados" : "Ofertas recomendadas";
      const container = document.querySelector("#jobs");
      container.replaceChildren();
      try {
        const allQuery = includeAll ? "&include_all=true" : "";
        const jobs = await request(
          `/jobs/recommended/${userId}?limit=500${allQuery}`
        );
        if (!jobs.length) {
          container.textContent = includeAll
            ? "Todavía no hay empleos encontrados."
            : "Aún no hay ofertas que alcancen tu compatibilidad mínima.";
          return;
        }
        const summary = document.createElement("p");
        summary.textContent = includeAll
          ? `${jobs.length} empleos encontrados, ordenados por afinidad y luego cercanía`
          : `${jobs.length} ofertas recomendadas`;
        container.appendChild(summary);
        for (const job of jobs) {
          const item = document.createElement("article");
          item.className = "job";
          const title = document.createElement("h3");
          title.textContent = `${job.title} — ${job.match.score}%`;
          const details = document.createElement("p");
          const distance = Number.isFinite(job.match.distance_km)
            ? ` · ~${Math.round(job.match.distance_km)} km desde ${job.match.distance_from}`
            : "";
          details.textContent = `${job.company} · ${job.location}${distance}`;
          const link = document.createElement("a");
          link.href = job.url;
          link.textContent = "Ver oferta";
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          item.append(title, details, link);
          container.appendChild(item);
        }
      } catch (error) {
        container.textContent = error.message;
      }
    }

    baseLocationForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      baseLocationStatus.textContent = "Guardando ciudad base…";
      try {
        profileState = await request(`/users/${userId}/profile`, {
          method: "PUT",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            ...profileState,
            base_location: baseLocationInput.value.trim() || null
          })
        });
        baseLocationStatus.textContent = profileState.base_location
          ? `Ciudad base guardada: ${profileState.base_location}.`
          : "Se quitó la ciudad base.";
        await loadRecommendations();
      } catch (error) {
        baseLocationStatus.textContent = error.message;
      }
    });

    accountForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      status.textContent = "";
      try {
        const phone = document.querySelector("#whatsapp").value;
        const result = await request("/users", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            email: document.querySelector("#email").value,
            whatsapp_number: phone,
            telegram_chat_id: document.querySelector("#telegram").value || null
          })
        });
        showCodeEntry(phone, result.message);
      } catch (error) {
        status.textContent = error.message;
      }
    });

    resumeForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      status.textContent = "";
      try {
        await requestCode(document.querySelector("#existing-phone").value);
      } catch (error) {
        status.textContent = error.message;
      }
    });

    verifyForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      status.textContent = "";
      try {
        const verification = await request("/auth/whatsapp/verify", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            phone_number: pendingPhone,
            code: document.querySelector("#code").value
          })
        });
        userId = verification.user_id;
        sessionToken = verification.access_token;
        sessionStorage.setItem("jobhunterUserId", String(userId));
        sessionStorage.setItem("jobhunterToken", sessionToken);
        document.querySelector("#code").value = "";
        await startChat();
      } catch (error) {
        status.textContent = error.message;
      }
    });

    cvUploadForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      cvStatus.textContent = "Analizando el CV en este equipo…";
      cvPreviewForm.hidden = true;
      try {
        const file = document.querySelector("#cv-file").files[0];
        const formData = new FormData();
        formData.append("file", file);
        const result = await request(
          `/users/${userId}/profile/resume/extract`,
          {method: "POST", body: formData}
        );
        showResumePreview(result.suggestions);
      } catch (error) {
        cvStatus.textContent = error.message;
      }
    });

    cvPreviewForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      cvStatus.textContent = "Actualizando el perfil…";
      try {
        const result = await request(
          `/users/${userId}/profile/resume/apply`,
          {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              target_roles: listFromTextarea(document.querySelector("#cv-target-roles").value),
              skills: listFromTextarea(document.querySelector("#cv-skills").value),
              locations: listFromTextarea(document.querySelector("#cv-locations").value),
              seniority: document.querySelector("#cv-seniority").value.trim() || null
            })
          }
        );
        profileState = result.profile;
        cvPreviewForm.hidden = true;
        cvStatus.textContent = "Perfil actualizado con los datos confirmados.";
        addMessage(result.reply, "assistant");
        if (result.complete) await loadRecommendations();
      } catch (error) {
        cvStatus.textContent = error.message;
      }
    });

    document.querySelector("#cv-cancel").addEventListener("click", () => {
      cvPreviewForm.hidden = true;
      cvStatus.textContent = "";
    });

    document.querySelector("#resend-code").addEventListener("click", async () => {
      try {
        await requestCode(pendingPhone);
      } catch (error) {
        status.textContent = error.message;
      }
    });

    document.querySelector("#back-to-account").addEventListener("click", () => {
      pendingPhone = "";
      document.querySelector("#code").value = "";
      verifyForm.hidden = true;
      accountForm.hidden = false;
      resumeForm.hidden = false;
      status.textContent = "";
    });

    replyForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = document.querySelector("#answer");
      const message = input.value.trim();
      if (!message) return;
      input.value = "";
      status.textContent = "";
      try {
        await sendChatMessage(message);
      } catch (error) {
        status.textContent = error.message;
      }
    });

    const searchButton = document.querySelector("#search-now");
    searchButton.addEventListener("click", async () => {
      searchButton.disabled = true;
      status.textContent = "Buscando ofertas nuevas…";
      try {
        const result = await request("/search", {method: "POST"});
        const digest = result.whatsapp_digest;
        let deliveryStatus = "La lista completa está en la app.";
        if (digest.status === "sent") {
          deliveryStatus = `Twilio aceptó ${digest.sent_jobs} ofertas en ${digest.sent_messages} mensajes de WhatsApp; revisa tu teléfono.`;
        } else if (digest.status === "partial_failure") {
          deliveryStatus = `WhatsApp envió ${digest.sent_jobs} ofertas; quedaron ${digest.pending_jobs} pendientes. La lista está en la app.`;
        } else if (digest.status === "failed") {
          deliveryStatus = "No se pudo enviar WhatsApp. La lista está disponible en la app; revisa la configuración y los logs.";
        } else if (digest.status === "whatsapp_unavailable") {
          deliveryStatus = "No hay un número de WhatsApp configurado para esta cuenta. La lista está en la app.";
        } else if (digest.status === "no_new_jobs") {
          deliveryStatus = "No hay empleos nuevos para enviar por WhatsApp.";
        } else if (digest.status === "profile_missing") {
          deliveryStatus = "Completa tu perfil para recibir recomendaciones por WhatsApp.";
        }
        status.textContent = `Búsqueda terminada: ${result.filtered} empleos encontrados (${result.new_jobs_saved} nuevos). ${deliveryStatus}`;
        await loadRecommendations(true);
        document.querySelector("#recommendations").scrollIntoView({
          behavior: "smooth",
          block: "start"
        });
      } catch (error) {
        status.textContent = error.message;
      } finally {
        searchButton.disabled = false;
      }
    });

    document.querySelector("#logout").addEventListener("click", async () => {
      let logoutMessage = "Sesión cerrada.";
      try {
        await request("/auth/logout", {method: "POST"});
      } catch {
        logoutMessage = "Se cerró la sesión local, pero no se pudo invalidar la sesión en el servidor.";
      }
      sessionToken = "";
      userId = null;
      sessionStorage.removeItem("jobhunterUserId");
      sessionStorage.removeItem("jobhunterToken");
      chat.hidden = true;
      document.querySelector("#recommendations").hidden = true;
      accountForm.hidden = false;
      resumeForm.hidden = false;
      verifyForm.hidden = true;
      messages.replaceChildren();
      status.textContent = logoutMessage;
    });

    async function resumeChat() {
      const savedId = Number(sessionStorage.getItem("jobhunterUserId"));
      if (!sessionToken || !Number.isInteger(savedId) || savedId < 1) return;
      try {
        const account = await request("/users/me");
        userId = account.id;
        const state = await request(`/users/${userId}/chat`);
        profileState = state.profile;
        accountForm.hidden = true;
        resumeForm.hidden = true;
        verifyForm.hidden = true;
        chat.hidden = false;
        addMessage(state.reply, "assistant");
        if (state.complete) await loadRecommendations();
      } catch {
        sessionToken = "";
        userId = null;
        sessionStorage.removeItem("jobhunterUserId");
        sessionStorage.removeItem("jobhunterToken");
        status.textContent = "La sesión venció. Solicita un nuevo código por WhatsApp.";
      }
    }

    resumeChat();
  </script>
</body>
</html>"""
    city_options = "".join(
        f'<option value="{escape(city)}">{escape(city)}</option>'
        for city in SUPPORTED_CITIES
    )
    return page.replace("<!--BASE_CITY_OPTIONS-->", city_options)


# =========================
# JOB ENDPOINTS
# =========================

@app.get("/search")
@app.post("/search")
def search_jobs(authorization: str | None = Header(default=None)):
    db: Session = SessionLocal()
    try:
        user = _authenticated_user(db, authorization)
        scraped_count, filtered, new_jobs = _collect_and_store_jobs(db)
        for job_data in new_jobs:
            notify_users(job_data, whatsapp_digest_user_id=user.id)
        whatsapp_digest = send_user_job_digest(user.id, filtered)
        return {
            "scraped": scraped_count,
            "filtered": len(filtered),
            "new_jobs_saved": len(new_jobs),
            "whatsapp_digest": whatsapp_digest,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        logger.exception("Manual job search failed")
        raise HTTPException(status_code=502, detail="Job sources could not be processed")
    finally:
        db.close()


@app.get("/jobs")
def get_jobs():
    db: Session = SessionLocal()
    try:
        jobs = db.query(Job).order_by(Job.id.desc()).all()
        return [
            {
                "id": job.id,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "url": job.url,
                "published_at": job.published_at,
                "date_posted": job.date_posted,
                "salary": job.salary,
                "tags": job.tags or [],
            }
            for job in jobs
        ]
    finally:
        db.close()


@app.get("/jobs/recommended/{user_id}")
def get_recommended_jobs(
    user_id: int,
    limit: int = 500,
    authorization: str | None = Header(default=None),
    include_all: bool = False,
):
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 500")

    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        if not profile:
            raise HTTPException(status_code=409, detail="Complete a job profile first")

        ranked_jobs = []
        for job in db.query(Job).all():
            job_data = {
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "url": job.url,
                "description": job.description,
                "salary": job.salary,
                "tags": job.tags or [],
            }
            match = score_job(job_data, profile)
            if include_all or match["score"] >= profile.minimum_match_score:
                ranked_jobs.append({**job_data, "match": match})

        ranked_jobs.sort(key=lambda item: match_sort_key(item["match"]))
        return ranked_jobs[:limit]
    finally:
        db.close()


# =========================
# USER ENDPOINTS (MULTIUSUARIO)
# =========================

@app.post("/users", status_code=202)
def create_user(payload: RegistrationInput):
    db: Session = SessionLocal()
    try:
        request_registration_code(
            db,
            payload.email,
            payload.whatsapp_number,
            payload.telegram_chat_id,
        )
        return {
            "message": (
                "Si los datos son válidos, enviaremos un código por WhatsApp. "
                "Si ya tienes cuenta, el código te permitirá ingresar."
            )
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.error("WhatsApp registration is not configured (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="WhatsApp verification is not configured",
        ) from None
    except Exception as exc:
        raise _whatsapp_delivery_http_exception(
            exc,
            "Could not send registration code",
            "Could not deliver the verification code",
        ) from None
    finally:
        db.close()


@app.post("/auth/whatsapp/request-code", status_code=202)
def request_whatsapp_code(payload: PhoneInput):
    db: Session = SessionLocal()
    try:
        request_login_code(db, payload.phone_number)
        return {
            "message": "Si el número corresponde a una cuenta, enviaremos un código por WhatsApp."
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.error("WhatsApp authentication is not configured (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="WhatsApp verification is not configured",
        ) from None
    except Exception as exc:
        raise _whatsapp_delivery_http_exception(
            exc,
            "Could not send WhatsApp verification code",
            "Could not deliver the verification code",
        ) from None
    finally:
        db.close()


@app.post("/auth/whatsapp/verify")
def verify_whatsapp_code(payload: VerifyCodeInput):
    db: Session = SessionLocal()
    try:
        try:
            result = verify_login_code(
                db,
                payload.phone_number,
                payload.code,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError:
            raise HTTPException(
                status_code=503,
                detail="WhatsApp verification is not configured",
            ) from None
        if not result:
            raise HTTPException(
                status_code=401,
                detail="The code is invalid or expired",
            )

        user, token = result
        return {
            "user_id": user.id,
            "access_token": token,
            "token_type": "bearer",
            "expires_in": 7 * 24 * 60 * 60,
        }
    finally:
        db.close()


@twilio_webhook_router.post(
    "/webhooks/twilio/whatsapp",
    include_in_schema=False,
)
async def twilio_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
):
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    account_sid = os.getenv("TWILIO_ACCOUNT_SID")
    public_url = os.getenv("TWILIO_WEBHOOK_PUBLIC_URL")
    if not auth_token or not account_sid or not public_url:
        logger.error("Twilio WhatsApp webhook is missing configuration")
        raise HTTPException(
            status_code=503,
            detail="Twilio webhook is not configured",
        )

    try:
        body = (await request.body()).decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="Invalid webhook body") from None
    parameters = dict(parse_qsl(body, keep_blank_values=True))
    signature = request.headers.get("X-Twilio-Signature", "")
    if not signature or not validate_twilio_signature(
        auth_token,
        public_url,
        parameters,
        signature,
    ):
        logger.warning("Rejected Twilio WhatsApp webhook: invalid signature")
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")
    if parameters.get("AccountSid") != account_sid:
        logger.warning("Rejected Twilio WhatsApp webhook: account SID mismatch")
        raise HTTPException(status_code=403, detail="Unexpected Twilio account")

    sender_address = parameters.get("From", "")
    whatsapp_id = parameters.get("WaId", "")
    if not sender_address.startswith("whatsapp:") or not whatsapp_id:
        logger.warning("Twilio WhatsApp webhook did not include a valid sender")
        return _twiml_message(
            "No pude identificar este número de WhatsApp. "
            "Verifica tu cuenta e inténtalo de nuevo."
        )

    message = parameters.get("Body", "").strip()
    normalized_message = _normalize_whatsapp_message(message)
    if normalized_message == "vincular":
        db: Session = SessionLocal()
        try:
            linked = associate_whatsapp_identity(db, whatsapp_id, sender_address)
            if not linked:
                logger.warning("Twilio WhatsApp identity could not be linked")
                return _twiml_message(
                    "No pudimos vincular este WhatsApp. "
                    "Verifica el número e inténtalo de nuevo."
                )
            return _twiml_message(
                "WhatsApp vinculado a Jobhunter. "
                "Ya puedes solicitar tu código OTP y conversar por aquí."
            )
        except ValueError:
            logger.warning(
                "Twilio WhatsApp webhook included an invalid WhatsApp ID"
            )
            return _twiml_message(
                "No pudimos vincular este WhatsApp. "
                "Verifica el número e inténtalo de nuevo."
            )
        except Exception:
            db.rollback()
            logger.exception("Could not save Twilio WhatsApp identity")
            raise HTTPException(
                status_code=500,
                detail="Could not process Twilio message",
            ) from None
        finally:
            db.close()

    db: Session = SessionLocal()
    try:
        user = get_unique_user_for_phone(db, whatsapp_id)
        if not user:
            return _twiml_message(
                "No encuentro una cuenta de Jobhunter asociada a este número. "
                "Crea tu perfil en la app usando este mismo número de WhatsApp."
            )
        if not associate_whatsapp_identity(db, whatsapp_id, sender_address):
            return _twiml_message(
                "No pude vincular este número de WhatsApp a tu cuenta. "
                "Contacta al equipo de Jobhunter."
            )

        profile = db.query(UserProfile).filter_by(user_id=user.id).first()
        if normalized_message in {
            "ayuda",
            "menu",
            "hola",
            "hola buenas",
            "hola buenos dias",
            "hola buenas tardes",
            "hola buenas noches",
            "hola como estas",
            "hi",
            "hello",
            "buenas",
            "buen dia",
            "buenos dias",
            "buenas tardes",
            "buenas noches",
            "saludos",
            "que tal",
            "como estas",
        }:
            profile_status = (
                "Tu perfil está completo."
                if profile and profile.onboarding_step == "complete"
                else "Podemos completar tu perfil ahora."
            )
            return _twiml_message(
                f"Hola, soy Jobhunter. {profile_status}\n\n"
                "Escribe «actualizar perfil» para completar tus preferencias, "
                "«buscar empleos» para recibir ofertas o «ayuda» para ver "
                "estas opciones."
            )

        if normalized_message in {
            "actualizar perfil",
            "completar perfil",
            "editar perfil",
        }:
            if not profile:
                profile = UserProfile(user_id=user.id)
                db.add(profile)
            profile.onboarding_step = "target_roles"
            db.commit()
            return _twiml_message(
                "Vamos a actualizar tu perfil. "
                + current_prompt(profile)[0]
            )

        if normalized_message in {
            "buscar",
            "buscar empleo",
            "buscar empleos",
            "ofertas",
            "mis ofertas",
        }:
            if not profile or profile.onboarding_step != "complete":
                if not profile:
                    profile = UserProfile(user_id=user.id)
                    db.add(profile)
                    db.commit()
                return _twiml_message(
                    "Completemos primero tu perfil para personalizar la búsqueda. "
                    + current_prompt(profile)[0]
                )
            background_tasks.add_task(_run_whatsapp_job_search, user.id)
            return _twiml_message(
                "Estoy buscando ofertas compatibles. "
                "Te enviaré los resultados por este chat en unos momentos."
            )

        if not message:
            return _twiml_message(
                "Envíame un mensaje de texto. Escribe «ayuda» para ver opciones."
            )

        if not profile:
            profile = UserProfile(user_id=user.id)
            db.add(profile)
            db.flush()
            if normalized_message in {
                "buenas",
                "buenos dias",
                "buenas tardes",
            }:
                reply, _ = current_prompt(profile)
            else:
                profile, reply = handle_profile_chat(profile, message)
        else:
            profile, reply = handle_profile_chat(profile, message)
        db.commit()
        if profile.onboarding_step == "complete":
            reply += (
                "\n\nEscribe «buscar empleos» para recibir ofertas "
                "o «actualizar perfil» para cambiar tus preferencias."
            )
        return _twiml_message(reply)
    except ValueError:
        db.rollback()
        logger.warning("Twilio WhatsApp webhook included an invalid WhatsApp ID")
        return _twiml_message(
            "No pude procesar el número de WhatsApp asociado a tu cuenta."
        )
    except Exception:
        db.rollback()
        logger.exception("Could not process inbound Jobhunter WhatsApp message")
        raise HTTPException(
            status_code=500,
            detail="Could not process Twilio message",
        ) from None
    finally:
        db.close()


app.include_router(twilio_webhook_router)
twilio_webhook_app.include_router(twilio_webhook_router)


@app.post("/auth/logout")
def logout(authorization: str | None = Header(default=None)):
    db: Session = SessionLocal()
    try:
        _authenticated_user(db, authorization)
        _, _, token = (authorization or "").partition(" ")
        revoke_token(db, token)
        return {"message": "Logged out"}
    finally:
        db.close()


@app.post("/users/{user_id}/preferences")
def add_preference(
    user_id: int,
    keyword: str = Body(...),
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        if not keyword.strip():
            raise HTTPException(status_code=422, detail="Keyword cannot be empty")

        pref = NotificationPreference(user_id=user_id, keyword=keyword.strip())
        db.add(pref)
        db.commit()
        return {"message": "Preference added"}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@app.get("/users/me")
def get_current_user_info(authorization: str | None = Header(default=None)):
    db: Session = SessionLocal()
    try:
        user = _authenticated_user(db, authorization)
        return {"id": user.id, "email": user.email}
    finally:
        db.close()


@app.put("/users/{user_id}/profile")
def update_user_profile(
    user_id: int,
    payload: ProfileInput,
    authorization: str | None = Header(default=None),
):
    allowed_channels = {"telegram", "whatsapp", "email"}
    invalid_channels = set(payload.notification_channels) - allowed_channels
    if invalid_channels:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported notification channels: {', '.join(sorted(invalid_channels))}",
        )

    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        if not profile:
            profile = UserProfile(user_id=user_id)
            db.add(profile)

        updates = payload.model_dump()
        if "base_location" not in payload.model_fields_set:
            updates.pop("base_location")
        for field, value in updates.items():
            setattr(profile, field, value)
        profile.onboarding_step = "complete"
        db.commit()
        db.refresh(profile)
        return profile_to_dict(profile)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@app.get("/users/{user_id}/profile")
def get_user_profile(
    user_id: int,
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        if not profile:
            raise HTTPException(status_code=404, detail="Profile not found")
        return profile_to_dict(profile)
    finally:
        db.close()


@app.post("/users/{user_id}/profile/resume/extract")
async def extract_user_resume(
    user_id: int,
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        content = await file.read(MAX_RESUME_FILE_BYTES + 1)
        try:
            suggestions = extract_resume_suggestions(file.filename or "", content)
        except UnsupportedResumeFormat as error:
            raise HTTPException(status_code=415, detail=str(error)) from error
        except ResumeTooLarge as error:
            raise HTTPException(status_code=413, detail=str(error)) from error
        except ResumeParseError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"suggestions": suggestions}
    finally:
        await file.close()
        db.close()


@app.post("/users/{user_id}/profile/resume/apply")
def apply_resume_profile(
    user_id: int,
    payload: ResumeProfileInput,
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        user = _authorize_user_id(db, user_id, authorization)
        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            raise HTTPException(status_code=422, detail="No CV fields were provided")

        profile = db.query(UserProfile).filter_by(user_id=user.id).first()
        if not profile:
            profile = UserProfile(user_id=user.id)
            db.add(profile)
            db.flush()

        for field, value in updates.items():
            if field in {"target_roles", "skills", "locations"}:
                setattr(profile, field, value or [])
            else:
                setattr(profile, field, value)

        if profile.onboarding_step in {
            "target_roles",
            "skills",
            "locations",
            "seniority",
        }:
            profile.onboarding_step = next(
                (
                    field
                    for field in ("target_roles", "skills", "locations", "seniority")
                    if not getattr(profile, field)
                ),
                "work_modes",
            )

        db.commit()
        db.refresh(profile)
        reply, complete = current_prompt(profile)
        return {
            "reply": reply,
            "complete": complete,
            "profile": profile_to_dict(profile),
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@app.post("/users/{user_id}/chat/start")
def start_profile_chat(
    user_id: int,
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        if not profile:
            profile = UserProfile(
                user_id=user_id,
                onboarding_step="target_roles",
            )
            db.add(profile)
            db.commit()
            db.refresh(profile)
        reply, complete = current_prompt(profile)
        return {
            "reply": reply,
            "complete": complete,
            "profile": profile_to_dict(profile),
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@app.post("/users/{user_id}/chat")
def profile_chat(
    user_id: int,
    payload: ChatMessage,
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        if not profile:
            raise HTTPException(
                status_code=409,
                detail="Start the profile chat before sending an answer",
            )
        profile, reply = handle_profile_chat(profile, payload.message)
        db.commit()
        db.refresh(profile)
        return {
            "reply": reply,
            "complete": profile.onboarding_step == "complete",
            "profile": profile_to_dict(profile),
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@app.get("/users/{user_id}/chat")
def get_profile_chat_state(
    user_id: int,
    authorization: str | None = Header(default=None),
):
    db: Session = SessionLocal()
    try:
        _authorize_user_id(db, user_id, authorization)
        profile = db.query(UserProfile).filter_by(user_id=user_id).first()
        reply, complete = current_prompt(profile)
        return {"reply": reply, "complete": complete}
    finally:
        db.close()


@app.get("/test-whatsapp")
def test_whatsapp():
    from app.services.whatsapp_service import send_whatsapp_with_delivery_tracking

    test_number = os.getenv("TEST_WHATSAPP_TO")
    if not test_number:
        raise HTTPException(
            status_code=503,
            detail="Set TEST_WHATSAPP_TO in the local environment to enable this test",
        )

    jobs = fetch_jobs()

    if not jobs:
        return {"status": "no jobs found", "sent": False}

    # Construimos mensaje con lista de jobs
    message = "🚀 *Jobs encontrados:*\n\n"

    for job in jobs[:5]:  # limitamos a 5 para no hacer mensaje gigante
        message += f"""💼 {job.get('title')}
🏢 {job.get('company')}
📍 {job.get('location')}
🔗 {job.get('url')}

"""

    try:
        message_sid = send_whatsapp_with_delivery_tracking(message, test_number)
    except Exception as exc:
        logger.exception("WhatsApp test delivery failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="WhatsApp delivery failed; check server logs and Twilio configuration",
        ) from None

    return {
        "status": "sent",
        "message_sid": message_sid,
        "jobs_found": len(jobs),
        "jobs_preview": jobs[:5]
    }

# =========================
# START SCHEDULER
# =========================

def _whatsapp_delivery_http_exception(
    exc: Exception,
    operation: str,
    generic_detail: str,
) -> HTTPException:
    if isinstance(exc, TwilioRestException) and exc.code == 63038:
        logger.warning("Twilio daily WhatsApp message limit reached during %s", operation)
        return HTTPException(
            status_code=503,
            detail=(
                "Twilio alcanzó el límite diario de mensajes de WhatsApp de esta cuenta. "
                "Vuelve a intentarlo cuando se renueve la cuota."
            ),
        )

    logger.exception("%s (%s)", operation, type(exc).__name__)
    return HTTPException(status_code=502, detail=generic_detail)


@app.on_event("startup")
def startup_event():
    Base.metadata.create_all(bind=engine)  # 👈 crea tablas
    ensure_sqlite_schema()                 # 👈 actualiza columnas
    start_scheduler()


@app.on_event("shutdown")
def shutdown_event():
    stop_scheduler()