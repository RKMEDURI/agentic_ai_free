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
import re
from dataclasses import dataclass
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .extractor import chunk_text, detect_unit_label, extract_text_from_bytes

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MB per file cap (keeps free-tier hosts safe)
MAX_FILES = 60
MAX_FOLDER_DEPTH = 2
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


def parse_drive_folder_id(raw: str) -> str:
    """Extract a Google Drive folder ID from a URL or validate a raw ID."""
    value = (raw or "").strip()
    if not value:
        raise ValueError("Please provide a Google Drive folder URL or ID.")

    patterns = [
        r"/folders/([a-zA-Z0-9_-]{10,})",
        r"[?&]id=([a-zA-Z0-9_-]{10,})",
        r"^([a-zA-Z0-9_-]{10,})$",
    ]
    for pat in patterns:
        match = re.search(pat, value)
        if match:
            return match.group(1)

    raise ValueError(
        "Could not find a valid Google Drive folder ID. "
        "Paste a link like https://drive.google.com/drive/folders/FOLDER_ID"
    )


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
) -> tuple[str, list[DriveEntry]]:
    folder_name = "Google Drive Folder"
    try:
        meta_resp = await client.get(
            f"{DRIVE_API_BASE}/files/{folder_id}",
            params={"fields": "id,name,mimeType", "key": api_key, "supportsAllDrives": "true"},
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
            "fields": "nextPageToken,files(id,name,mimeType,size,webViewLink)",
            "pageSize": "100",
            "key": api_key,
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        resp = await client.get(f"{DRIVE_API_BASE}/files", params=params)
        if resp.status_code != 200:
            raise RuntimeError(f"Drive API error ({resp.status_code}): {resp.text[:240]}")
        data = resp.json()
        for f in data.get("files", []):
            mime = f.get("mimeType") or "application/octet-stream"
            is_folder = mime == "application/vnd.google-apps.folder"
            entries.append(
                DriveEntry(
                    file_id=f["id"],
                    name=f.get("name") or f["id"],
                    mime_type=mime,
                    is_folder=is_folder,
                    source_url=f.get("webViewLink") or f"https://drive.google.com/file/d/{f['id']}/view",
                    size_bytes=int(f.get("size") or 0),
                )
            )
        page_token = data.get("nextPageToken")
        if not page_token or len(entries) >= MAX_FILES:
            break

    return folder_name, entries


async def _list_folder_public(
    client: httpx.AsyncClient,
    folder_id: str,
) -> tuple[str, list[DriveEntry]]:
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    resp = await client.get(url, headers={"User-Agent": USER_AGENT})
    if resp.status_code == 404:
        raise ValueError("Google Drive folder not found. Verify the URL/ID and sharing settings.")
    if resp.status_code in (401, 403):
        raise ValueError(
            "This Google Drive folder is private. Set sharing to "
            "'Anyone with the link → Viewer', add a Drive API key, or upload files directly."
        )
    if resp.status_code != 200:
        raise RuntimeError(f"Could not read Drive folder (HTTP {resp.status_code}).")

    html = resp.text
    if "ServiceLogin" in str(resp.url) or "accounts.google.com" in str(resp.url):
        raise ValueError(
            "Google Drive requires sign-in for this folder. Please change sharing to "
            "'Anyone with the link → Viewer' in Google Drive, or upload files directly."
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
        title_el = div.select_one(".flip-entry-title")
        title = title_el.get_text(strip=True) if title_el else file_id
        icon_el = div.select_one(".flip-entry-list-icon img, .flip-entry-thumb img")
        icon_hint = ""
        if icon_el:
            icon_hint = f"{icon_el.get('alt', '')} {icon_el.get('src', '')}"
        mime_type, is_folder = _infer_mime_from_url_and_title(href, title, icon_hint)
        source_url = href or (
            f"https://drive.google.com/drive/folders/{file_id}"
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
            )
        )

    if not entries and "flip-entries" not in html:
        raise ValueError(
            "Folder listing returned no readable entries. Ensure the folder is shared as "
            "'Anyone with the link → Viewer' and contains supported documents."
        )

    return folder_name, entries


async def _download_stream_capped(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    async with client.stream(
        "GET",
        url,
        params=params,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"Download failed (HTTP {resp.status_code})")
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


async def _fetch_file_bytes(
    client: httpx.AsyncClient,
    entry: DriveEntry,
    api_key: str | None,
) -> tuple[bytes, str, str]:
    """Download file content (or export Google Docs/Sheets/Slides).

    Returns (data, effective_filename, effective_mime).
    """
    # Native Google Docs / Sheets / Slides
    if entry.mime_type in GOOGLE_EXPORT_MAP:
        export_tpl, export_mime, ext = GOOGLE_EXPORT_MAP[entry.mime_type]
        if api_key:
            url = f"{DRIVE_API_BASE}/files/{entry.file_id}/export"
            data, _ = await _download_stream_capped(
                client,
                url,
                params={"mimeType": export_mime, "key": api_key},
            )
        else:
            url = export_tpl.format(id=entry.file_id)
            data, _ = await _download_stream_capped(client, url)
        eff_name = entry.name if entry.name.lower().endswith(ext) else f"{entry.name}{ext}"
        return data, eff_name, export_mime

    # Standard binary / document file
    if api_key:
        url = f"{DRIVE_API_BASE}/files/{entry.file_id}"
        data, ctype = await _download_stream_capped(
            client,
            url,
            params={"alt": "media", "key": api_key, "supportsAllDrives": "true"},
        )
        return data, entry.name, entry.mime_type or ctype

    # Public download URL
    download_url = f"https://drive.google.com/uc?export=download&id={entry.file_id}"
    data, ctype = await _download_stream_capped(client, download_url)

    # Check if Google returned an HTML virus-scan warning page for a large file
    if "text/html" in ctype.lower() and b"confirm=" in data[:8192]:
        text_preview = data[:8192].decode("utf-8", errors="ignore")
        m_uuid = re.search(r'name="uuid" value="([^"]+)"', text_preview)
        m_confirm = re.search(r'name="confirm" value="([^"]+)"', text_preview)
        confirm = m_confirm.group(1) if m_confirm else "t"
        extra = f"&uuid={m_uuid.group(1)}" if m_uuid else ""
        alt_url = (
            f"https://drive.usercontent.google.com/download"
            f"?id={entry.file_id}&export=download&confirm={confirm}{extra}"
        )
        data, ctype = await _download_stream_capped(client, alt_url)

    # Reject sign-in HTML pages masquerading as documents
    if "text/html" in ctype.lower() and entry.mime_type != "text/html":
        snippet = data[:1200].decode("utf-8", errors="ignore").lower()
        if "accounts.google.com" in snippet or "servicelogin" in snippet:
            raise ValueError("File requires Google sign-in (make it link-shared).")

    return data, entry.name, entry.mime_type or ctype


async def _collect_entries(
    client: httpx.AsyncClient,
    folder_id: str,
    api_key: str | None,
    depth: int = 0,
) -> tuple[str, list[DriveEntry]]:
    if api_key:
        try:
            folder_name, entries = await _list_folder_via_api(client, folder_id, api_key)
        except Exception as exc:
            logger.warning("Drive API v3 failed, falling back to public listing: %s", exc)
            folder_name, entries = await _list_folder_public(client, folder_id)
    else:
        folder_name, entries = await _list_folder_public(client, folder_id)

    files: list[DriveEntry] = []
    for entry in entries:
        if entry.is_folder:
            if depth < MAX_FOLDER_DEPTH and len(files) < MAX_FILES:
                try:
                    _, sub_files = await _collect_entries(
                        client, entry.file_id, api_key, depth + 1
                    )
                    files.extend(sub_files)
                except Exception as exc:
                    logger.warning("Could not traverse subfolder %s: %s", entry.name, exc)
        else:
            files.append(entry)
        if len(files) >= MAX_FILES:
            break

    return folder_name, files[:MAX_FILES]


async def sync_drive_folder(
    folder_url_or_id: str,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Fetch, extract, and chunk all supported files from a Google Drive folder."""
    folder_id = parse_drive_folder_id(folder_url_or_id)
    timeout = httpx.Timeout(connect=15.0, read=60.0, write=15.0, pool=15.0)
    semaphore = asyncio.Semaphore(4)

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        folder_name, entries = await _collect_entries(client, folder_id, api_key)

        async def process_entry(entry: DriveEntry) -> dict[str, Any]:
            if _should_skip_filename(entry.name):
                return {
                    "external_id": entry.file_id,
                    "name": entry.name,
                    "mime_type": entry.mime_type,
                    "source_url": entry.source_url,
                    "unit_label": detect_unit_label(entry.name),
                    "size_bytes": entry.size_bytes,
                    "char_count": 0,
                    "chunks": [],
                    "status": "skipped",
                    "error_message": "Unsupported media/archive format",
                }
            if entry.size_bytes and entry.size_bytes > MAX_FILE_BYTES:
                return {
                    "external_id": entry.file_id,
                    "name": entry.name,
                    "mime_type": entry.mime_type,
                    "source_url": entry.source_url,
                    "unit_label": detect_unit_label(entry.name),
                    "size_bytes": entry.size_bytes,
                    "char_count": 0,
                    "chunks": [],
                    "status": "skipped",
                    "error_message": f"Exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB limit",
                }

            async with semaphore:
                try:
                    data, eff_name, eff_mime = await _fetch_file_bytes(client, entry, api_key)
                    text = await asyncio.to_thread(
                        extract_text_from_bytes, data, eff_name, eff_mime
                    )
                    chunks = chunk_text(text)
                    if not chunks:
                        return {
                            "external_id": entry.file_id,
                            "name": entry.name,
                            "mime_type": eff_mime,
                            "source_url": entry.source_url,
                            "unit_label": detect_unit_label(entry.name),
                            "size_bytes": len(data),
                            "char_count": len(text),
                            "chunks": [],
                            "status": "skipped",
                            "error_message": "No readable text found (possibly scanned image PDF)",
                        }
                    return {
                        "external_id": entry.file_id,
                        "name": entry.name,
                        "mime_type": eff_mime,
                        "source_url": entry.source_url,
                        "unit_label": detect_unit_label(entry.name),
                        "size_bytes": len(data),
                        "char_count": len(text),
                        "chunks": chunks,
                        "status": "indexed",
                        "error_message": None,
                    }
                except Exception as exc:
                    logger.warning("Failed to index Drive file %s: %s", entry.name, exc)
                    return {
                        "external_id": entry.file_id,
                        "name": entry.name,
                        "mime_type": entry.mime_type,
                        "source_url": entry.source_url,
                        "unit_label": detect_unit_label(entry.name),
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
        "folder_url": f"https://drive.google.com/drive/folders/{folder_id}",
        "total_found": len(docs),
        "indexed_count": indexed,
        "skipped_count": skipped,
        "error_count": errors,
        "total_chunks": total_chunks,
        "documents": docs,
    }
