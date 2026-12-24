"""Google Drive folder synchronization (API v3 + zero-key public folder fallback).

Teachers can paste any link-shared Google Drive folder URL or folder ID in Settings.
- If a Google Drive API key is configured (via Settings or GOOGLE_DRIVE_API_KEY env var),
  the official Drive API v3 is used.
- Otherwise, public ("anyone with the link") folders are synced directly via Google Drive's
  embedded folder listing and public export/download endpoints.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .extractor import chunk_text, detect_unit_label, extract_text_from_bytes

logger = logging.getLogger(__name__)


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        val = int(os.environ.get(name, "").strip() or default)
    except ValueError:
        val = default
    return max(minimum, min(maximum, val))


MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MB per file cap (keeps free-tier hosts safe)
MAX_FILES = _int_env("MAX_DRIVE_FILES", default=250, minimum=10, maximum=1000)
MAX_FOLDER_DEPTH = _int_env("MAX_DRIVE_DEPTH", default=4, minimum=1, maximum=8)
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico",
    ".mp4", ".mov", ".avi", ".mkv", ".webm", ".mp3", ".wav", ".ogg",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".dmg", ".apk", ".iso",
}

GOOGLE_EXPORT_MAP = {
    "application/vnd.google-apps.document": (
        "https://docs.google.com/document/d/{id}/export?format=txt",
        "text/plain",
        ".txt",
    ),
    "application/vnd.google-apps.spreadsheet": (
        "https://docs.google.com/spreadsheets/d/{id}/export?format=csv",
        "text/csv",
        ".csv",
    ),
    "application/vnd.google-apps.presentation": (
        "https://docs.google.com/presentation/d/{id}/export/txt",
        "text/plain",
        ".txt",
    ),
}

DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"


@dataclass
class DriveEntry:
    file_id: str
    name: str
    mime_type: str
    is_folder: bool
    source_url: str
    size_bytes: int = 0
    resource_key: str | None = None
    folder_path: str = ""


def parse_drive_folder_ref(raw: str) -> tuple[str, str | None]:
    """Extract (folder_id, optional_resource_key) from a Google Drive URL or raw ID."""
    value = (raw or "").strip()
    if not value:
        raise ValueError("Please provide a Google Drive folder URL or ID.")

    rk_match = re.search(r"[?&]resourcekey=([a-zA-Z0-9_-]+)", value, re.IGNORECASE)
    resource_key = rk_match.group(1) if rk_match else None

    patterns = [
        r"/folders/([a-zA-Z0-9_-]{10,})",
        r"[?&]id=([a-zA-Z0-9_-]{10,})",
        r"^([a-zA-Z0-9_-]{10,})$",
    ]
    for pat in patterns:
        match = re.search(pat, value)
        if match:
            return match.group(1), resource_key

    raise ValueError(
        "Could not find a valid Google Drive folder ID. "
        "Paste a link like https://drive.google.com/drive/folders/FOLDER_ID"
    )


def parse_drive_folder_id(raw: str) -> str:
    """Extract a Google Drive folder ID from a URL or validate a raw ID."""
    folder_id, _ = parse_drive_folder_ref(raw)
    return folder_id


def build_folder_url(folder_id: str, resource_key: str | None = None) -> str:
    base = f"https://drive.google.com/drive/folders/{folder_id}"
    return f"{base}?resourcekey={resource_key}" if resource_key else base


def _should_skip_filename(name: str) -> bool:
    lower = name.lower().strip()
    return any(lower.endswith(ext) for ext in SKIP_EXTENSIONS)


def _infer_mime_from_url_and_title(href: str, title: str, icon_hint: str) -> tuple[str, bool]:
    href_lower = (href or "").lower()
    title_lower = (title or "").lower()
    hint_lower = (icon_hint or "").lower()

    if "/drive/folders/" in href_lower or "folder" in hint_lower:
        return "application/vnd.google-apps.folder", True
    if "docs.google.com/document" in href_lower or "document" in hint_lower:
        if not title_lower.endswith((".docx", ".doc", ".pdf", ".txt")):
            return "application/vnd.google-apps.document", False
    if "docs.google.com/spreadsheets" in href_lower or "spreadsheet" in hint_lower:
        if not title_lower.endswith((".xlsx", ".xls", ".csv")):
            return "application/vnd.google-apps.spreadsheet", False
    if "docs.google.com/presentation" in href_lower or "presentation" in hint_lower:
        if not title_lower.endswith((".pptx", ".ppt", ".pdf")):
            return "application/vnd.google-apps.presentation", False

    if title_lower.endswith(".pdf"):
        return "application/pdf", False
    if title_lower.endswith(".docx"):
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document", False
    if title_lower.endswith(".pptx"):
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation", False
    if title_lower.endswith(".xlsx"):
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", False
    if title_lower.endswith(".csv"):
        return "text/csv", False
    if title_lower.endswith(".md"):
        return "text/markdown", False
    if title_lower.endswith(".txt"):
        return "text/plain", False
    return "application/octet-stream", False


async def _list_folder_via_api(
    client: httpx.AsyncClient,
    folder_id: str,
    api_key: str,
    resource_key: str | None = None,
) -> tuple[str, list[DriveEntry]]:
    headers: dict[str, str] = {}
    if resource_key:
        headers["X-Goog-Drive-Resource-Keys"] = f"{folder_id}/{resource_key}"

    folder_name = "Google Drive Folder"
    try:
        meta_resp = await client.get(
            f"{DRIVE_API_BASE}/files/{folder_id}",
            params={"fields": "id,name,mimeType", "key": api_key, "supportsAllDrives": "true"},
            headers=headers,
        )
        if meta_resp.status_code == 200:
            folder_name = meta_resp.json().get("name") or folder_name
    except Exception:
        pass

    entries: list[DriveEntry] = []
    page_token: str | None = None
    while True:
        params: dict[str, str] = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": "nextPageToken,files(id,name,mimeType,size,webViewLink,resourceKey)",
            "pageSize": "100",
            "key": api_key,
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        resp = await client.get(f"{DRIVE_API_BASE}/files", params=params, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Drive API error ({resp.status_code}): {resp.text[:240]}")
        data = resp.json()
        for f in data.get("files", []):
            mime = f.get("mimeType") or "application/octet-stream"
            is_folder = mime == "application/vnd.google-apps.folder"
            rk = f.get("resourceKey") or None
            entries.append(
                DriveEntry(
                    file_id=f["id"],
                    name=f.get("name") or f["id"],
                    mime_type=mime,
                    is_folder=is_folder,
                    source_url=f.get("webViewLink") or (
                        build_folder_url(f["id"], rk)
                        if is_folder
                        else f"https://drive.google.com/file/d/{f['id']}/view"
                    ),
                    size_bytes=int(f.get("size") or 0),
                    resource_key=rk,
                )
            )
        page_token = data.get("nextPageToken")
        if not page_token or len(entries) > MAX_FILES:
            break

    return folder_name, entries


async def _list_folder_public(
    client: httpx.AsyncClient,
    folder_id: str,
    resource_key: str | None = None,
) -> tuple[str, list[DriveEntry]]:
    rk_qs = f"&resourcekey={resource_key}" if resource_key else ""
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}{rk_qs}#list"
    resp = await client.get(url, headers={"User-Agent": USER_AGENT})
    if resp.status_code == 404:
        raise ValueError("Google Drive folder not found. Verify the URL/ID and sharing settings.")
    if resp.status_code in (401, 403):
        raise ValueError(
            "This Google Drive folder is private or requires a resourcekey parameter. "
            "Copy the full share link from Google Drive ('Anyone with the link → Viewer'), "
            "or upload files directly."
        )
    if resp.status_code != 200:
        raise RuntimeError(f"Could not read Drive folder (HTTP {resp.status_code}).")

    html = resp.text
    if (
        "ServiceLogin" in str(resp.url)
        or "accounts.google.com" in str(resp.url)
        or "show-login-page" in html
        or "show-storage-access" in html
        or "too-many-login-redirects" in html
    ):
        hint = (
            " This looks like an older Google Drive folder ID — paste the FULL share link "
            "including `?resourcekey=...` (or sync a specific course subfolder inside it)."
            if folder_id.startswith("0B") and not resource_key
            else ""
        )
        raise ValueError(
            "Google Drive blocked public access to this folder. Make sure sharing is set to "
            f"'Anyone with the link → Viewer'.{hint}"
        )

    soup = BeautifulSoup(html, "html.parser")
    folder_name = soup.title.get_text(strip=True) if soup.title else "Google Drive Folder"
    entries: list[DriveEntry] = []

    for div in soup.select("div.flip-entry"):
        raw_id = div.get("id") or ""
        file_id = raw_id.replace("entry-", "").strip()
        if not file_id:
            continue
        link_el = div.select_one("a[href]")
        href = link_el.get("href") if link_el else ""
        rk_match = re.search(r"[?&]resourcekey=([a-zA-Z0-9_-]+)", href, re.IGNORECASE)
        entry_rk = rk_match.group(1) if rk_match else None
        title_el = div.select_one(".flip-entry-title")
        title = title_el.get_text(strip=True) if title_el else file_id
        icon_el = div.select_one(".flip-entry-list-icon img, .flip-entry-thumb img")
        icon_hint = ""
        if icon_el:
            icon_hint = f"{icon_el.get('alt', '')} {icon_el.get('src', '')}"
        mime_type, is_folder = _infer_mime_from_url_and_title(href, title, icon_hint)
        source_url = href or (
            build_folder_url(file_id, entry_rk)
            if is_folder
            else f"https://drive.google.com/file/d/{file_id}/view"
        )
        entries.append(
            DriveEntry(
                file_id=file_id,
                name=title,
                mime_type=mime_type,
                is_folder=is_folder,
                source_url=source_url,
                resource_key=entry_rk,
            )
        )

    if not entries and "flip-entries" not in html:
        raise ValueError(
            "Folder listing returned no readable entries. Ensure the folder is shared as "
            "'Anyone with the link → Viewer' and copy the full URL (including `?resourcekey=...` if present)."
        )

    return folder_name, entries


class DriveDownloadError(RuntimeError):
    """HTTP error raised while downloading or exporting a Drive file."""

    def __init__(self, status_code: int, message: str = "", reason: str = ""):
        self.status_code = status_code
        self.reason = reason
        detail = f": {message}" if message else ""
        super().__init__(f"Download failed (HTTP {status_code}{detail})")


def _parse_google_error(body: bytes) -> tuple[str, str]:
    """Extract (reason, message) from a Google API JSON error payload if present."""
    if not body:
        return "", ""
    text = body[:1200].decode("utf-8", errors="ignore").strip()
    if not text:
        return "", ""
    if text.startswith("{"):
        try:
            import json as _json

            payload = _json.loads(text)
            err = payload.get("error") or {}
            msg = str(err.get("message") or "").strip()
            errors = err.get("errors") or []
            reason = str(errors[0].get("reason") or err.get("status") or "").strip() if errors else str(err.get("status") or "").strip()
            return reason, msg[:180]
        except Exception:
            pass
    lower = text.lower()
    if "quota" in lower:
        return "downloadQuotaExceeded", "Google Drive download quota exceeded"
    if "too many requests" in lower or "automated queries" in lower:
        return "rateLimitExceeded", "Google Drive rate limit hit"
    if "accounts.google.com" in lower or "servicelogin" in lower:
        return "authRequired", "File requires Google sign-in"
    return "", ""


async def _download_stream_capped(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    async with client.stream(
        "GET",
        url,
        params=params,
        headers=req_headers,
        follow_redirects=True,
    ) as resp:
        if resp.status_code != 200:
            err_body = b""
            try:
                err_body = await resp.aread()
            except Exception:
                pass
            reason, msg = _parse_google_error(err_body)
            short_msg = msg or reason
            raise DriveDownloadError(resp.status_code, short_msg, reason)
        content_type = resp.headers.get("content-type", "")
        content_len = resp.headers.get("content-length")
        if content_len and content_len.isdigit() and int(content_len) > MAX_FILE_BYTES:
            raise ValueError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB limit")
        buf = bytearray()
        async for chunk in resp.aiter_bytes(chunk_size=65536):
            buf.extend(chunk)
            if len(buf) > MAX_FILE_BYTES:
                raise ValueError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB limit")
        return bytes(buf), content_type


async def _fetch_public_download(
    client: httpx.AsyncClient,
    entry: DriveEntry,
) -> tuple[bytes, str]:
    """Download a public link-shared binary file via uc?export=download / drive.usercontent."""
    rk_qs = f"&resourcekey={entry.resource_key}" if entry.resource_key else ""
    uc_url = f"https://drive.google.com/uc?export=download&id={entry.file_id}{rk_qs}"
    usercontent_url = (
        f"https://drive.usercontent.google.com/download"
        f"?id={entry.file_id}&export=download&confirm=t{rk_qs}"
    )

    last_exc: Exception | None = None
    data = b""
    ctype = ""

    for attempt, url in enumerate((uc_url, usercontent_url)):
        try:
            data, ctype = await _download_stream_capped(client, url)
            last_exc = None
            break
        except DriveDownloadError as exc:
            last_exc = exc
            if exc.status_code in (403, 429, 500, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            raise
    if last_exc is not None:
        raise last_exc

    # Check if Google returned an HTML virus-scan warning page for a large file
    if "text/html" in ctype.lower() and b"confirm=" in data[:8192]:
        text_preview = data[:8192].decode("utf-8", errors="ignore")
        m_uuid = re.search(r'name="uuid" value="([^"]+)"', text_preview)
        m_confirm = re.search(r'name="confirm" value="([^"]+)"', text_preview)
        confirm = m_confirm.group(1) if m_confirm else "t"
        extra = f"&uuid={m_uuid.group(1)}" if m_uuid else ""
        alt_url = (
            f"https://drive.usercontent.google.com/download"
            f"?id={entry.file_id}&export=download&confirm={confirm}{extra}{rk_qs}"
        )
        data, ctype = await _download_stream_capped(client, alt_url)

    # Reject sign-in HTML pages masquerading as documents
    if "text/html" in ctype.lower() and entry.mime_type != "text/html":
        snippet = data[:1200].decode("utf-8", errors="ignore").lower()
        if "accounts.google.com" in snippet or "servicelogin" in snippet:
            raise ValueError("File requires Google sign-in (make it link-shared).")

    return data, ctype


_FATAL_API_KEY_REASONS = {
    "keyInvalid",
    "API_KEY_INVALID",
    "accessNotConfigured",
    "ipRefererBlocked",
    "dailyLimitExceeded",
    "quotaExceeded",
    "PERMISSION_DENIED",
}
_RATE_LIMIT_REASONS = {
    "rateLimitExceeded",
    "userRateLimitExceeded",
    "RATE_LIMIT_EXCEEDED",
}


async def _fetch_file_bytes(
    client: httpx.AsyncClient,
    entry: DriveEntry,
    api_key: str | None,
    api_state: dict[str, Any] | None = None,
) -> tuple[bytes, str, str]:
    """Download file content (or export Google Docs/Sheets/Slides).

    Falls back cleanly from Drive API v3 to public Drive download/export URLs on HTTP 403/429/5xx.
    Returns (data, effective_filename, effective_mime).
    """
    state = api_state if api_state is not None else {"skip_api": False, "rate_hits": 0}
    use_api = bool(api_key) and not state.get("skip_api", False)
    rk_headers: dict[str, str] = {}
    if entry.resource_key:
        rk_headers["X-Goog-Drive-Resource-Keys"] = f"{entry.file_id}/{entry.resource_key}"

    def _note_api_failure(exc: Exception) -> None:
        if isinstance(exc, DriveDownloadError):
            if exc.reason in _FATAL_API_KEY_REASONS:
                state["skip_api"] = True
            elif exc.status_code in (403, 429) and (
                exc.reason in _RATE_LIMIT_REASONS or exc.status_code == 429 or not exc.reason
            ):
                state["rate_hits"] = int(state.get("rate_hits", 0)) + 1
                if state["rate_hits"] >= 3:
                    state["skip_api"] = True

    # Native Google Docs / Sheets / Slides
    if entry.mime_type in GOOGLE_EXPORT_MAP:
        export_tpl, export_mime, ext = GOOGLE_EXPORT_MAP[entry.mime_type]
        data: bytes | None = None
        if use_api:
            try:
                url = f"{DRIVE_API_BASE}/files/{entry.file_id}/export"
                data, _ = await _download_stream_capped(
                    client,
                    url,
                    params={"mimeType": export_mime, "key": api_key},
                    headers=rk_headers,
                )
            except Exception as exc:
                logger.warning("Drive API export failed for %s (%s); trying public export", entry.name, exc)
                _note_api_failure(exc)
        if data is None:
            url = export_tpl.format(id=entry.file_id)
            if entry.resource_key:
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}resourcekey={entry.resource_key}"
            data, _ = await _download_stream_capped(client, url)
        eff_name = entry.name if entry.name.lower().endswith(ext) else f"{entry.name}{ext}"
        return data, eff_name, export_mime

    # Standard binary / document file
    api_err: Exception | None = None
    if use_api:
        url = f"{DRIVE_API_BASE}/files/{entry.file_id}"
        try:
            data, ctype = await _download_stream_capped(
                client,
                url,
                params={"alt": "media", "key": api_key, "supportsAllDrives": "true"},
                headers=rk_headers,
            )
            return data, entry.name, entry.mime_type or ctype
        except Exception as exc:
            api_err = exc
            _note_api_failure(exc)
            logger.warning(
                "Drive API media download failed for %s (%s); falling back to public download",
                entry.name,
                exc,
            )

    try:
        data, ctype = await _fetch_public_download(client, entry)
        return data, entry.name, entry.mime_type or ctype
    except Exception:
        # Re-raise the public error (or API error if public gave a less informative failure)
        if api_err is not None and isinstance(api_err, DriveDownloadError) and api_err.reason:
            raise api_err
        raise


async def _collect_entries(
    client: httpx.AsyncClient,
    folder_id: str,
    api_key: str | None,
    resource_key: str | None = None,
    depth: int = 0,
    max_files: int | None = None,
    current_path: str = "",
) -> tuple[str, list[DriveEntry], bool]:
    limit = MAX_FILES if max_files is None else max_files
    if api_key:
        try:
            folder_name, entries = await _list_folder_via_api(client, folder_id, api_key, resource_key)
        except Exception as exc:
            logger.warning("Drive API v3 failed, falling back to public listing: %s", exc)
            folder_name, entries = await _list_folder_public(client, folder_id, resource_key)
        else:
            # Older 0B... folders may return empty list via API if resourcekey wasn't accepted
            if not entries and depth == 0:
                try:
                    pub_name, pub_entries = await _list_folder_public(client, folder_id, resource_key)
                    if pub_entries:
                        folder_name, entries = pub_name, pub_entries
                except Exception as pub_exc:
                    logger.warning("Public fallback also failed: %s", pub_exc)
    else:
        folder_name, entries = await _list_folder_public(client, folder_id, resource_key)

    files: list[DriveEntry] = []
    truncated = False
    for entry in entries:
        if entry.is_folder:
            if depth < MAX_FOLDER_DEPTH:
                remaining = limit - len(files)
                if remaining <= 0:
                    truncated = True
                    break
                seg = (entry.name or "").strip().strip("/")
                child_path = f"{current_path}/{seg}" if (current_path and seg) else (seg or current_path)
                try:
                    _, sub_files, sub_truncated = await _collect_entries(
                        client,
                        entry.file_id,
                        api_key,
                        entry.resource_key,
                        depth + 1,
                        max_files=remaining,
                        current_path=child_path,
                    )
                    files.extend(sub_files)
                    if sub_truncated:
                        truncated = True
                except Exception as exc:
                    logger.warning("Could not traverse subfolder %s: %s", entry.name, exc)
        else:
            if len(files) >= limit:
                truncated = True
                break
            entry.folder_path = current_path
            files.append(entry)
        if len(files) > limit:
            truncated = True
            break

    return folder_name, files[:limit], truncated


async def sync_drive_folder(
    folder_url_or_id: str,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Fetch, extract, and chunk all supported files from a Google Drive folder."""
    folder_id, resource_key = parse_drive_folder_ref(folder_url_or_id)
    timeout = httpx.Timeout(connect=15.0, read=60.0, write=15.0, pool=15.0)
    semaphore = asyncio.Semaphore(4)
    api_state: dict[str, Any] = {"skip_api": False, "rate_hits": 0}

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        folder_name, entries, truncated = await _collect_entries(
            client, folder_id, api_key, resource_key
        )

        async def process_entry(entry: DriveEntry) -> dict[str, Any]:
            base_doc = {
                "external_id": entry.file_id,
                "name": entry.name,
                "folder_path": entry.folder_path or "",
                "source_url": entry.source_url,
                "unit_label": detect_unit_label(entry.name),
            }
            if _should_skip_filename(entry.name):
                return {
                    **base_doc,
                    "mime_type": entry.mime_type,
                    "size_bytes": entry.size_bytes,
                    "char_count": 0,
                    "chunks": [],
                    "status": "skipped",
                    "error_message": "Unsupported media/archive format",
                }
            if entry.size_bytes and entry.size_bytes > MAX_FILE_BYTES:
                return {
                    **base_doc,
                    "mime_type": entry.mime_type,
                    "size_bytes": entry.size_bytes,
                    "char_count": 0,
                    "chunks": [],
                    "status": "skipped",
                    "error_message": f"Exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB limit",
                }

            async with semaphore:
                try:
                    data, eff_name, eff_mime = await _fetch_file_bytes(
                        client, entry, api_key, api_state=api_state
                    )
                    text = await asyncio.to_thread(
                        extract_text_from_bytes, data, eff_name, eff_mime
                    )
                    chunks = chunk_text(text)
                    if not chunks:
                        return {
                            **base_doc,
                            "mime_type": eff_mime,
                            "size_bytes": len(data),
                            "char_count": len(text),
                            "chunks": [],
                            "status": "skipped",
                            "error_message": "No readable text found (possibly scanned image PDF)",
                        }
                    return {
                        **base_doc,
                        "mime_type": eff_mime,
                        "size_bytes": len(data),
                        "char_count": len(text),
                        "chunks": chunks,
                        "status": "indexed",
                        "error_message": None,
                    }
                except Exception as exc:
                    logger.warning("Failed to index Drive file %s: %s", entry.name, exc)
                    return {
                        **base_doc,
                        "mime_type": entry.mime_type,
                        "size_bytes": entry.size_bytes,
                        "char_count": 0,
                        "chunks": [],
                        "status": "error",
                        "error_message": str(exc)[:240],
                    }

        docs = await asyncio.gather(*(process_entry(e) for e in entries))

    indexed = sum(1 for d in docs if d["status"] == "indexed")
    skipped = sum(1 for d in docs if d["status"] == "skipped")
    errors = sum(1 for d in docs if d["status"] == "error")
    total_chunks = sum(len(d["chunks"]) for d in docs)

    return {
        "folder_id": folder_id,
        "folder_name": folder_name,
        "folder_url": build_folder_url(folder_id, resource_key),
        "total_found": len(docs),
        "indexed_count": indexed,
        "skipped_count": skipped,
        "error_count": errors,
        "total_chunks": total_chunks,
        "truncated": truncated,
        "max_files": MAX_FILES,
        "documents": docs,
    }
