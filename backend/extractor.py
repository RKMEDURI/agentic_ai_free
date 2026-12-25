"""Document text extraction and smart chunking utilities.

Supports .docx & .pptx (pure stdlib zip/XML so embedded media are skipped cleanly),
.pdf (pypdf), .xlsx (openpyxl), .csv, .txt, .md, .json, and .html.
"""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Iterable

from bs4 import BeautifulSoup
from openpyxl import load_workbook
from pypdf import PdfReader

WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DRAWING_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".csv", ".txt", ".md", ".json", ".html", ".htm"}


def detect_unit_label(filename: str) -> str:
    """Infer a concise human-friendly unit or category label from a filename."""
    stem = re.sub(r"\.[^.]+$", "", filename).strip()
    m = re.search(r"unit[\s._-]*(\d+(?:\.\d+)?)", stem, re.IGNORECASE)
    if m:
        return f"Unit {m.group(1)}"
    m = re.search(r"chapter[\s._-]*(\d+(?:\.\d+)?)", stem, re.IGNORECASE)
    if m:
        return f"Chapter {m.group(1)}"
    m = re.search(r"module[\s._-]*(\d+(?:\.\d+)?)", stem, re.IGNORECASE)
    if m:
        return f"Module {m.group(1)}"
    lower = stem.lower()
    if "syllabus" in lower:
        return "Syllabus"
    if "lab" in lower or "experiment" in lower:
        return "Lab / Practical"
    if "important" in lower or "question" in lower or "exam" in lower or "quiz" in lower:
        return "Question Bank"
    clean = re.sub(r"[_-]+", " ", stem).strip()
    return clean[:32] if clean else "General"


def _extract_docx_bytes(data: bytes) -> str:
    """Extract paragraphs, headings, and tables from a .docx byte buffer without reading media."""
    blocks: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise ValueError("Invalid .docx archive (missing word/document.xml)")
        xml_bytes = zf.read("word/document.xml")

    root = ET.fromstring(xml_bytes)
    body = root.find(f"{WORD_NS}body")
    if body is None:
        return ""

    def para_text(p_elem: ET.Element) -> str:
        parts: list[str] = []
        for elem in p_elem.iter():
            if elem.tag == f"{WORD_NS}t" and elem.text:
                parts.append(elem.text)
            elif elem.tag == f"{WORD_NS}tab":
                parts.append("\t")
            elif elem.tag == f"{WORD_NS}br":
                parts.append("\n")
        return re.sub(r"[ \t]+", " ", "".join(parts)).strip()

    for child in body:
        if child.tag == f"{WORD_NS}p":
            txt = para_text(child)
            if txt:
                blocks.append(txt)
        elif child.tag == f"{WORD_NS}tbl":
            row_lines: list[str] = []
            for tr in child.findall(f"{WORD_NS}tr"):
                cells: list[str] = []
                for tc in tr.findall(f"{WORD_NS}tc"):
                    cell_parts = [para_text(p) for p in tc.findall(f".//{WORD_NS}p")]
                    cells.append(" ".join(cp for cp in cell_parts if cp))
                if any(cells):
                    row_lines.append(" | ".join(cells))
            if row_lines:
                blocks.append("\n".join(row_lines))

    return "\n\n".join(blocks)


def _extract_pptx_bytes(data: bytes) -> str:
    """Extract ordered slide text and speaker notes from a .pptx byte buffer without reading media."""
    sections: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        slide_entries: list[tuple[int, str]] = []
        notes_by_num: dict[int, str] = {}
        for name in names:
            sm = re.match(r"^ppt/slides/slide(\d+)\.xml$", name)
            if sm:
                slide_entries.append((int(sm.group(1)), name))
                continue
            nm = re.match(r"^ppt/notesSlides/notesSlide(\d+)\.xml$", name)
            if nm:
                notes_by_num[int(nm.group(1))] = name

        if not slide_entries:
            raise ValueError("Invalid .pptx archive (no ppt/slides/slide*.xml found)")

        slide_entries.sort(key=lambda pair: pair[0])

        def _extract_drawing_text(xml_bytes: bytes) -> str:
            root = ET.fromstring(xml_bytes)
            lines: list[str] = []
            for p_elem in root.iter(f"{DRAWING_NS}p"):
                parts = [t.text for t in p_elem.iter(f"{DRAWING_NS}t") if t.text]
                line = re.sub(r"[ \t]+", " ", "".join(parts)).strip()
                if line:
                    lines.append(line)
            return "\n".join(lines)

        for slide_num, slide_path in slide_entries:
            slide_text = _extract_drawing_text(zf.read(slide_path))
            note_text = ""
            if slide_num in notes_by_num:
                try:
                    note_text = _extract_drawing_text(zf.read(notes_by_num[slide_num]))
                except Exception:
                    note_text = ""
            parts = []
            if slide_text:
                parts.append(slide_text)
            if note_text and note_text != str(slide_num):
                parts.append(f"Speaker Notes: {note_text}")
            if parts:
                sections.append(f"[Slide {slide_num}]\n" + "\n".join(parts))

    return "\n\n".join(sections)


def _extract_pdf_bytes(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
        if text:
            pages.append(f"[Page {idx + 1}]\n{text}")
    return "\n\n".join(pages)


def _extract_xlsx_bytes(data: bytes) -> str:
    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    sections: list[str] = []
    time_range_re = re.compile(
        r"\d{1,2}[:.]\d{2}(?:\s*[ap]m)?\s*(?:to|–|—|-)\s*\d{1,2}[:.]\d{2}(?:\s*[ap]m)?",
        re.IGNORECASE,
    )
    weekday_re = re.compile(
        r"^(?:mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b",
        re.IGNORECASE,
    )
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            raw_rows: list[list[str]] = []
            for row in ws.iter_rows(values_only=True):
                cells = [str(v).strip() if v is not None else "" for v in row]
                if any(cells):
                    raw_rows.append(cells)

            # Detect timetable header rows containing >= 2 time ranges so column alignment isn't lost
            header_slots: list[str] | None = None
            lines: list[str] = []
            for cells in raw_rows:
                time_hits = sum(1 for c in cells if time_range_re.search(c))
                if time_hits >= 2:
                    header_slots = cells
                    non_empty = [c for c in cells if c]
                    lines.append(" | ".join(non_empty))
                    continue

                if header_slots and cells and weekday_re.match(cells[0]):
                    day_lbl = cells[0]
                    paired: list[str] = []
                    for col_idx in range(1, len(cells)):
                        val = cells[col_idx]
                        if not val or val.lower() in ("-", "—", "none", "free", "nil", "n/a", "blank", "lunch", "break"):
                            continue
                        slot_hdr = header_slots[col_idx] if col_idx < len(header_slots) else ""
                        m_tr = time_range_re.search(slot_hdr) if slot_hdr else None
                        if m_tr:
                            paired.append(f"{m_tr.group(0)} {val}")
                        else:
                            paired.append(val)
                    lines.append(" | ".join([day_lbl, *paired]) if paired else day_lbl)
                    continue

                vals = [c for c in cells if c]
                if vals:
                    lines.append(" | ".join(vals))
            if lines:
                sections.append(f"Sheet: {sheet_name}\n" + "\n".join(lines))
    finally:
        wb.close()
    return "\n\n".join(sections)


def _extract_csv_bytes(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text))
    lines = [" | ".join(cell.strip() for cell in row) for row in reader if any(c.strip() for c in row)]
    return "\n".join(lines)


def _extract_html_bytes(data: bytes) -> str:
    soup = BeautifulSoup(data.decode("utf-8", errors="replace"), "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup.get_text(separator="\n", strip=True)


def extract_text_from_bytes(data: bytes, filename: str, mime_type: str | None = None) -> str:
    """Extract clean readable text from supported academic document formats."""
    lower_name = (filename or "").lower()
    mime = (mime_type or "").lower()

    if lower_name.endswith(".docx") or "wordprocessingml" in mime:
        raw = _extract_docx_bytes(data)
    elif lower_name.endswith(".pptx") or "presentationml" in mime:
        raw = _extract_pptx_bytes(data)
    elif lower_name.endswith(".pdf") or mime == "application/pdf":
        raw = _extract_pdf_bytes(data)
    elif lower_name.endswith(".xlsx") or "spreadsheetml" in mime:
        raw = _extract_xlsx_bytes(data)
    elif lower_name.endswith(".csv") or mime == "text/csv":
        raw = _extract_csv_bytes(data)
    elif lower_name.endswith((".html", ".htm")) or mime == "text/html":
        raw = _extract_html_bytes(data)
    else:
        # Check if payload is actually a PDF or OOXML zip archive even without extension
        if data[:4] == b"%PDF":
            raw = _extract_pdf_bytes(data)
        elif data[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                member_names = set(zf.namelist())
            if "word/document.xml" in member_names:
                raw = _extract_docx_bytes(data)
            elif any(m.startswith("ppt/slides/") for m in member_names):
                raw = _extract_pptx_bytes(data)
            else:
                raw = _extract_xlsx_bytes(data)
        else:
            raw = data.decode("utf-8", errors="replace")

    return normalize_text(raw)


def normalize_text(text: str) -> str:
    """Collapse excessive whitespace while keeping paragraph breaks meaningful."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\ufeff", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _split_long_paragraph(paragraph: str, max_chars: int) -> Iterable[str]:
    """Split an oversized paragraph on sentence boundaries if possible."""
    sentences = re.split(r"(?<=[.!?।])\s+", paragraph)
    buf = ""
    for sent in sentences:
        if len(sent) > max_chars:
            if buf:
                yield buf.strip()
                buf = ""
            for i in range(0, len(sent), max_chars):
                yield sent[i : i + max_chars].strip()
        elif len(buf) + len(sent) + 1 <= max_chars:
            buf = f"{buf} {sent}".strip() if buf else sent
        else:
            if buf:
                yield buf.strip()
            buf = sent
    if buf:
        yield buf.strip()


def chunk_text(text: str, max_chars: int = 950, overlap_chars: int = 160) -> list[str]:
    """Split document text into overlapping chunks optimized for BM25 retrieval."""
    cleaned = normalize_text(text)
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    pieces: list[str] = []
    for p in paragraphs:
        if len(p) <= max_chars:
            pieces.append(p)
        else:
            pieces.extend(_split_long_paragraph(p, max_chars))

    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current}\n\n{piece}" if current else piece
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current.strip())
                tail = current[-overlap_chars:].strip()
                # Try to start overlap at a word boundary
                sp = tail.find(" ")
                if sp > 0 and len(tail) - sp > 40:
                    tail = tail[sp + 1 :]
                current = f"{tail}\n\n{piece}" if tail else piece
            else:
                current = piece
    if current:
        chunks.append(current.strip())

    # Filter out tiny noise chunks
    return [c for c in chunks if len(c) >= 25] or [cleaned[:max_chars]]
