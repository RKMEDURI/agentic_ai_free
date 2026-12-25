"""Print-ready Microsoft Excel (.xlsx) exporter for Teaching Diaries, Curricular Plans, and academic tables."""

from __future__ import annotations

import io
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .latex_utils import convert_latex_in_text

# Editorial VidyaAI palette matching the web app
_TEAL_HEADER = "0F6B5E"
_TEAL_LIGHT = "E6F2EF"
_ALT_ROW = "F6F9F8"
_BORDER_COLOR = "CBD5E1"
_TITLE_TEXT = "182230"
_MUTED_TEXT = "536071"

_THIN = Side(border_style="thin", color=_BORDER_COLOR)
_CELL_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_HEADER_FILL = PatternFill(start_color=_TEAL_HEADER, end_color=_TEAL_HEADER, fill_type="solid")
_SECTION_FILL = PatternFill(start_color=_TEAL_LIGHT, end_color=_TEAL_LIGHT, fill_type="solid")
_ALT_FILL = PatternFill(start_color=_ALT_ROW, end_color=_ALT_ROW, fill_type="solid")
_WHITE_FILL = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")


def _clean_cell_text(raw: str) -> str:
    """Strip inline Markdown markers, stray HTML tags, and convert LaTeX math into clean Excel text."""
    txt = convert_latex_in_text(raw or "")
    # Protect inline code spans so HTML examples like `<div>` stay intact
    code_spans: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        tok = f"\x00CS{len(code_spans)}\x00"
        code_spans.append(m.group(1))
        return tok

    txt = re.sub(r"`([^`]+)`", _stash, txt)
    # Replace HTML line breaks / block closers emitted by LLMs in markdown tables
    txt = re.sub(r"</li>\s*(?=</(?:ul|ol)>)", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<br\s*/?>|</(?:p|div|li)>", "\n", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<li[^>]*>", "• ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"</?(?:b|strong|i|em|u|sub|sup|p|div|span|ul|ol)[^>]*>", "", txt, flags=re.IGNORECASE)
    # Remove bold/italic markdown markers cleanly
    txt = re.sub(r"\*\*\*([^*]+)\*\*\*", r"\1", txt)
    txt = re.sub(r"\*\*([^*]+)\*\*", r"\1", txt)
    txt = re.sub(r"\*([^*\n]+)\*", r"\1", txt)
    for idx, inner in enumerate(code_spans):
        txt = txt.replace(f"\x00CS{idx}\x00", inner)
    return txt.strip()


def _sanitize_sheet_name(name: str, used: set[str]) -> str:
    """Excel sheet names: max 31 chars, no []:*?/\\, unique."""
    cleaned = re.sub(r"[\[\]:*?/\\]", " ", name or "Sheet").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:31].strip() or "Sheet"
    candidate = cleaned
    counter = 2
    while candidate.lower() in used:
        suffix = f" ({counter})"
        candidate = f"{cleaned[: 31 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def _split_md_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [_clean_cell_text(c) for c in stripped.split("|")]


def _parse_markdown_sections(markdown: str) -> list[dict[str, Any]]:
    """Extract ordered sections containing headings, narrative notes, and Markdown tables."""
    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    sections: list[dict[str, Any]] = []
    current_heading = ""
    current_notes: list[str] = []

    def flush_notes_only() -> None:
        nonlocal current_notes
        if current_notes and not any(s["heading"] == current_heading and not s.get("table") for s in sections[-1:]):
            sections.append({"heading": current_heading, "notes": current_notes[:], "table": None})
            current_notes = []

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped or re.match(r"^[-*_]{3,}$", stripped):
            i += 1
            continue

        # Heading starts a new logical section
        hm = re.match(r"^(#{1,4})\s+(.+)$", line)
        if hm:
            if current_notes:
                flush_notes_only()
            current_heading = _clean_cell_text(hm.group(2))
            i += 1
            continue

        # Markdown table
        if (
            "|" in line
            and i + 1 < len(lines)
            and re.match(r"^\s*\|?[\s:-]+\|[\s|:-]+\s*$", lines[i + 1])
        ):
            headers = _split_md_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_md_table_row(lines[i]))
                i += 1
            sections.append({
                "heading": current_heading,
                "notes": current_notes[:],
                "table": {"headers": headers, "rows": rows},
            })
            current_notes = []
            continue

        # Regular text / bullet line -> attach as metadata/note
        cleaned = _clean_cell_text(re.sub(r"^\s*[-*•]\s+", "• ", stripped))
        if cleaned:
            current_notes.append(cleaned)
        i += 1

    if current_notes:
        flush_notes_only()
    return sections


def _auto_fit_columns(ws, max_width: int = 44, min_width: int = 10) -> None:
    """Size columns cleanly based on cell content lengths with wrapping enabled."""
    col_widths: dict[int, int] = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            text = str(cell.value)
            # Skip wide merged title banner cells from inflating column A
            if cell.row == 1:
                continue
            longest = max((len(part) for part in text.split("\n")), default=0)
            est = min(max_width, max(min_width, longest + 3))
            if est > col_widths.get(cell.column, 0):
                col_widths[cell.column] = est

    for col_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def _configure_print(ws) -> None:
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _write_table_to_sheet(
    ws,
    title: str,
    notes: list[str],
    headers: list[str],
    rows: list[list[str]],
) -> None:
    ncols = max(len(headers), max((len(r) for r in rows), default=0), 1)
    r_idx = 1

    # Title Banner
    ws.cell(row=r_idx, column=1, value=_clean_cell_text(title))
    ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=ncols)
    t_cell = ws.cell(row=r_idx, column=1)
    t_cell.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    t_cell.fill = _HEADER_FILL
    t_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[r_idx].height = 28
    r_idx += 1

    # Notes / Metadata lines right beneath banner
    for note in notes[:10]:
        ws.cell(row=r_idx, column=1, value=note)
        ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=ncols)
        n_cell = ws.cell(row=r_idx, column=1)
        n_cell.font = Font(name="Calibri", size=10, color=_MUTED_TEXT)
        n_cell.fill = _SECTION_FILL
        n_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        ws.row_dimensions[r_idx].height = max(18, 15 * (len(note) // 100 + 1))
        r_idx += 1

    if notes:
        r_idx += 1  # Spacer row

    # Table Header Row
    header_row_idx = r_idx
    padded_headers = headers + [""] * (ncols - len(headers))
    for c_idx, h in enumerate(padded_headers[:ncols], start=1):
        cell = ws.cell(row=header_row_idx, column=c_idx, value=h)
        cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        cell.fill = _HEADER_FILL
        cell.border = _CELL_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[header_row_idx].height = 26
    r_idx += 1

    # Freeze rows above data
    ws.freeze_panes = ws.cell(row=r_idx, column=1)

    # Data Rows
    for row_num, raw_row in enumerate(rows):
        fill = _ALT_FILL if row_num % 2 == 1 else _WHITE_FILL
        padded = raw_row + [""] * (ncols - len(raw_row))
        max_lines = 1
        for c_idx, val in enumerate(padded[:ncols], start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.font = Font(name="Calibri", size=10, color=_TITLE_TEXT)
            cell.fill = fill
            cell.border = _CELL_BORDER
            cell.alignment = Alignment(
                horizontal="center" if c_idx == 1 and len(val) <= 8 else "left",
                vertical="top",
                wrap_text=True,
            )
            est_lines = max(val.count("\n") + 1, (len(val) // 36) + 1)
            if est_lines > max_lines:
                max_lines = est_lines
        ws.row_dimensions[r_idx].height = min(140, max(20, max_lines * 15))
        r_idx += 1

    _auto_fit_columns(ws)
    _configure_print(ws)


def _is_curricular_template(headers: list[str], doc_type: str) -> bool:
    """Detect the 11-column college Curricular Plan sample template."""
    joined = " ".join(headers).lower()
    return (
        len(headers) >= 10
        and "curricular activity" in joined
        and "co-curricular" in joined
    ) or (doc_type == "curricular_plan" and len(headers) == 11)


def _maybe_number(val: str) -> Any:
    s = (val or "").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:hrs?|hours?)?$", s, re.IGNORECASE)
    if m:
        num = float(m.group(1))
        return int(num) if num.is_integer() else num
    return val


def _write_curricular_template_sheet(
    ws,
    title: str,
    notes: list[str],
    rows: list[list[str]],
) -> None:
    """Write the exact 11-column merged-header template matching Curricular-Plan-Sample.pdf."""
    ncols = 11
    r_idx = 1

    # Title Banner
    ws.cell(row=r_idx, column=1, value=_clean_cell_text(title or "Curricular Plan"))
    ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=ncols)
    t_cell = ws.cell(row=r_idx, column=1)
    t_cell.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    t_cell.fill = _HEADER_FILL
    t_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[r_idx].height = 28
    r_idx += 1

    for note in notes[:8]:
        ws.cell(row=r_idx, column=1, value=note)
        ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=ncols)
        n_cell = ws.cell(row=r_idx, column=1)
        n_cell.font = Font(name="Calibri", size=10, color=_MUTED_TEXT)
        n_cell.fill = _SECTION_FILL
        n_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        ws.row_dimensions[r_idx].height = max(18, 15 * (len(note) // 110 + 1))
        r_idx += 1

    if notes:
        r_idx += 1

    h1, h2 = r_idx, r_idx + 1
    top_headers = [
        (1, "S.No."),
        (2, "Month"),
        (3, "Week (Start Date - End Date)"),
        (4, "Hours Available"),
        (5, "Paper"),
        (6, "Topic Name"),
        (7, "Additional Inputs / Value Addition"),
    ]
    for col, label in top_headers:
        ws.cell(row=h1, column=col, value=label)
        ws.merge_cells(start_row=h1, start_column=col, end_row=h2, end_column=col)
        for rr in (h1, h2):
            c = ws.cell(row=rr, column=col)
            c.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            c.fill = _HEADER_FILL
            c.border = _CELL_BORDER
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Merged group headers matching Curricular-Plan-Sample.pdf
    for start_col, grp_label in ((8, "Curricular Activity"), (10, "Co-curricular Activity")):
        ws.cell(row=h1, column=start_col, value=grp_label)
        ws.merge_cells(start_row=h1, start_column=start_col, end_row=h1, end_column=start_col + 1)
        for cc in (start_col, start_col + 1):
            c = ws.cell(row=h1, column=cc)
            c.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            c.fill = _HEADER_FILL
            c.border = _CELL_BORDER
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for offset, sub_label in ((0, "Activity"), (1, "Hours Allotted")):
            sc = ws.cell(row=h2, column=start_col + offset, value=sub_label)
            sc.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            sc.fill = _HEADER_FILL
            sc.border = _CELL_BORDER
            sc.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    ws.row_dimensions[h1].height = 24
    ws.row_dimensions[h2].height = 24

    first_data_row = h2 + 1
    ws.freeze_panes = ws.cell(row=first_data_row, column=1)
    r_idx = first_data_row

    for row_num, raw_row in enumerate(rows):
        fill = _ALT_FILL if row_num % 2 == 1 else _WHITE_FILL
        padded = raw_row + [""] * (ncols - len(raw_row))
        max_lines = 1
        for c_idx, raw_val in enumerate(padded[:ncols], start=1):
            val = _maybe_number(raw_val) if c_idx in (1, 4, 9, 11) else raw_val
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.font = Font(name="Calibri", size=10, color=_TITLE_TEXT)
            cell.fill = fill
            cell.border = _CELL_BORDER
            cell.alignment = Alignment(
                horizontal="center" if c_idx in (1, 2, 4, 9, 11) else "left",
                vertical="top",
                wrap_text=True,
            )
            txt_s = str(val)
            est_lines = max(txt_s.count("\n") + 1, (len(txt_s) // 28) + 1)
            if est_lines > max_lines:
                max_lines = est_lines
        ws.row_dimensions[r_idx].height = min(140, max(22, max_lines * 15))
        r_idx += 1

    last_data_row = r_idx - 1
    if last_data_row >= first_data_row:
        ws.cell(row=r_idx, column=1, value="Total")
        ws.merge_cells(start_row=r_idx, start_column=1, end_row=r_idx, end_column=3)
        for c_idx in range(1, ncols + 1):
            c = ws.cell(row=r_idx, column=c_idx)
            c.font = Font(name="Calibri", size=10, bold=True, color=_TEAL_HEADER)
            c.fill = _SECTION_FILL
            c.border = _CELL_BORDER
            c.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=r_idx, column=4, value=f"=SUM(D{first_data_row}:D{last_data_row})")
        ws.cell(row=r_idx, column=9, value=f"=SUM(I{first_data_row}:I{last_data_row})")
        ws.cell(row=r_idx, column=11, value=f"=SUM(K{first_data_row}:K{last_data_row})")
        ws.row_dimensions[r_idx].height = 24

    # Tailored column widths matching the sample PDF proportions
    widths = {1: 7, 2: 12, 3: 24, 4: 11, 5: 16, 6: 34, 7: 26, 8: 26, 9: 11, 10: 26, 11: 11}
    for col_idx, w in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = w
    _configure_print(ws)


def markdown_to_xlsx_bytes(title: str, markdown: str, doc_type: str = "") -> bytes:
    """Convert Markdown (Teaching Diary, Curricular Plan, etc.) into a formatted Excel (.xlsx) workbook."""
    sections = _parse_markdown_sections(markdown)
    wb = Workbook()
    used_names: set[str] = set()

    table_sections = [s for s in sections if s.get("table")]
    note_sections = [s for s in sections if not s.get("table") and s.get("notes")]

    default_main_name = (
        "Teaching Diary"
        if doc_type == "teaching_diary"
        else "Curricular Plan"
        if doc_type == "curricular_plan"
        else "Document"
    )

    if table_sections:
        # Attach leading overview notes (before first table) onto the first table sheet
        leading_notes: list[str] = []
        first_table_idx = next(i for i, s in enumerate(sections) if s.get("table"))
        for pre in sections[:first_table_idx]:
            if pre.get("heading") and pre["heading"].lower() != (title or "").lower():
                leading_notes.append(pre["heading"])
            leading_notes.extend(pre.get("notes") or [])

        for idx, sec in enumerate(table_sections):
            ws = wb.active if idx == 0 else wb.create_sheet()
            sheet_label = sec["heading"] or (default_main_name if idx == 0 else f"Table {idx + 1}")
            ws.title = _sanitize_sheet_name(sheet_label, used_names)
            sheet_notes = (leading_notes + (sec.get("notes") or [])) if idx == 0 else (sec.get("notes") or [])
            display_title = f"{title} — {sec['heading']}" if (sec["heading"] and title and sec["heading"].lower() not in title.lower()) else (sec["heading"] or title or default_main_name)
            if _is_curricular_template(sec["table"]["headers"], doc_type):
                _write_curricular_template_sheet(
                    ws,
                    display_title,
                    sheet_notes,
                    sec["table"]["rows"],
                )
            else:
                _write_table_to_sheet(
                    ws,
                    display_title,
                    sheet_notes,
                    sec["table"]["headers"],
                    sec["table"]["rows"],
                )

        # Put remaining non-table sections (remarks, references, unit summaries) on a Summary sheet
        trailing_notes: list[dict[str, Any]] = []
        for post in sections[first_table_idx + 1 :]:
            if not post.get("table") and post.get("notes"):
                trailing_notes.append(post)

        if trailing_notes:
            ws_sum = wb.create_sheet(title=_sanitize_sheet_name("Summary & Notes", used_names))
            ws_sum.cell(row=1, column=1, value=_clean_cell_text(f"{title} — Summary & Notes"))
            ws_sum.merge_cells(start_row=1, start_column=1, end_row=1, end_column=2)
            t_cell = ws_sum.cell(row=1, column=1)
            t_cell.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
            t_cell.fill = _HEADER_FILL
            t_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
            ws_sum.row_dimensions[1].height = 28
            r = 3
            for sec in trailing_notes:
                if sec.get("heading"):
                    c = ws_sum.cell(row=r, column=1, value=sec["heading"])
                    ws_sum.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
                    c.font = Font(name="Calibri", size=11, bold=True, color=_TEAL_HEADER)
                    c.fill = _SECTION_FILL
                    r += 1
                for note in sec.get("notes") or []:
                    c = ws_sum.cell(row=r, column=1, value=note)
                    ws_sum.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
                    c.font = Font(name="Calibri", size=10, color=_TITLE_TEXT)
                    c.alignment = Alignment(wrap_text=True, vertical="top")
                    ws_sum.row_dimensions[r].height = max(18, 15 * (len(note) // 95 + 1))
                    r += 1
                r += 1
            ws_sum.column_dimensions["A"].width = 48
            ws_sum.column_dimensions["B"].width = 48
            _configure_print(ws_sum)
    else:
        # Fallback: structured single sheet even if no Markdown table was emitted
        ws = wb.active
        ws.title = _sanitize_sheet_name(default_main_name, used_names)
        rows: list[list[str]] = []
        for sec in note_sections:
            head = sec.get("heading") or "Section"
            for n in sec.get("notes") or []:
                rows.append([head, n])
        if not rows:
            rows = [["Content", _clean_cell_text(markdown)]]
        _write_table_to_sheet(ws, title or default_main_name, [], ["Section", "Details"], rows)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
