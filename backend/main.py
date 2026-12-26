"""FastAPI application entry point for VidyaAI (Web + Mobile PWA + Academic Agent API)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .docx_export import markdown_to_docx_bytes
from .drive_sync import build_folder_url, parse_drive_folder_ref, sync_drive_folder
from .excel_export import markdown_to_xlsx_bytes
from .extractor import chunk_text, detect_unit_label, extract_text_from_bytes
from .latex_utils import convert_latex_in_text
from .schedule import (
    assemble_teaching_diary_markdown,
    build_teaching_calendar_summary,
    build_unit_allocation_plan,
    build_weekly_plan_schedule,
    extract_unit_numbers,
    find_extraneous_units,
    parse_compact_diary_rows,
)
from .llm import (
    LLMNotConfiguredError,
    PROVIDER_CONFIGS,
    build_chat_system_prompt,
    build_document_prompts,
    build_offline_grounded_reply,
    build_quiz_prompts,
    expand_query_to_english,
    generate_text,
    parse_quiz_json,
    quiz_to_markdown,
)
from .rag import format_context_block, retrieve_chunks, unique_citations
from .storage import (
    delete_artifact,
    delete_document,
    delete_setting,
    get_artifact,
    get_chunks,
    get_corpus_stats,
    get_document,
    get_document_preview,
    get_setting,
    init_db,
    list_artifacts,
    list_documents,
    replace_drive_documents,
    save_artifact,
    set_setting,
    update_artifact_metadata,
    upsert_uploaded_document,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _effective_key(setting_name: str, env_name: str) -> tuple[str, str]:
    """Return (key_value, source) prioritizing Settings override then env var."""
    stored = (get_setting(setting_name) or "").strip()
    if stored:
        return stored, "settings"
    env_val = (os.environ.get(env_name) or "").strip()
    if env_val:
        return env_val, "env"
    return "", "none"


def _effective_provider_config() -> dict[str, str]:
    provider = (get_setting("llm_provider") or os.environ.get("LLM_PROVIDER") or "groq").strip().lower()
    if provider not in PROVIDER_CONFIGS:
        provider = "groq"
    model = (get_setting("llm_model") or os.environ.get("LLM_MODEL") or "").strip()
    if not model:
        model = PROVIDER_CONFIGS[provider]["default_model"]
    groq_key, groq_src = _effective_key("groq_api_key", "GROQ_API_KEY")
    or_key, or_src = _effective_key("openrouter_api_key", "OPENROUTER_API_KEY")
    drive_key, drive_src = _effective_key("drive_api_key", "GOOGLE_DRIVE_API_KEY")
    return {
        "provider": provider,
        "model": model,
        "groq_api_key": groq_key,
        "groq_key_source": groq_src,
        "openrouter_api_key": or_key,
        "openrouter_key_source": or_src,
        "drive_api_key": drive_key,
        "drive_key_source": drive_src,
    }


_SESSION_SECRET = os.environ.get("SESSION_SECRET") or secrets.token_hex(32)
_TOKEN_TTL_SECONDS = 12 * 3600
_PIN_FAIL_WINDOW_SECONDS = 300
_PIN_MAX_FAILS = 5
_pin_failures: dict[str, list[float]] = {}


def _hash_pin(pin: str) -> str:
    return hashlib.sha256(f"vidyaai-pin:{pin}".encode("utf-8")).hexdigest()


def _effective_teacher_pin_hash() -> tuple[str, str]:
    """Return (sha256_hash, source) prioritizing Settings override then TEACHER_PIN env var."""
    stored = (get_setting("teacher_pin_hash") or "").strip()
    if stored:
        return stored, "settings"
    env_pin = (os.environ.get("TEACHER_PIN") or "").strip()
    if env_pin:
        return _hash_pin(env_pin), "env"
    return "", ""


def _signing_key(pin_hash: str) -> bytes:
    """Bind session signatures to the active PIN hash so rotating/clearing the PIN revokes tokens."""
    return hashlib.sha256(f"{_SESSION_SECRET}:{pin_hash}".encode("utf-8")).digest()


def _issue_teacher_token(pin_hash: str) -> str:
    payload = {"role": "teacher", "exp": int(time.time()) + _TOKEN_TTL_SECONDS}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).rstrip(b"=")
    sig = base64.urlsafe_b64encode(
        hmac.new(_signing_key(pin_hash), body, hashlib.sha256).digest()
    ).rstrip(b"=")
    return f"{body.decode('ascii')}.{sig.decode('ascii')}"


def _is_valid_teacher_token(token: str | None, pin_hash: str) -> bool:
    if not token or not pin_hash or "." not in token:
        return False
    parts = token.strip().split(".", 1)
    if len(parts) != 2:
        return False
    body_b64, sig_b64 = parts
    expected_sig = base64.urlsafe_b64encode(
        hmac.new(_signing_key(pin_hash), body_b64.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    if not hmac.compare_digest(sig_b64, expected_sig):
        return False
    try:
        padded = body_b64 + "=" * (-len(body_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        return payload.get("role") == "teacher" and int(payload.get("exp") or 0) > int(time.time())
    except Exception:
        return False


def _is_teacher_authenticated(
    pin_header: str | None = None,
    token_header: str | None = None,
) -> bool:
    """Return True if no PIN is configured, OR caller holds a valid teacher token or PIN."""
    pin_hash, _ = _effective_teacher_pin_hash()
    if not pin_hash:
        return True
    if _is_valid_teacher_token(token_header, pin_hash):
        return True
    if pin_header and hmac.compare_digest(_hash_pin(pin_header.strip()), pin_hash):
        return True
    return False


def _verify_teacher_pin(
    pin_header: str | None = None,
    token_header: str | None = None,
) -> None:
    """Enforce Teacher PIN/token authentication on protected endpoints whenever a PIN is set."""
    if not _is_teacher_authenticated(pin_header, token_header):
        raise HTTPException(
            status_code=403,
            detail="Teacher access locked. Please unlock Teacher Mode with your PIN.",
        )


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if fwd:
        return fwd
    return request.client.host if request.client else "unknown"


def _check_pin_rate_limit(ip: str) -> None:
    now = time.time()
    recent = [ts for ts in _pin_failures.get(ip, []) if now - ts < _PIN_FAIL_WINDOW_SECONDS]
    _pin_failures[ip] = recent
    if len(recent) >= _PIN_MAX_FAILS:
        wait_s = max(1, int(_PIN_FAIL_WINDOW_SECONDS - (now - recent[0])))
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed PIN attempts. Try again in {wait_s} seconds.",
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # Optional zero-touch auto-sync when DEFAULT_DRIVE_FOLDER_ID env var is configured
    default_folder = (os.environ.get("DEFAULT_DRIVE_FOLDER_ID") or "").strip()
    stats = get_corpus_stats()
    if default_folder and stats["indexed_documents"] == 0:
        logger.info("Auto-syncing DEFAULT_DRIVE_FOLDER_ID on startup...")
        try:
            cfg = _effective_provider_config()
            result = await sync_drive_folder(default_folder, api_key=cfg["drive_api_key"] or None)
            replace_drive_documents(result["folder_id"], result["documents"])
            set_setting("drive_folder_id", result["folder_id"])
            set_setting("drive_folder_url", result["folder_url"])
            set_setting("drive_folder_name", result["folder_name"])
            set_setting("drive_last_synced", datetime.now(timezone.utc).isoformat())
            if not get_setting("course_title"):
                set_setting("course_title", result["folder_name"])
            logger.info(
                "Startup Drive sync complete: %d indexed, %d chunks",
                result["indexed_count"],
                result["total_chunks"],
            )
        except Exception as exc:
            logger.warning("Startup Drive auto-sync skipped: %s", exc)
    yield


app = FastAPI(
    title="VidyaAI — Academic Study & Teaching Agent",
    description=(
        "Multilingual (English, Telugu, Hindi) Teacher & Student AI agent powered by "
        "Google Drive course materials and free Groq / OpenRouter models."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---- Request Schemas ----

class SettingsUpdate(BaseModel):
    course_title: str | None = None
    drive_folder_url: str | None = None
    llm_provider: Literal["groq", "openrouter"] | None = None
    llm_model: str | None = None
    groq_api_key: str | None = None
    openrouter_api_key: str | None = None
    drive_api_key: str | None = None
    clear_groq_key: bool = False
    clear_openrouter_key: bool = False
    clear_drive_key: bool = False
    teacher_pin: str | None = None
    clear_teacher_pin: bool = False


class DriveSyncRequest(BaseModel):
    folder_url: str | None = None


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    mode: Literal["student", "teacher"] = "student"
    language: Literal["en", "te", "hi"] = "en"
    source_doc_ids: list[str] = Field(default_factory=list)
    history: list[ChatMessage] = Field(default_factory=list)


class QuizRequest(BaseModel):
    topic: str = ""
    question_types: list[str] = Field(default_factory=lambda: ["mcq"])
    num_questions: int = Field(default=5, ge=1, le=30)
    difficulty: Literal["easy", "medium", "hard", "mixed"] = "medium"
    bloom_level: str = "Mixed"
    marks_per_question: int = Field(default=1, ge=1, le=20)
    language: Literal["en", "te", "hi"] = "en"
    mode: Literal["student", "teacher"] = "student"
    source_doc_ids: list[str] = Field(default_factory=list)
    custom_instructions: str = ""
    save_to_library: bool = True


class DocumentGenRequest(BaseModel):
    doc_type: Literal[
        "qa_bank",
        "teaching_notes",
        "teaching_diary",
        "curricular_plan",
        "assignment",
        "custom",
    ] = "teaching_notes"
    title: str = ""
    topic: str = ""
    custom_type_label: str = ""
    duration_or_length: str = ""
    audience_level: str = ""
    extra_instructions: str = ""
    language: Literal["en", "te", "hi"] = "en"
    source_doc_ids: list[str] = Field(default_factory=list)
    # Teaching Diary structured scheduling fields
    syllabus_doc_ids: list[str] = Field(default_factory=list)
    timetable_doc_ids: list[str] = Field(default_factory=list)
    holiday_doc_ids: list[str] = Field(default_factory=list)
    start_date: str = ""
    end_date: str = ""
    class_days: list[str] = Field(default_factory=list)
    timetable_text: str = ""
    non_working_days_text: str = ""
    num_weeks: int = Field(default=16, ge=12, le=18)
    hours_per_week: int = Field(default=4, ge=1, le=20)
    save_to_library: bool = True


class DocxExportRequest(BaseModel):
    title: str = "VidyaAI Document"
    markdown: str = ""


class SchedulePreviewRequest(BaseModel):
    doc_type: str = "teaching_diary"
    start_date: str = ""
    end_date: str = ""
    class_days: list[str] = Field(default_factory=list)
    timetable_text: str = ""
    timetable_doc_ids: list[str] = Field(default_factory=list)
    non_working_days_text: str = ""
    holiday_doc_ids: list[str] = Field(default_factory=list)
    num_weeks: int = Field(default=16, ge=12, le=18)
    hours_per_week: int = Field(default=4, ge=1, le=20)


class TeacherAuthRequest(BaseModel):
    pin: str = ""


class ArtifactShareRequest(BaseModel):
    share_with_students: bool = False


class TestLLMRequest(BaseModel):
    provider: Literal["groq", "openrouter"] | None = None
    model: str | None = None
    api_key: str | None = None


# ---- Health, Auth & Config ----

@app.get("/api/health")
async def health() -> dict[str, Any]:
    stats = get_corpus_stats()
    return {"status": "ok", "stats": stats}


@app.get("/api/auth/status")
async def get_auth_status(
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    pin_hash, pin_src = _effective_teacher_pin_hash()
    return {
        "teacher_pin_enabled": bool(pin_hash),
        "teacher_pin_source": pin_src,
        "teacher_unlocked": _is_teacher_authenticated(x_teacher_pin, x_teacher_token),
    }


@app.post("/api/auth/teacher")
async def unlock_teacher_mode(
    payload: TeacherAuthRequest,
    request: Request,
) -> dict[str, Any]:
    pin_hash, pin_src = _effective_teacher_pin_hash()
    if not pin_hash:
        return {
            "unlocked": True,
            "pin_required": False,
            "token": "",
            "expires_in": 0,
        }
    ip = _client_ip(request)
    _check_pin_rate_limit(ip)
    candidate = (payload.pin or "").strip()
    if not candidate or not hmac.compare_digest(_hash_pin(candidate), pin_hash):
        _pin_failures.setdefault(ip, []).append(time.time())
        raise HTTPException(status_code=403, detail="Incorrect Teacher PIN. Please try again.")
    _pin_failures.pop(ip, None)
    token = _issue_teacher_token(pin_hash)
    return {
        "unlocked": True,
        "pin_required": True,
        "pin_source": pin_src,
        "token": token,
        "expires_in": _TOKEN_TTL_SECONDS,
    }


@app.get("/api/config")
async def get_config(
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    cfg = _effective_provider_config()
    stats = get_corpus_stats()
    pin_hash, pin_src = _effective_teacher_pin_hash()
    return {
        "course_title": get_setting("course_title") or "VidyaAI Course Hub",
        "drive_folder_id": get_setting("drive_folder_id") or "",
        "drive_folder_url": get_setting("drive_folder_url") or "",
        "drive_folder_name": get_setting("drive_folder_name") or "",
        "drive_last_synced": get_setting("drive_last_synced") or "",
        "llm_provider": cfg["provider"],
        "llm_model": cfg["model"],
        "providers": PROVIDER_CONFIGS,
        "groq_configured": bool(cfg["groq_api_key"]),
        "groq_key_source": cfg["groq_key_source"],
        "openrouter_configured": bool(cfg["openrouter_api_key"]),
        "openrouter_key_source": cfg["openrouter_key_source"],
        "drive_api_key_configured": bool(cfg["drive_api_key"]),
        "drive_api_key_source": cfg["drive_key_source"],
        "teacher_pin_enabled": bool(pin_hash),
        "teacher_pin_source": pin_src,
        "teacher_unlocked": _is_teacher_authenticated(x_teacher_pin, x_teacher_token),
        "stats": stats,
    }


@app.put("/api/settings")
async def update_settings(
    payload: SettingsUpdate,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)

    if payload.course_title is not None:
        set_setting("course_title", payload.course_title.strip() or "VidyaAI Course Hub")

    if payload.drive_folder_url is not None:
        raw = payload.drive_folder_url.strip()
        if raw:
            folder_id, resource_key = parse_drive_folder_ref(raw)
            set_setting("drive_folder_id", folder_id)
            set_setting("drive_folder_url", build_folder_url(folder_id, resource_key))
        else:
            delete_setting("drive_folder_id")
            delete_setting("drive_folder_url")
            delete_setting("drive_folder_name")

    if payload.llm_provider is not None:
        set_setting("llm_provider", payload.llm_provider)

    if payload.llm_model is not None:
        if payload.llm_model.strip():
            set_setting("llm_model", payload.llm_model.strip())
        else:
            delete_setting("llm_model")

    if payload.clear_groq_key:
        delete_setting("groq_api_key")
    elif payload.groq_api_key and payload.groq_api_key.strip():
        set_setting("groq_api_key", payload.groq_api_key.strip())

    if payload.clear_openrouter_key:
        delete_setting("openrouter_api_key")
    elif payload.openrouter_api_key and payload.openrouter_api_key.strip():
        set_setting("openrouter_api_key", payload.openrouter_api_key.strip())

    if payload.clear_drive_key:
        delete_setting("drive_api_key")
    elif payload.drive_api_key and payload.drive_api_key.strip():
        set_setting("drive_api_key", payload.drive_api_key.strip())

    new_token: str | None = None
    if payload.clear_teacher_pin:
        delete_setting("teacher_pin_hash")
        new_token = ""
    elif payload.teacher_pin and payload.teacher_pin.strip():
        pin_hash = _hash_pin(payload.teacher_pin.strip())
        set_setting("teacher_pin_hash", pin_hash)
        new_token = _issue_teacher_token(pin_hash)

    cfg_resp = await get_config(
        x_teacher_pin=x_teacher_pin,
        x_teacher_token=(new_token if new_token is not None else x_teacher_token),
    )
    if new_token is not None:
        cfg_resp["teacher_token"] = new_token
    return cfg_resp


@app.post("/api/settings/test-llm")
async def test_llm_connection(
    payload: TestLLMRequest,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    cfg = _effective_provider_config()
    provider = payload.provider or cfg["provider"]
    model = (payload.model or cfg["model"] or PROVIDER_CONFIGS[provider]["default_model"]).strip()
    groq_key = payload.api_key.strip() if (payload.api_key and provider == "groq") else cfg["groq_api_key"]
    or_key = payload.api_key.strip() if (payload.api_key and provider == "openrouter") else cfg["openrouter_api_key"]

    try:
        res = await generate_text(
            [{"role": "user", "content": "Reply with exactly: VidyaAI connection OK"}],
            primary_provider=provider,
            primary_model=model,
            groq_api_key=groq_key if provider == "groq" else "",
            openrouter_api_key=or_key if provider == "openrouter" else "",
            temperature=0.0,
            max_tokens=512,
        )
        return {"ok": True, "provider": res["provider"], "model": res["model"], "reply": res["text"]}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---- Google Drive Sync & Sources ----

@app.post("/api/drive/sync")
async def api_sync_drive(
    payload: DriveSyncRequest,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    raw_folder = (payload.folder_url or get_setting("drive_folder_url") or get_setting("drive_folder_id") or "").strip()
    if not raw_folder:
        raise HTTPException(status_code=400, detail="Please enter a Google Drive folder URL or ID first.")

    cfg = _effective_provider_config()
    try:
        result = await sync_drive_folder(raw_folder, api_key=cfg["drive_api_key"] or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Drive sync failed")
        raise HTTPException(status_code=502, detail=f"Google Drive sync failed: {exc}") from exc

    if result["total_found"] == 0:
        hint = (
            " This looks like an older folder ID — paste the full share URL including ?resourcekey=..."
            if result["folder_id"].startswith("0B") and "resourcekey=" not in raw_folder.lower()
            else ""
        )
        raise HTTPException(
            status_code=400,
            detail=(
                f"Found 0 readable files inside '{result['folder_name']}'. "
                "Verify the folder is shared as 'Anyone with the link → Viewer', contains supported "
                f"documents (or pick a specific course subfolder).{hint}"
            ),
        )

    replace_drive_documents(result["folder_id"], result["documents"])
    now = datetime.now(timezone.utc).isoformat()
    set_setting("drive_folder_id", result["folder_id"])
    set_setting("drive_folder_url", result["folder_url"])
    set_setting("drive_folder_name", result["folder_name"])
    set_setting("drive_last_synced", now)
    if result["folder_name"] and get_setting("course_title") in (None, "", "VidyaAI Course Hub"):
        set_setting("course_title", result["folder_name"])

    summary_docs = [
        {k: v for k, v in d.items() if k != "chunks"} | {"chunk_count": len(d["chunks"])}
        for d in result["documents"]
    ]
    return {
        "folder_id": result["folder_id"],
        "folder_name": result["folder_name"],
        "folder_url": result["folder_url"],
        "last_synced": now,
        "total_found": result["total_found"],
        "indexed_count": result["indexed_count"],
        "skipped_count": result["skipped_count"],
        "error_count": result["error_count"],
        "total_chunks": result["total_chunks"],
        "truncated": bool(result.get("truncated", False)),
        "max_files": int(result.get("max_files", 250)),
        "documents": summary_docs,
        "stats": get_corpus_stats(),
    }


@app.post("/api/sources/upload")
async def upload_source(
    file: UploadFile = File(...),
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    filename = Path(file.filename or "document.txt").name
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds the 20 MB limit.")

    try:
        text = await asyncio.to_thread(extract_text_from_bytes, data, filename, file.content_type)
        chunks = chunk_text(text)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse '{filename}': {exc}") from exc

    if not chunks:
        raise HTTPException(
            status_code=400,
            detail=f"No readable text found inside '{filename}'.",
        )

    doc = upsert_uploaded_document(
        {
            "name": filename,
            "mime_type": file.content_type or "application/octet-stream",
            "unit_label": detect_unit_label(filename),
            "size_bytes": len(data),
            "char_count": len(text),
            "chunks": chunks,
            "status": "indexed",
            "error_message": None,
        }
    )
    return {"document": doc, "stats": get_corpus_stats()}


@app.get("/api/sources")
async def api_list_sources() -> dict[str, Any]:
    return {"documents": list_documents(), "stats": get_corpus_stats()}


@app.get("/api/sources/{doc_id}/preview")
async def api_preview_source(doc_id: str) -> dict[str, Any]:
    doc = get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    return {"document": doc, "preview": get_document_preview(doc_id, max_chars=10000)}


@app.delete("/api/sources/{doc_id}")
async def api_delete_source(
    doc_id: str,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    if not delete_document(doc_id):
        raise HTTPException(status_code=404, detail="Document not found.")
    return {"deleted": doc_id, "stats": get_corpus_stats()}


# ---- Grounded Chat ----

@app.post("/api/chat")
async def api_chat(payload: ChatRequest) -> dict[str, Any]:
    cfg = _effective_provider_config()
    course_title = get_setting("course_title") or "your course"

    extra_kw = await expand_query_to_english(
        payload.message,
        payload.language,
        primary_provider=cfg["provider"],
        primary_model=cfg["model"],
        groq_api_key=cfg["groq_api_key"],
        openrouter_api_key=cfg["openrouter_api_key"],
    )

    chunks = retrieve_chunks(
        payload.message,
        doc_ids=payload.source_doc_ids or None,
        top_k=8,
        extra_keywords=extra_kw,
    )
    citations = unique_citations(chunks)
    context_block = format_context_block(chunks, max_total_chars=11000)

    # Graceful offline fallback if no free API key is configured
    if not cfg["groq_api_key"] and not cfg["openrouter_api_key"]:
        return {
            "reply": build_offline_grounded_reply(payload.message, chunks, payload.language),
            "citations": citations,
            "provider": "offline",
            "model": "source-search",
            "offline": True,
        }

    system_prompt = build_chat_system_prompt(
        payload.mode,
        payload.language,
        course_title,
        has_context=bool(chunks),
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for h in payload.history[-6:]:
        messages.append({"role": h.role, "content": h.content[:2000]})

    user_content = payload.message
    if context_block:
        user_content = (
            f"GOOGLE DRIVE COURSE EXCERPTS:\n{context_block}\n\n"
            f"---\nUSER QUESTION ({payload.mode.upper()} MODE):\n{payload.message}"
        )
    messages.append({"role": "user", "content": user_content})

    try:
        res = await generate_text(
            messages,
            primary_provider=cfg["provider"],
            primary_model=cfg["model"],
            groq_api_key=cfg["groq_api_key"],
            openrouter_api_key=cfg["openrouter_api_key"],
            temperature=0.3 if payload.mode == "student" else 0.45,
            max_tokens=2200,
        )
        return {
            "reply": res["text"],
            "citations": citations,
            "provider": res["provider"],
            "model": res["model"],
            "offline": False,
        }
    except LLMNotConfiguredError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ---- Quiz & Academic Document Generators ----

@app.post("/api/generate/quiz")
async def api_generate_quiz(
    payload: QuizRequest,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    cfg = _effective_provider_config()
    if not cfg["groq_api_key"] and not cfg["openrouter_api_key"]:
        raise HTTPException(
            status_code=400,
            detail=(
                "Please configure a free Groq or OpenRouter API key in "
                "Teacher Mode → Settings (or via GROQ_API_KEY / OPENROUTER_API_KEY env var) "
                "to generate quizzes."
            ),
        )

    course_title = get_setting("course_title") or "Course"
    query_str = payload.topic.strip() or "key concepts definitions formulas important questions"
    extra_kw = await expand_query_to_english(
        query_str,
        payload.language,
        primary_provider=cfg["provider"],
        primary_model=cfg["model"],
        groq_api_key=cfg["groq_api_key"],
        openrouter_api_key=cfg["openrouter_api_key"],
    )
    chunks = _retrieve_balanced_chunks(
        query_str,
        payload.source_doc_ids,
        top_k=max(10, len(payload.source_doc_ids) * 3),
        extra_keywords=extra_kw,
    )
    citations = unique_citations(chunks)
    context_block = format_context_block(chunks, max_total_chars=12500)

    messages = build_quiz_prompts(
        topic=payload.topic,
        question_types=payload.question_types,
        num_questions=payload.num_questions,
        difficulty=payload.difficulty,
        bloom_level=payload.bloom_level,
        marks_per_question=payload.marks_per_question,
        language=payload.language,
        course_title=course_title,
        context_block=context_block,
        custom_instructions=payload.custom_instructions,
    )

    fallback_title = f"{course_title} Quiz" + (f" — {payload.topic}" if payload.topic else "")
    max_tokens = min(8000, max(3500, payload.num_questions * 500))
    try:
        res = await generate_text(
            messages,
            primary_provider=cfg["provider"],
            primary_model=cfg["model"],
            groq_api_key=cfg["groq_api_key"],
            openrouter_api_key=cfg["openrouter_api_key"],
            temperature=0.35,
            max_tokens=max_tokens,
            json_mode=True,
            validator=lambda txt: parse_quiz_json(txt, fallback_title=fallback_title),
        )
        quiz = res["validated"]
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Quiz generation failed: {exc}") from exc

    markdown = quiz_to_markdown(quiz)
    source_names = [c["name"] for c in citations if c.get("name")]

    artifact = None
    if payload.save_to_library:
        artifact = save_artifact(
            doc_type="quiz",
            title=quiz["title"],
            topic=payload.topic,
            language=payload.language,
            mode=(
                payload.mode
                if _is_teacher_authenticated(x_teacher_pin, x_teacher_token)
                else "student"
            ),
            source_names=source_names,
            content_markdown=markdown,
            content_json=quiz,
            metadata={
                "num_questions": len(quiz["questions"]),
                "difficulty": payload.difficulty,
                "question_types": payload.question_types,
                "provider": res["provider"],
                "model": res["model"],
            },
        )

    return {
        "quiz": quiz,
        "markdown": markdown,
        "citations": citations,
        "provider": res["provider"],
        "model": res["model"],
        "artifact": artifact,
    }


def _merge_unique_ids(*lists: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for lst in lists:
        for item in lst or []:
            val = (item or "").strip()
            if val and val not in seen:
                seen.add(val)
                out.append(val)
    return out


class ExcelExportRequest(BaseModel):
    title: str = "VidyaAI Document"
    markdown: str = ""
    doc_type: str = ""


def _unit_sort_key(doc: dict[str, Any]) -> tuple[int, int, int, str]:
    """Sort documents strictly in academic unit order: Syllabus -> Unit 1.1..1.4 -> Unit 2.1 -> ... -> Lab."""
    name = (doc.get("name") or doc.get("doc_name") or "").strip()
    unit_lbl = (doc.get("unit_label") or "").strip()
    hay = f"{unit_lbl} {name}"
    lower = hay.lower()

    if "syllabus" in lower:
        return (0, 0, 0, name.lower())
    m = re.search(r"(?:unit|chapter|module)[\s._-]*(\d+)(?:\.(\d+))?", lower)
    if m:
        major = int(m.group(1))
        minor = int(m.group(2)) if m.group(2) else 0
        return (1, major, minor, name.lower())
    if "lab" in lower or "experiment" in lower or "practical" in lower:
        return (2, 0, 0, name.lower())
    if "time" in lower and "table" in lower:
        return (3, 0, 0, name.lower())
    return (4, 0, 0, name.lower())


def _sort_doc_ids_by_unit(doc_ids: list[str]) -> list[str]:
    docs_with_id = []
    for did in doc_ids:
        doc = get_document(did)
        docs_with_id.append((did, _unit_sort_key(doc or {"name": did})))
    docs_with_id.sort(key=lambda pair: pair[1])
    return [pair[0] for pair in docs_with_id]


def _read_docs_text(doc_ids: list[str], max_per_doc: int = 5000, sort_by_unit: bool = False) -> str:
    ordered_ids = _sort_doc_ids_by_unit(doc_ids) if sort_by_unit else doc_ids
    blocks: list[str] = []
    for did in ordered_ids:
        doc = get_document(did)
        if not doc:
            continue
        txt = get_document_preview(did, max_chars=max_per_doc)
        if txt.strip():
            unit = f" | {doc['unit_label']}" if doc.get("unit_label") else ""
            blocks.append(f"[{doc['name']}{unit}]\n{txt.strip()}")
    return "\n\n---\n\n".join(blocks)


def _select_doc_excerpt_in_order(
    doc_id: str,
    query_hint: str,
    max_chars: int,
) -> str:
    """Return full doc text when it fits; otherwise keep matching subject chunks + neighbors in order."""
    chunks = get_chunks([doc_id])
    if not chunks:
        return ""
    chunks.sort(key=lambda ch: int(ch.get("chunk_index") or 0))
    full_text = "\n\n".join((ch.get("content") or "").strip() for ch in chunks if (ch.get("content") or "").strip())
    if len(full_text) <= max_chars:
        return full_text

    # Score chunks against the requested subject/topic (e.g., "Data Science") so multi-subject
    # syllabus PDFs don't lose the target course past the first few pages.
    q_tokens = set(re.findall(r"[a-zA-Z0-9\u0900-\u097f\u0c00-\u0c7f]+", (query_hint or "").lower()))
    stop = {
        "the", "and", "for", "with", "from", "teaching", "diary", "curricular", "plan",
        "syllabus", "unit", "units", "course", "subject", "notes", "semester", "paper",
        "odd", "even", "all", "selected", "materials", "overview", "key", "concepts",
        "undergraduate", "diploma", "students", "standard", "comprehensive", "length",
    }
    q_tokens = {t for t in q_tokens if len(t) > 2 and t not in stop}
    q_phrase = re.sub(r"\s+", " ", (query_hint or "").lower()).strip()

    chosen_indices: list[int] = []
    if q_tokens:
        scores: list[tuple[float, int]] = []
        for idx, ch in enumerate(chunks):
            txt_l = (ch.get("content") or "").lower()
            score = 0.0
            if len(q_phrase) >= 4 and q_phrase in txt_l:
                score += 8.0
            for tok in q_tokens:
                hits = txt_l.count(tok)
                if hits:
                    score += min(4.0, hits * 1.5)
            if score > 0:
                scores.append((score, idx))
        if scores:
            scores.sort(key=lambda pair: pair[0], reverse=True)
            selected_set: set[int] = set()
            used = 0
            # Pull top matching chunks along with their immediate next chunk (continuations of unit lists)
            for _, idx in scores:
                for cand in (idx, idx + 1):
                    if cand < 0 or cand >= len(chunks) or cand in selected_set:
                        continue
                    piece_len = len((chunks[cand].get("content") or "").strip())
                    if selected_set and used + piece_len + 2 > max_chars:
                        continue
                    selected_set.add(cand)
                    used += piece_len + 2
                if used >= max_chars:
                    break
            chosen_indices = sorted(selected_set)

    if chosen_indices:
        parts = [(chunks[i].get("content") or "").strip() for i in chosen_indices]
        return "\n\n".join(p for p in parts if p)[:max_chars]

    # Fallback: preserve opening content + unit headings throughout the document
    return full_text[:max_chars]


def _read_relevant_docs_text(
    doc_ids: list[str],
    *,
    query_hint: str = "",
    max_total_chars: int = 12000,
    max_per_doc: int = 12000,
    sort_by_unit: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    """Read selected documents fairly in unit order with subject-aware excerpting."""
    ordered_ids = _sort_doc_ids_by_unit(doc_ids) if sort_by_unit else doc_ids
    valid_ids = [did for did in ordered_ids if get_document(did)]
    if not valid_ids:
        return "", []

    per_doc_budget = min(max_per_doc, max(800, max_total_chars // len(valid_ids)))
    blocks: list[str] = []
    docs_used: list[dict[str, Any]] = []
    total_used = 0
    for did in valid_ids:
        doc = get_document(did)
        if not doc:
            continue
        remaining = max_total_chars - total_used
        if remaining < 300 and blocks:
            break
        budget = min(per_doc_budget, remaining) if blocks else min(max_per_doc, max_total_chars)
        txt = _select_doc_excerpt_in_order(did, query_hint, max_chars=budget)
        if txt.strip():
            unit = f" | {doc['unit_label']}" if doc.get("unit_label") else ""
            block = f"[{doc['name']}{unit}]\n{txt.strip()}"
            blocks.append(block)
            docs_used.append(doc)
            total_used += len(block) + 7
    return "\n\n---\n\n".join(blocks), docs_used


def _retrieve_balanced_chunks(
    query_str: str,
    doc_ids: list[str],
    top_k: int,
    extra_keywords: str,
    sort_by_unit: bool = False,
) -> list[dict[str, Any]]:
    """Retrieve evenly across multiple explicitly selected sources so no selected file is ignored."""
    ordered_ids = _sort_doc_ids_by_unit(doc_ids) if (sort_by_unit and doc_ids) else doc_ids
    if not ordered_ids or len(ordered_ids) == 1:
        chunks = retrieve_chunks(
            query_str,
            doc_ids=ordered_ids or None,
            top_k=top_k,
            extra_keywords=extra_keywords,
        )
    else:
        per_doc_k = max(2, min(5, (top_k + len(ordered_ids) - 1) // len(ordered_ids)))
        chunks = []
        for did in ordered_ids:
            chunks.extend(
                retrieve_chunks(query_str, doc_ids=[did], top_k=per_doc_k, extra_keywords=extra_keywords)
            )
        chunks = chunks[: max(top_k, len(ordered_ids) * 2)]

    if sort_by_unit:
        chunks.sort(key=lambda ch: (_unit_sort_key(ch), int(ch.get("chunk_index") or 0)))
    return chunks


@app.post("/api/schedule/preview")
async def api_schedule_preview(
    payload: SchedulePreviewRequest,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    tt_extra = _read_docs_text(payload.timetable_doc_ids, max_per_doc=4000) if payload.timetable_doc_ids else ""
    combined_tt = "\n".join(p for p in [payload.timetable_text, tt_extra] if p.strip())
    holiday_extra = _read_docs_text(payload.holiday_doc_ids, max_per_doc=5000) if payload.holiday_doc_ids else ""
    combined_holidays = "\n".join(p for p in [payload.non_working_days_text, holiday_extra] if p.strip())
    if payload.doc_type == "curricular_plan":
        return build_weekly_plan_schedule(
            start_date_str=payload.start_date,
            end_date_str=payload.end_date,
            num_weeks=payload.num_weeks,
            hours_per_week=payload.hours_per_week,
            timetable_text=combined_tt,
            class_days=payload.class_days,
            non_working_text=combined_holidays,
        )
    cal = build_teaching_calendar_summary(
        start_date_str=payload.start_date,
        end_date_str=payload.end_date,
        timetable_text=combined_tt,
        class_days=payload.class_days,
        non_working_text=combined_holidays,
    )
    return cal


@app.post("/api/export/docx")
async def api_export_docx(payload: DocxExportRequest) -> Response:
    safe_title = (payload.title or "VidyaAI Document").strip()
    slug = "".join(c if c.isalnum() or c in ("-", "_") else "-" for c in safe_title.lower()).strip("-") or "vidyaai-document"
    docx_bytes = markdown_to_docx_bytes(safe_title, payload.markdown)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{slug[:60]}.docx"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/export/xlsx")
async def api_export_xlsx(payload: ExcelExportRequest) -> Response:
    safe_title = (payload.title or "VidyaAI Document").strip()
    slug = "".join(c if c.isalnum() or c in ("-", "_") else "-" for c in safe_title.lower()).strip("-") or "vidyaai-document"
    xlsx_bytes = markdown_to_xlsx_bytes(safe_title, payload.markdown, doc_type=payload.doc_type)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{slug[:60]}.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/generate/document")
async def api_generate_document(
    payload: DocumentGenRequest,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    cfg = _effective_provider_config()
    if not cfg["groq_api_key"] and not cfg["openrouter_api_key"]:
        raise HTTPException(
            status_code=400,
            detail=(
                "Please configure a free Groq or OpenRouter API key in "
                "Teacher Mode → Settings (or via GROQ_API_KEY / OPENROUTER_API_KEY env var) "
                "to generate academic documents."
            ),
        )

    course_title = get_setting("course_title") or "Course"
    query_str = " ".join(
        p for p in [payload.topic, payload.title, payload.custom_type_label, payload.extra_instructions] if p
    ).strip() or "syllabus overview units key concepts"

    extra_kw = await expand_query_to_english(
        query_str,
        payload.language,
        primary_provider=cfg["provider"],
        primary_model=cfg["model"],
        groq_api_key=cfg["groq_api_key"],
        openrouter_api_key=cfg["openrouter_api_key"],
    )

    is_diary = payload.doc_type == "teaching_diary"
    is_curricular = payload.doc_type == "curricular_plan"
    is_ordered_plan = is_diary or is_curricular
    subject_hint = " ".join(p for p in [payload.topic, payload.title] if p).strip()

    # Avoid duplicating explicitly selected syllabus files in both context_block and syllabus section
    ref_ids = (
        [i for i in payload.source_doc_ids if i not in set(payload.syllabus_doc_ids)]
        if (is_ordered_plan and payload.syllabus_doc_ids)
        else _merge_unique_ids(payload.source_doc_ids, payload.syllabus_doc_ids)
    )

    chunks: list[dict[str, Any]] = []
    context_block = ""
    citations: list[dict[str, Any]] = []
    if is_ordered_plan:
        # When teacher selects specific reference sources for a Teaching Diary / Curricular Plan,
        # read every selected source in strict unit order (subject-aware if docs are large).
        if ref_ids:
            ref_budget = 6500 if payload.syllabus_doc_ids else 12000
            context_block, ref_docs = _read_relevant_docs_text(
                ref_ids,
                query_hint=subject_hint,
                max_total_chars=ref_budget,
                max_per_doc=ref_budget,
                sort_by_unit=True,
            )
            citations.extend(
                {
                    "doc_id": d["id"],
                    "name": d["name"],
                    "unit_label": d.get("unit_label"),
                    "source_url": d.get("source_url"),
                    "excerpt": "",
                }
                for d in ref_docs
            )
        elif not payload.syllabus_doc_ids:
            chunks = _retrieve_balanced_chunks(
                query_str,
                [],
                top_k=12,
                extra_keywords=extra_kw,
                sort_by_unit=True,
            )
            citations = unique_citations(chunks)
            context_block = format_context_block(chunks, max_total_chars=12000)
    else:
        chunks = _retrieve_balanced_chunks(
            query_str,
            ref_ids,
            top_k=12,
            extra_keywords=extra_kw,
            sort_by_unit=False,
        )
        citations = unique_citations(chunks)
        context_block = format_context_block(chunks, max_total_chars=12000)

    all_citation_ids = _merge_unique_ids(
        payload.source_doc_ids,
        payload.syllabus_doc_ids,
        payload.timetable_doc_ids,
        payload.holiday_doc_ids,
    )
    cited_ids = {c["doc_id"] for c in citations}
    for extra_id in all_citation_ids:
        if extra_id not in cited_ids:
            doc = get_document(extra_id)
            if doc:
                citations.append({
                    "doc_id": extra_id,
                    "name": doc["name"],
                    "unit_label": doc.get("unit_label"),
                    "source_url": doc.get("source_url"),
                    "excerpt": "",
                })
                cited_ids.add(extra_id)

    # Structured schedule assembly for Teaching Diary & 12-18 week Curricular Plan
    diary_schedule_block = ""
    diary_sessions: list[dict[str, str]] = []
    diary_skipped: list[dict[str, str]] = []
    has_syllabus_text = False
    syl_text = ""
    planned_week_count = 0
    if is_ordered_plan:
        parts: list[str] = []
        if payload.syllabus_doc_ids:
            syl_budget = 9500 if ref_ids else 12500
            syl_text, _ = _read_relevant_docs_text(
                payload.syllabus_doc_ids,
                query_hint=subject_hint,
                max_total_chars=syl_budget,
                max_per_doc=syl_budget,
                sort_by_unit=True,
            )
            if syl_text:
                has_syllabus_text = True
                parts.append(f"### SYLLABUS SOURCES (STRICTLY FOLLOW THESE UNITS/TOPICS ONLY)\n{syl_text}")

        tt_file_text = _read_docs_text(payload.timetable_doc_ids, max_per_doc=3000) if payload.timetable_doc_ids else ""
        if payload.timetable_text.strip() or tt_file_text:
            tt_joined = "\n\n".join(p for p in [payload.timetable_text.strip(), tt_file_text] if p)
            parts.append(f"### TIMETABLE\n{tt_joined}")

        hol_file_text = _read_docs_text(payload.holiday_doc_ids, max_per_doc=3000) if payload.holiday_doc_ids else ""
        combined_holidays = "\n".join(p for p in [payload.non_working_days_text.strip(), hol_file_text] if p)
        combined_tt = "\n".join(p for p in [payload.timetable_text, tt_file_text] if p)

        if is_curricular:
            wk = build_weekly_plan_schedule(
                start_date_str=payload.start_date,
                end_date_str=payload.end_date,
                num_weeks=payload.num_weeks,
                hours_per_week=payload.hours_per_week,
                timetable_text=combined_tt,
                class_days=payload.class_days,
                non_working_text=combined_holidays,
            )
            planned_week_count = int(wk.get("week_count") or 0)
            if wk["prompt_block"]:
                parts.append(f"### WEEKLY SCHEDULE ({wk['week_count']} WEEKS)\n{wk['prompt_block']}")
        else:
            cal = build_teaching_calendar_summary(
                start_date_str=payload.start_date,
                end_date_str=payload.end_date,
                timetable_text=combined_tt,
                class_days=payload.class_days,
                non_working_text=combined_holidays,
            )
            diary_sessions = cal.get("sessions") or []
            diary_skipped = cal.get("skipped") or []
            if diary_sessions:
                parts.append(
                    f"### SESSION COUNT\nTotal valid teaching sessions to plan: {len(diary_sessions)} "
                    f"(numbered 1 through {len(diary_sessions)}). Dates, weekdays, periods, and holidays "
                    "will be attached automatically — output ONLY the session plan lines in ascending Unit order."
                )
            elif cal["prompt_block"]:
                parts.append(f"### COMPUTED WORKING CALENDAR\n{cal['prompt_block']}")

        if not diary_sessions and (hol_file_text or payload.non_working_days_text.strip()):
            raw_hol = "\n\n".join(p for p in [payload.non_working_days_text.strip(), hol_file_text] if p)
            parts.append(f"### RAW HOLIDAYS / NON-WORKING / ON-DUTY NOTES\n{raw_hol}")
        diary_schedule_block = "\n\n".join(parts)

    # Detect exact unit numbers present in the selected syllabus/sources so the LLM cannot invent extra units
    detected_units: list[int] = []
    max_unit_num = 0
    if is_ordered_plan:
        combined_source_text = "\n\n".join(p for p in [syl_text, context_block] if p)
        detected_units = extract_unit_numbers(combined_source_text)
        if len(detected_units) >= 2:
            max_unit_num = max(detected_units)
            alloc_total = len(diary_sessions) if (is_diary and diary_sessions) else planned_week_count
            alloc_label = "session" if is_diary else "week"
            alloc_block = build_unit_allocation_plan(detected_units, alloc_total, item_label=alloc_label)
            if alloc_block:
                diary_schedule_block = (
                    f"{diary_schedule_block}\n\n{alloc_block}"
                    if diary_schedule_block
                    else alloc_block
                )

    compact_count = len(diary_sessions) if (is_diary and diary_sessions) else 0
    messages = build_document_prompts(
        doc_type=payload.doc_type,
        title=payload.title,
        topic=payload.topic,
        custom_type_label=payload.custom_type_label,
        extra_instructions=payload.extra_instructions,
        duration_or_length=payload.duration_or_length,
        audience_level=payload.audience_level,
        language=payload.language,
        course_title=course_title,
        context_block=context_block,
        diary_schedule_block=diary_schedule_block,
        compact_diary_count=compact_count,
        has_syllabus_text=has_syllabus_text,
        max_unit_num=max_unit_num,
    )

    if is_diary:
        max_tokens = min(5000, max(3200, compact_count * 52 + 900)) if compact_count else 5200
    elif is_curricular:
        max_tokens = 5500
    else:
        max_tokens = 4096

    validator = None
    if compact_count > 0:
        min_required = max(1, min(compact_count, int(compact_count * 0.7)))

        def _validate_diary(raw_text: str) -> dict[int, dict[str, str]]:
            parsed_rows = parse_compact_diary_rows(raw_text, expected_count=compact_count)
            if len(parsed_rows) < min_required:
                raise ValueError(
                    f"Model returned only {len(parsed_rows)} of {compact_count} teaching diary sessions."
                )
            if max_unit_num > 0:
                extras = find_extraneous_units(
                    "\n".join(r.get("unit", "") for r in parsed_rows.values()),
                    max_unit_num,
                )
                if extras:
                    extra_lbl = ", ".join(f"Unit {u}" for u in extras)
                    raise ValueError(
                        f"Output invented extraneous unit(s) ({extra_lbl}) beyond syllabus Unit {max_unit_num}."
                    )
            return parsed_rows

        validator = _validate_diary
    elif is_ordered_plan and max_unit_num > 0:
        def _validate_unit_cap(raw_text: str) -> str:
            extras = find_extraneous_units(raw_text, max_unit_num)
            if extras:
                extra_lbl = ", ".join(f"Unit {u}" for u in extras)
                raise ValueError(
                    f"Output invented extraneous unit(s) ({extra_lbl}) beyond syllabus Unit {max_unit_num}."
                )
            return raw_text

        validator = _validate_unit_cap

    try:
        res = await generate_text(
            messages,
            primary_provider=cfg["provider"],
            primary_model=cfg["model"],
            groq_api_key=cfg["groq_api_key"],
            openrouter_api_key=cfg["openrouter_api_key"],
            temperature=0.15 if is_ordered_plan else 0.35,
            max_tokens=max_tokens,
            reject_truncated=is_ordered_plan,
            validator=validator,
            total_budget_seconds=78.0,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Document generation failed: {exc}") from exc

    doc_label = (
        payload.custom_type_label.strip()
        if payload.doc_type == "custom" and payload.custom_type_label.strip()
        else payload.doc_type.replace("_", " ").title()
    )
    final_title = payload.title.strip() or f"{doc_label}" + (f" — {payload.topic}" if payload.topic else "")
    source_names = [c["name"] for c in citations if c.get("name")]

    final_markdown = (
        assemble_teaching_diary_markdown(
            title=final_title,
            sessions=diary_sessions,
            skipped=diary_skipped,
            llm_text=res["text"],
            course_title=course_title,
        )
        if compact_count > 0
        else res["text"]
    )

    artifact = None
    if payload.save_to_library:
        artifact = save_artifact(
            doc_type=payload.doc_type,
            title=final_title,
            topic=payload.topic,
            language=payload.language,
            mode="teacher",
            source_names=source_names,
            content_markdown=final_markdown,
            metadata={
                "custom_type_label": payload.custom_type_label,
                "duration_or_length": payload.duration_or_length,
                "audience_level": payload.audience_level,
                "provider": res["provider"],
                "model": res["model"],
                "session_count": compact_count or None,
            },
        )

    return {
        "title": final_title,
        "doc_type": payload.doc_type,
        "markdown": final_markdown,
        "plain_markdown": convert_latex_in_text(final_markdown),
        "citations": citations,
        "provider": res["provider"],
        "model": res["model"],
        "artifact": artifact,
    }


# ---- Saved Library ----

@app.get("/api/artifacts")
async def api_list_artifacts(
    doc_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    view_mode: str | None = Query(default=None),
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    is_teacher = _is_teacher_authenticated(x_teacher_pin, x_teacher_token)
    # In Student UI mode (view_mode=student) or when PIN is enabled & unauthenticated, show only student/shared items
    student_only = (not is_teacher) or (view_mode == "student")
    return {"artifacts": list_artifacts(doc_type=doc_type or None, limit=limit, student_only=student_only)}


@app.get("/api/artifacts/{artifact_id}")
async def api_get_artifact(
    artifact_id: str,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    art = get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    is_public = art.get("mode") == "student" or bool((art.get("metadata") or {}).get("share_with_students"))
    if not is_public and not _is_teacher_authenticated(x_teacher_pin, x_teacher_token):
        raise HTTPException(
            status_code=403,
            detail="Teacher access locked. Please unlock Teacher Mode with your PIN.",
        )
    return {"artifact": art}


@app.patch("/api/artifacts/{artifact_id}/share")
async def api_share_artifact(
    artifact_id: str,
    payload: ArtifactShareRequest,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    updated = update_artifact_metadata(
        artifact_id,
        {"share_with_students": bool(payload.share_with_students)},
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    return {"artifact": updated}


@app.delete("/api/artifacts/{artifact_id}")
async def api_delete_artifact(
    artifact_id: str,
    x_teacher_pin: str | None = Header(default=None),
    x_teacher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_teacher_pin(x_teacher_pin, x_teacher_token)
    if not delete_artifact(artifact_id):
        raise HTTPException(status_code=404, detail="Artifact not found.")
    return {"deleted": artifact_id, "stats": get_corpus_stats()}


# ---- Frontend Static Files & PWA Routes ----

@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(
        FRONTEND_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/manifest.webmanifest")
async def web_manifest() -> FileResponse:
    return FileResponse(
        FRONTEND_DIR / "manifest.webmanifest",
        media_type="application/manifest+json",
    )


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    candidate = (FRONTEND_DIR / full_path).resolve()
    if full_path and candidate.is_file() and str(candidate).startswith(str(FRONTEND_DIR.resolve())):
        return FileResponse(candidate)
    return FileResponse(FRONTEND_DIR / "index.html")
