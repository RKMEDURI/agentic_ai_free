"""SQLite persistence layer for VidyaAI settings, indexed documents, chunks, and artifacts."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "vidyaai.db"

_lock = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db() -> None:
    """Create database directory and tables if they do not exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,          -- 'drive' | 'upload'
                external_id TEXT,                   -- Google Drive file ID if drive
                name TEXT NOT NULL,
                mime_type TEXT,
                source_url TEXT,
                unit_label TEXT,
                size_bytes INTEGER DEFAULT 0,
                char_count INTEGER DEFAULT 0,
                chunk_count INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'indexed',
                error_message TEXT,
                folder_id TEXT,
                folder_path TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_docs_source_type ON documents(source_type);
            CREATE INDEX IF NOT EXISTS idx_docs_folder_id ON documents(folder_id);

            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                doc_name TEXT NOT NULL,
                unit_label TEXT,
                source_url TEXT,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                token_count INTEGER DEFAULT 0,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_doc_id ON chunks(doc_id);

            CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY,
                doc_type TEXT NOT NULL,             -- 'quiz' | 'qa_bank' | 'teaching_notes' | 'teaching_diary' | 'curricular_plan' | 'assignment' | 'custom'
                title TEXT NOT NULL,
                topic TEXT,
                language TEXT NOT NULL DEFAULT 'en',
                mode TEXT NOT NULL DEFAULT 'teacher',
                source_names TEXT NOT NULL DEFAULT '[]',
                content_markdown TEXT,
                content_json TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_artifacts_created ON artifacts(created_at DESC);
            """
        )
        # Safe idempotent migration for existing databases without folder_path
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "folder_path" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN folder_path TEXT DEFAULT ''")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


# ---- Settings helpers ----

def get_setting(key: str, default: str | None = None) -> str | None:
    with _connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, _utc_now()),
        )


def delete_setting(key: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))


def get_all_settings() -> dict[str, str]:
    with _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}


# ---- Document & chunk helpers ----

def replace_drive_documents(folder_id: str, docs: list[dict[str, Any]]) -> None:
    """Atomically replace all Drive-synced documents for the active source."""
    now = _utc_now()
    with _connect() as conn:
        conn.execute("DELETE FROM documents WHERE source_type = 'drive'")
        for doc in docs:
            doc_id = doc.get("id") or f"drv_{uuid.uuid4().hex[:12]}"
            chunks = doc.get("chunks") or []
            conn.execute(
                """
                INSERT INTO documents (
                    id, source_type, external_id, name, mime_type, source_url,
                    unit_label, size_bytes, char_count, chunk_count, status,
                    error_message, folder_id, folder_path, updated_at
                ) VALUES (?, 'drive', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    doc.get("external_id"),
                    doc["name"],
                    doc.get("mime_type"),
                    doc.get("source_url"),
                    doc.get("unit_label"),
                    int(doc.get("size_bytes") or 0),
                    int(doc.get("char_count") or 0),
                    len(chunks),
                    doc.get("status", "indexed"),
                    doc.get("error_message"),
                    folder_id,
                    (doc.get("folder_path") or "").strip().strip("/"),
                    now,
                ),
            )
            if chunks:
                conn.executemany(
                    """
                    INSERT INTO chunks (
                        doc_id, doc_name, unit_label, source_url,
                        chunk_index, content, token_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            doc_id,
                            doc["name"],
                            doc.get("unit_label"),
                            doc.get("source_url"),
                            idx,
                            chunk,
                            len(chunk.split()),
                        )
                        for idx, chunk in enumerate(chunks)
                    ],
                )


def upsert_uploaded_document(doc: dict[str, Any]) -> dict[str, Any]:
    """Store an uploaded document and its text chunks."""
    now = _utc_now()
    doc_id = doc.get("id") or f"upl_{uuid.uuid4().hex[:12]}"
    chunks = doc.get("chunks") or []
    with _connect() as conn:
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        conn.execute(
            """
            INSERT INTO documents (
                id, source_type, external_id, name, mime_type, source_url,
                unit_label, size_bytes, char_count, chunk_count, status,
                error_message, folder_id, folder_path, updated_at
            ) VALUES (?, 'upload', NULL, ?, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                doc_id,
                doc["name"],
                doc.get("mime_type"),
                doc.get("unit_label"),
                int(doc.get("size_bytes") or 0),
                int(doc.get("char_count") or 0),
                len(chunks),
                doc.get("status", "indexed"),
                doc.get("error_message"),
                (doc.get("folder_path") or "").strip().strip("/"),
                now,
            ),
        )
        if chunks:
            conn.executemany(
                """
                INSERT INTO chunks (
                    doc_id, doc_name, unit_label, source_url,
                    chunk_index, content, token_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        doc_id,
                        doc["name"],
                        doc.get("unit_label"),
                        None,
                        idx,
                        chunk,
                        len(chunk.split()),
                    )
                    for idx, chunk in enumerate(chunks)
                ],
            )
    return get_document(doc_id) or {"id": doc_id, "name": doc["name"]}


def list_documents() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, source_type, external_id, name, mime_type, source_url,
                   unit_label, size_bytes, char_count, chunk_count, status,
                   error_message, folder_id, COALESCE(folder_path, '') AS folder_path, updated_at
            FROM documents
            ORDER BY source_type ASC, COALESCE(folder_path, '') COLLATE NOCASE ASC, name COLLATE NOCASE ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_document(doc_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None


def delete_document(doc_id: str) -> bool:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return cur.rowcount > 0


def get_chunks(doc_ids: list[str] | None = None) -> list[dict[str, Any]]:
    with _connect() as conn:
        if doc_ids:
            placeholders = ",".join("?" for _ in doc_ids)
            rows = conn.execute(
                f"""
                SELECT id, doc_id, doc_name, unit_label, source_url, chunk_index, content, token_count
                FROM chunks
                WHERE doc_id IN ({placeholders})
                ORDER BY doc_name COLLATE NOCASE ASC, chunk_index ASC
                """,
                doc_ids,
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, doc_id, doc_name, unit_label, source_url, chunk_index, content, token_count
                FROM chunks
                ORDER BY doc_name COLLATE NOCASE ASC, chunk_index ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]


def get_document_preview(doc_id: str, max_chars: int = 8000) -> str:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT content FROM chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
            (doc_id,),
        ).fetchall()
    combined = "\n\n".join(r["content"] for r in rows)
    return combined[:max_chars]


def get_corpus_stats() -> dict[str, int]:
    with _connect() as conn:
        doc_count = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE status = 'indexed'"
        ).fetchone()[0]
        total_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        artifact_count = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        return {
            "indexed_documents": doc_count,
            "total_documents": total_docs,
            "total_chunks": chunk_count,
            "saved_artifacts": artifact_count,
        }


# ---- Artifacts (quizzes, teaching notes, diaries, plans, assignments, etc.) ----

def save_artifact(
    *,
    doc_type: str,
    title: str,
    topic: str | None,
    language: str,
    mode: str,
    source_names: list[str],
    content_markdown: str | None = None,
    content_json: dict[str, Any] | list[Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    artifact_id = f"art_{uuid.uuid4().hex[:12]}"
    created_at = _utc_now()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO artifacts (
                id, doc_type, title, topic, language, mode,
                source_names, content_markdown, content_json, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                doc_type,
                title,
                topic or "",
                language,
                mode,
                json.dumps(source_names, ensure_ascii=False),
                content_markdown or "",
                json.dumps(content_json, ensure_ascii=False) if content_json is not None else None,
                json.dumps(metadata or {}, ensure_ascii=False),
                created_at,
            ),
        )
    return get_artifact(artifact_id)  # type: ignore[return-value]


def _hydrate_artifact(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        d["source_names"] = json.loads(d.get("source_names") or "[]")
    except json.JSONDecodeError:
        d["source_names"] = []
    try:
        d["content_json"] = json.loads(d["content_json"]) if d.get("content_json") else None
    except json.JSONDecodeError:
        d["content_json"] = None
    try:
        d["metadata"] = json.loads(d.get("metadata_json") or "{}")
    except json.JSONDecodeError:
        d["metadata"] = {}
    d.pop("metadata_json", None)
    return d


def list_artifacts(
    doc_type: str | None = None,
    limit: int = 50,
    student_only: bool = False,
) -> list[dict[str, Any]]:
    with _connect() as conn:
        sql_limit = "" if student_only else "LIMIT ?"
        if doc_type:
            params: tuple[Any, ...] = (doc_type,) if student_only else (doc_type, limit)
            rows = conn.execute(
                f"""
                SELECT * FROM artifacts
                WHERE doc_type = ?
                ORDER BY created_at DESC
                {sql_limit}
                """,
                params,
            ).fetchall()
        else:
            params = () if student_only else (limit,)
            rows = conn.execute(
                f"SELECT * FROM artifacts ORDER BY created_at DESC {sql_limit}",
                params,
            ).fetchall()
        items = [_hydrate_artifact(r) for r in rows]
        if student_only:
            items = [
                a for a in items
                if a.get("mode") == "student" or bool((a.get("metadata") or {}).get("share_with_students"))
            ][:limit]
        return items


def get_artifact(artifact_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        return _hydrate_artifact(row) if row else None


def update_artifact_metadata(artifact_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Merge metadata updates into an existing artifact and return the hydrated record."""
    with _connect() as conn:
        row = conn.execute("SELECT metadata_json FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if not row:
            return None
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        meta.update(updates)
        conn.execute(
            "UPDATE artifacts SET metadata_json = ? WHERE id = ?",
            (json.dumps(meta, ensure_ascii=False), artifact_id),
        )
    return get_artifact(artifact_id)


def delete_artifact(artifact_id: str) -> bool:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
        return cur.rowcount > 0
