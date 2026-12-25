"""Pure-stdlib Microsoft Word (.docx) exporter with real tables, headings, lists, and math subscripts/superscripts."""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from .latex_utils import split_text_with_latex_segments

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Nirmala UI"/>
        <w:sz w:val="22"/>
        <w:szCs w:val="22"/>
        <w:color w:val="1A2332"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr>
        <w:spacing w:after="100" w:line="276" w:lineRule="auto"/>
      </w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="180" w:after="100"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="34"/><w:szCs w:val="34"/><w:color w:val="0F6B5E"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="160" w:after="80"/>
      <w:pBdr><w:bottom w:val="single" w:sz="6" w:space="3" w:color="D5E4E0"/></w:pBdr>
    </w:pPr>
    <w:rPr><w:b/><w:sz w:val="27"/><w:szCs w:val="27"/><w:color w:val="0F6B5E"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="120" w:after="60"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/><w:color w:val="1A2332"/></w:rPr>
  </w:style>
</w:styles>"""

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`|\*\*\*[^*]+\*\*\*|\*\*[^*]+\*\*|\*[^*\n]+\*)"
)


_HTML_TAG_STRIP_RE = re.compile(r"</?(?:b|strong|i|em|u|sub|sup|p|div|span|ul|ol|li)[^>]*>", re.IGNORECASE)
_BR_TAG_RE = re.compile(r"<br\s*/?>|</(?:p|div|li)>", re.IGNORECASE)


def _normalize_inline_html(text: str) -> str:
    """Convert common LLM HTML tags to line breaks / bullets outside inline code spans."""
    if "<" not in text:
        return text
    code_spans: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        tok = f"\x00CS{len(code_spans)}\x00"
        code_spans.append(m.group(0))
        return tok

    out = re.sub(r"`[^`]+`", _stash_code, text)
    out = re.sub(r"</li>\s*(?=</(?:ul|ol)>)", "", out, flags=re.IGNORECASE)
    out = _BR_TAG_RE.sub("\n", out)
    out = re.sub(r"<li[^>]*>", "• ", out, flags=re.IGNORECASE)
    out = _HTML_TAG_STRIP_RE.sub("", out)
    for idx, orig in enumerate(code_spans):
        out = out.replace(f"\x00CS{idx}\x00", orig)
    return out


def _run_xml(
    text: str,
    *,
    bold: bool = False,
    italic: bool = False,
    code: bool = False,
    vert: str = "normal",
    color: str | None = None,
) -> str:
    if not text:
        return ""
    rpr_parts: list[str] = []
    if bold:
        rpr_parts.append("<w:b/>")
    if italic:
        rpr_parts.append("<w:i/>")
    if code:
        rpr_parts.append('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>')
        rpr_parts.append('<w:shd w:val="clear" w:color="auto" w:fill="F1F3F5"/>')
    if vert == "sub":
        rpr_parts.append('<w:vertAlign w:val="subscript"/>')
    elif vert == "sup":
        rpr_parts.append('<w:vertAlign w:val="superscript"/>')
    if color:
        rpr_parts.append(f'<w:color w:val="{color}"/>')

    rpr = f"<w:rPr>{''.join(rpr_parts)}</w:rPr>" if rpr_parts else ""
    parts = text.split("\n")
    xml_pieces: list[str] = []
    for p_idx, part in enumerate(parts):
        if p_idx > 0:
            xml_pieces.append("<w:r><w:br/></w:r>")
        if not part:
            continue
        safe = escape(part)
        space_attr = ' xml:space="preserve"' if (part[:1].isspace() or part[-1:].isspace()) else ""
        xml_pieces.append(f"<w:r>{rpr}<w:t{space_attr}>{safe}</w:t></w:r>")
    return "".join(xml_pieces)


def _inline_runs_xml(text: str, base_bold: bool = False, base_italic: bool = False) -> str:
    """Parse inline Markdown + LaTeX math into native Word OOXML runs."""
    text = _normalize_inline_html(text)
    runs: list[str] = []
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            plain = text[pos : m.start()]
            for seg_text, seg_style in split_text_with_latex_segments(plain):
                runs.append(_run_xml(seg_text, bold=base_bold, italic=base_italic, vert=seg_style))
        tok = m.group(0)
        if tok.startswith("`") and tok.endswith("`"):
            runs.append(_run_xml(tok[1:-1], bold=base_bold, italic=base_italic, code=True))
        elif tok.startswith("***") and tok.endswith("***"):
            for seg_text, seg_style in split_text_with_latex_segments(tok[3:-3]):
                runs.append(_run_xml(seg_text, bold=True, italic=True, vert=seg_style))
        elif tok.startswith("**") and tok.endswith("**"):
            for seg_text, seg_style in split_text_with_latex_segments(tok[2:-2]):
                runs.append(_run_xml(seg_text, bold=True, italic=base_italic, vert=seg_style))
        elif tok.startswith("*") and tok.endswith("*"):
            for seg_text, seg_style in split_text_with_latex_segments(tok[1:-1]):
                runs.append(_run_xml(seg_text, bold=base_bold, italic=True, vert=seg_style))
        pos = m.end()
    if pos < len(text):
        for seg_text, seg_style in split_text_with_latex_segments(text[pos:]):
            runs.append(_run_xml(seg_text, bold=base_bold, italic=base_italic, vert=seg_style))
    return "".join(runs)


def _para_xml(
    text: str,
    *,
    style: str | None = None,
    indent_left: int = 0,
    border_left: bool = False,
    shade: str | None = None,
    space_after: int | None = None,
    base_bold: bool = False,
    base_italic: bool = False,
) -> str:
    ppr_parts: list[str] = []
    if style:
        ppr_parts.append(f'<w:pStyle w:val="{style}"/>')
    if indent_left:
        ppr_parts.append(f'<w:ind w:left="{indent_left}"/>')
    if border_left:
        ppr_parts.append('<w:pBdr><w:left w:val="single" w:sz="16" w:space="8" w:color="0F6B5E"/></w:pBdr>')
    if shade:
        ppr_parts.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>')
    if space_after is not None:
        ppr_parts.append(f'<w:spacing w:after="{space_after}"/>')
    ppr = f"<w:pPr>{''.join(ppr_parts)}</w:pPr>" if ppr_parts else ""
    return f"<w:p>{ppr}{_inline_runs_xml(text, base_bold=base_bold, base_italic=base_italic)}</w:p>"


def _table_xml(headers: list[str], rows: list[list[str]]) -> str:
    ncols = max(len(headers), max((len(r) for r in rows), default=0), 1)
    # 9360 twips = 6.5 inches usable content width (US Letter / A4 friendly)
    col_w = 9360 // ncols
    grid = "".join(f'<w:gridCol w:w="{col_w}"/>' for _ in range(ncols))

    def build_row(cells: list[str], is_header: bool) -> str:
        padded = cells + [""] * (ncols - len(cells))
        tc_list = []
        for c in padded[:ncols]:
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="E8F3F0"/>' if is_header else ""
            tc_pr = (
                f'<w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/>{shd}'
                '<w:tcMar><w:top w:w="70" w:type="dxa"/><w:left w:w="100" w:type="dxa"/>'
                '<w:bottom w:w="70" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tcMar></w:tcPr>'
            )
            p = _para_xml(c.strip(), space_after=20, base_bold=is_header)
            tc_list.append(f"<w:tc>{tc_pr}{p}</w:tc>")
        return f"<w:tr>{''.join(tc_list)}</w:tr>"

    tbl_pr = (
        "<w:tblPr>"
        '<w:tblW w:w="9360" w:type="dxa"/>'
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:left w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:right w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/>'
        "</w:tblBorders>"
        "</w:tblPr>"
    )
    body_rows = [build_row(headers, True)] + [build_row(r, False) for r in rows]
    return f"<w:tbl>{tbl_pr}<w:tblGrid>{grid}</w:tblGrid>{''.join(body_rows)}</w:tbl>" + '<w:p><w:pPr><w:spacing w:after="60"/></w:pPr></w:p>'


def markdown_to_docx_bytes(title: str, markdown: str) -> bytes:
    """Convert Markdown (including tables & LaTeX math) into a valid Microsoft Word .docx file."""
    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    body_parts: list[str] = []

    # Add title header only if markdown doesn't already open with an H1
    first_nonempty = next((ln.strip() for ln in lines if ln.strip()), "")
    if title.strip() and not first_nonempty.startswith("# "):
        body_parts.append(_para_xml(title.strip(), style="Heading1"))

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Code block
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            for cl in code_lines:
                body_parts.append(
                    f'<w:p><w:pPr><w:ind w:left="240"/><w:shd w:val="clear" w:color="auto" w:fill="F4F6F8"/>'
                    f'<w:spacing w:after="20"/></w:pPr>{_run_xml(cl or " ", code=True)}</w:p>'
                )
            continue

        # Horizontal rule
        if re.match(r"^[-*_]{3,}$", stripped):
            body_parts.append(
                '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="4" w:color="CBD5E1"/></w:pBdr>'
                '<w:spacing w:after="80"/></w:pPr></w:p>'
            )
            i += 1
            continue

        # Headings
        hm = re.match(r"^(#{1,4})\s+(.+)$", line)
        if hm:
            lvl = min(len(hm.group(1)), 3)
            body_parts.append(_para_xml(hm.group(2).strip(), style=f"Heading{lvl}"))
            i += 1
            continue

        # Markdown table
        if (
            "|" in line
            and i + 1 < len(lines)
            and re.match(r"^\s*\|?[\s:-]+\|[\s|:-]+\s*$", lines[i + 1])
        ):
            def _split_row(r: str) -> list[str]:
                return [c.strip() for c in r.strip().strip("|").split("|")]

            headers = _split_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            body_parts.append(_table_xml(headers, rows))
            continue

        # Blockquote
        if stripped.startswith(">"):
            bq_text = stripped.lstrip(">").strip()
            body_parts.append(_para_xml(bq_text, indent_left=360, border_left=True, shade="F6F9F8"))
            i += 1
            continue

        # Bullet list item
        bm = re.match(r"^(\s*)[-*•]\s+(.+)$", line)
        if bm:
            depth = len(bm.group(1)) // 2
            body_parts.append(_para_xml(f"•  {bm.group(2).strip()}", indent_left=360 + depth * 280, space_after=40))
            i += 1
            continue

        # Ordered list item
        om = re.match(r"^(\s*)(\d+[.)])\s+(.+)$", line)
        if om:
            depth = len(om.group(1)) // 2
            body_parts.append(_para_xml(f"{om.group(2)}  {om.group(3).strip()}", indent_left=360 + depth * 280, space_after=40))
            i += 1
            continue

        # Regular paragraph
        body_parts.append(_para_xml(stripped))
        i += 1

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}"
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/></w:sectPr>'
        "</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", _DOC_RELS_XML)
        zf.writestr("word/styles.xml", _STYLES_XML)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()
