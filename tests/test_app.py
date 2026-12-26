"""Unit and FastAPI integration tests for VidyaAI."""

from __future__ import annotations

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend import storage
from backend.drive_sync import build_folder_url, parse_drive_folder_id, parse_drive_folder_ref
from backend.extractor import chunk_text, detect_unit_label, extract_text_from_bytes
from backend.llm import build_chat_system_prompt, parse_quiz_json, quiz_to_markdown
from backend.main import app
from backend.rag import retrieve_chunks


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Provide a FastAPI TestClient backed by an isolated temporary SQLite DB."""
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test_vidyaai.db")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("DEFAULT_DRIVE_FOLDER_ID", raising=False)
    storage.init_db()
    with TestClient(app) as tc:
        yield tc


def _make_sample_docx(paragraphs: list[str]) -> bytes:
    body = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))
        # Simulate embedded image payload that extractor should safely ignore
        zf.writestr("word/media/image1.png", b"\x89PNG\r\n\x1a\n" + b"0" * 512)
    return buf.getvalue()


def test_parse_drive_folder_id_formats():
    assert parse_drive_folder_id("https://drive.google.com/drive/folders/1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4?usp=sharing") == "1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4"
    assert parse_drive_folder_id("https://drive.google.com/drive/u/0/folders/1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4") == "1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4"
    assert parse_drive_folder_id("https://drive.google.com/open?id=1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4") == "1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4"
    assert parse_drive_folder_id("1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4") == "1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4"
    with pytest.raises(ValueError):
        parse_drive_folder_id("https://example.com/not-a-drive-folder")


def test_parse_drive_folder_ref_resourcekey():
    url = "https://drive.google.com/drive/folders/0ByzVvtv0dZ91fmNQZDFrUGRLTjdlaml0TUE5SzdmSklUMUJ1OXI4aENFNmxXelYxYVdjaW8?resourcekey=0-CQFhkz6IjnA7WJrfInDeMw"
    fid, rk = parse_drive_folder_ref(url)
    assert fid == "0ByzVvtv0dZ91fmNQZDFrUGRLTjdlaml0TUE5SzdmSklUMUJ1OXI4aENFNmxXelYxYVdjaW8"
    assert rk == "0-CQFhkz6IjnA7WJrfInDeMw"
    assert build_folder_url(fid, rk) == url


def test_detect_unit_label():
    assert detect_unit_label("Unit-1.1.docx") == "Unit 1.1"
    assert detect_unit_label("CFOA-Syllabus.pdf") == "Syllabus"
    assert detect_unit_label("CFOA-Lab-Exercises.pdf") == "Lab / Practical"
    assert detect_unit_label("Important-Questons.docx") == "Question Bank"


def test_docx_extraction_and_chunking():
    docx_bytes = _make_sample_docx([
        "Introduction to Number Systems",
        "The binary number system uses base 2 with digits 0 and 1. " * 20,
        "The hexadecimal number system uses base 16 with digits 0-9 and A-F. " * 20,
    ])
    text = extract_text_from_bytes(docx_bytes, "Unit-1.1.docx")
    assert "Introduction to Number Systems" in text
    assert "hexadecimal" in text
    chunks = chunk_text(text, max_chars=450, overlap_chars=80)
    assert len(chunks) >= 2
    assert all(len(c) <= 650 for c in chunks)


def test_parse_quiz_json_strips_think_and_fences():
    raw = """<think>Let me design a binary question.</think>
```json
{
  "title": "Binary Basics Quiz",
  "questions": [
    {
      "type": "mcq",
      "marks": 2,
      "question": "What is the base of the binary number system?",
      "options": ["2", "8", "10", "16"],
      "answer": "2",
      "explanation": "Binary uses only digits 0 and 1.",
      "source": "Unit-1.1.docx",
    }
  ],
}
```"""
    quiz = parse_quiz_json(raw)
    assert quiz["title"] == "Binary Basics Quiz"
    assert len(quiz["questions"]) == 1
    assert quiz["total_marks"] == 2
    md = quiz_to_markdown(quiz)
    assert "Answer Key & Explanations" in md
    assert "Unit-1.1.docx" in md


def test_multilingual_system_prompts():
    assert "Telugu" in build_chat_system_prompt("student", "te", "CFOA", True)
    assert "తెలుగు" in build_chat_system_prompt("student", "te", "CFOA", True)
    assert "Hindi" in build_chat_system_prompt("teacher", "hi", "CFOA", True)
    assert "हिन्दी" in build_chat_system_prompt("teacher", "hi", "CFOA", True)
    assert "STRICTLY" in build_chat_system_prompt("student", "en", "CFOA", True)


def test_api_upload_rag_chat_and_settings(client):
    # Health check
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    # Upload a sample document
    content = (
        "Unit 1.1 Number Systems\n\n"
        "The decimal number system has radix 10 using digits 0 through 9. "
        "The binary number system has radix 2 using digits 0 and 1. "
        "Octal uses radix 8 and hexadecimal uses radix 16."
    ).encode("utf-8")
    r_up = client.post(
        "/api/sources/upload",
        files={"file": ("Unit-1.1.txt", content, "text/plain")},
    )
    assert r_up.status_code == 200
    doc_id = r_up.json()["document"]["id"]
    assert r_up.json()["stats"]["indexed_documents"] == 1

    # Verify RAG retrieval
    hits = retrieve_chunks("What is the radix of binary?")
    assert len(hits) == 1
    assert "Unit-1.1.txt" in hits[0]["doc_name"]

    # Offline grounded chat fallback works without API key
    r_chat = client.post(
        "/api/chat",
        json={"message": "What is binary radix?", "mode": "student", "language": "te"},
    )
    assert r_chat.status_code == 200
    data = r_chat.json()
    assert data["offline"] is True
    assert "తెలుగు" in data["reply"] or "Groq" in data["reply"]
    assert data["citations"][0]["name"] == "Unit-1.1.txt"

    # Settings update + Drive URL parsing + masked API key status
    r_set = client.put(
        "/api/settings",
        json={
            "course_title": "CFOA",
            "drive_folder_url": "https://drive.google.com/drive/folders/1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4",
            "llm_provider": "openrouter",
            "groq_api_key": "gsk_test_dummy_key_not_real",
        },
    )
    assert r_set.status_code == 200
    cfg = r_set.json()
    assert cfg["course_title"] == "CFOA"
    assert cfg["drive_folder_id"] == "1cBlIzNWSb1OeezvRtWa7VS3YpYFdSJW4"
    assert cfg["llm_provider"] == "openrouter"
    assert cfg["groq_configured"] is True
    assert "gsk_test_dummy_key_not_real" not in r_set.text  # never leak raw keys!

    # Optional Teacher PIN protection
    r_pin = client.put("/api/settings", json={"teacher_pin": "2468"})
    assert r_pin.status_code == 200
    assert r_pin.json()["teacher_pin_enabled"] is True

    # Reject delete without PIN
    assert client.delete(f"/api/sources/{doc_id}").status_code == 403
    # Allow delete with PIN
    assert client.delete(f"/api/sources/{doc_id}", headers={"X-Teacher-Pin": "2468"}).status_code == 200


def test_pwa_routes_served(client):
    assert client.get("/").status_code == 200
    assert "VidyaAI" in client.get("/").text
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/sw.js").status_code == 200


def test_openrouter_fallback_on_404(monkeypatch):
    import asyncio
    from backend import llm

    attempted = []

    async def fake_call_provider(provider, api_key, model, messages, **kwargs):
        attempted.append((provider, model))
        if model == "meta-llama/llama-3.3-70b-instruct:free":
            raise RuntimeError("OpenRouter error (404): unavailable for free")
        return "Quiz JSON OK"

    monkeypatch.setattr(llm, "_call_provider", fake_call_provider)
    res = asyncio.run(
        llm.generate_text(
            [{"role": "user", "content": "hi"}],
            primary_provider="openrouter",
            primary_model="meta-llama/llama-3.3-70b-instruct:free",
            groq_api_key="",
            openrouter_api_key="sk-or-test",
        )
    )
    assert res["text"] == "Quiz JSON OK"
    assert res["model"] == "google/gemma-4-31b-it:free"
    assert attempted[0] == ("openrouter", "meta-llama/llama-3.3-70b-instruct:free")
    assert attempted[1] == ("openrouter", "google/gemma-4-31b-it:free")


def test_quiz_validator_retries_on_empty_or_bad_json(monkeypatch):
    import asyncio
    from backend import llm

    responses = {
        "google/gemma-4-31b-it:free": "",
        "google/gemma-4-26b-a4b-it:free": "Sorry, I cannot comply right now.",
        "z-ai/glm-5.3:free": '[{"type":"mcq","question":"Base of binary?","options":["2","8","10","16"],"answer":"2"}]',
    }
    attempted = []

    async def fake_call_provider(provider, api_key, model, messages, **kwargs):
        attempted.append(model)
        val = responses.get(model, "")
        if not val:
            raise RuntimeError(f"{model} returned empty content")
        return val

    monkeypatch.setattr(llm, "_call_provider", fake_call_provider)
    res = asyncio.run(
        llm.generate_text(
            [{"role": "user", "content": "quiz"}],
            primary_provider="openrouter",
            primary_model="google/gemma-4-31b-it:free",
            groq_api_key="",
            openrouter_api_key="sk-or-test",
            validator=lambda txt: llm.parse_quiz_json(txt, fallback_title="Binary Quiz"),
        )
    )
    assert res["model"] == "z-ai/glm-5.3:free"
    assert res["validated"]["questions"][0]["answer"] == "2"
    assert len(attempted) == 3


def test_extract_message_text_variants():
    from backend.llm import _extract_message_text

    assert _extract_message_text({"content": [{"type": "text", "text": "Hello"}]}) == "Hello"
    assert _extract_message_text({"content": "<think>working..."}) == ""
    assert (
        _extract_message_text({"content": "", "reasoning": '{"questions":[{"question":"Q?"}]}'})
        == '{"questions":[{"question":"Q?"}]}'
    )
    with pytest.raises(ValueError, match="empty"):
        parse_quiz_json("")


def test_latex_conversion_user_examples():
    from backend.latex_utils import convert_latex_in_text

    ex1 = r"$(745)_8 = (7 \times 8^2) + (4 \times 8^1) + (5 \times 8^0) = 485_{10}$"
    assert convert_latex_in_text(ex1) == "(745)₈ = (7 × 8²) + (4 × 8¹) + (5 × 8⁰) = 485₁₀"

    ex2 = r"Binary to octal: $(110101)_2 \rightarrow 110\ 101 \rightarrow (65)_8$"
    assert convert_latex_in_text(ex2) == "Binary to octal: (110101)₂ → 110 101 → (65)₈"

    # Real currency should NOT be treated as LaTeX math
    assert convert_latex_in_text("Cost is $5 and $10 total.") == "Cost is $5 and $10 total."


def test_docx_export_endpoint_and_subscripts(client):
    md = (
        "# Teaching Notes\n\n"
        "Example: $(745)_8 = (7 \\times 8^2) + (4 \\times 8^1) + (5 \\times 8^0) = 485_{10}$\n\n"
        "Binary to octal: $(110101)_2 \\rightarrow 110\\ 101 \\rightarrow (65)_8$\n\n"
        "| Base | Name |\n| --- | --- |\n| 2 | Binary |\n| 8 | Octal |"
    )
    resp = client.post("/api/export/docx", json={"title": "Number Systems", "markdown": md})
    assert resp.status_code == 200
    assert "wordprocessingml.document" in resp.headers["content-type"]

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
    assert 'w:val="subscript"' in xml
    assert 'w:val="superscript"' in xml
    assert "×" in xml
    assert "→" in xml
    assert "<w:tbl>" in xml


def test_teaching_diary_schedule_skips_holidays_and_od(client):
    resp = client.post(
        "/api/schedule/preview",
        json={
            "start_date": "2026-01-26",
            "end_date": "2026-02-02",
            "class_days": ["Mon", "Wed", "Fri"],
            "timetable_text": "Mon: 1st hr (10:00)\nWed: 2nd hr (11:00)\nFri: 3rd hr (12:00)",
            "non_working_days_text": "2026-01-26 Republic Day\n2026-01-28 to 2026-01-30 Faculty Workshop (OD)",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    # Excluded dates: Jan 26 (Republic Day) + Jan 28, 29, 30 (3-day OD range) = 4; only Feb 2 (Mon) remains!
    assert data["session_count"] == 1
    assert data["sessions"][0]["date"] == "2026-02-02"
    assert data["skipped_count"] == 4
    assert any("Republic Day" in s["reason"] for s in data["skipped"])


def test_balanced_multi_source_retrieval(client):
    from backend.main import _retrieve_balanced_chunks

    r1 = client.post("/api/sources/upload", files={"file": ("Unit-1.1.txt", b"Binary base 2 digits 0 and 1. " * 10, "text/plain")})
    r2 = client.post("/api/sources/upload", files={"file": ("Unit-2.1.txt", b"Computer organization CPU and memory. " * 10, "text/plain")})
    id1, id2 = r1.json()["document"]["id"], r2.json()["document"]["id"]
    chunks = _retrieve_balanced_chunks("binary computer", [id1, id2], top_k=4, extra_keywords="")
    found_docs = {c["doc_id"] for c in chunks}
    assert id1 in found_docs and id2 in found_docs


def test_excel_timetable_skips_empty_days():
    from backend.schedule import build_teaching_calendar_summary

    tt = (
        "Sheet: Semester 1\n"
        "Day / Period | I | II | III | IV | V | VI\n"
        "Timing | 12.40-13.25 | 13.25-14.10\n"
        "Monday\n"
        "Tuesday | CFOA - Theory\n"
        "Wednesday | CFOA - Theory\n"
        "Thursday\n"
        "Friday | CFOA - Practical | CFOA - Practical\n"
        "Saturday | CFOA - Theory"
    )
    cal = build_teaching_calendar_summary(
        start_date_str="2026-01-05",  # Mon
        end_date_str="2026-01-11",    # Sun
        timetable_text=tt,
        class_days=["Mon", "Tue", "Wed", "Thu", "Fri"],
    )
    days = [s["day"] for s in cal["sessions"]]
    assert days == ["Tue", "Wed", "Fri", "Sat"]
    assert "CFOA - Practical" in cal["sessions"][2]["slot"]


def test_openrouter_daily_limit_jumps_to_groq(monkeypatch):
    import asyncio
    from backend import llm

    attempted = []

    async def fake_call_provider(provider, api_key, model, messages, **kwargs):
        attempted.append((provider, model))
        if provider == "openrouter":
            raise RuntimeError("OpenRouter (Free Models) error (429): Rate limit exceeded: free-models-per-day.")
        return "Groq OK"

    monkeypatch.setattr(llm, "_call_provider", fake_call_provider)
    res = asyncio.run(
        llm.generate_text(
            [{"role": "user", "content": "hi"}],
            primary_provider="openrouter",
            primary_model="google/gemma-4-31b-it:free",
            groq_api_key="gsk-test",
            openrouter_api_key="sk-or-test",
        )
    )
    assert res["provider"] == "groq"
    assert res["text"] == "Groq OK"
    # Must NOT waste retries on other OpenRouter models after free-models-per-day
    assert len([p for p, _ in attempted if p == "openrouter"]) == 1


def test_groq_fallback_on_deprecated_404(monkeypatch):
    import asyncio
    from backend import llm

    attempted = []

    async def fake_call_provider(provider, api_key, model, messages, **kwargs):
        attempted.append(model)
        if model == "qwen/qwen3-32b":
            raise RuntimeError("Groq error (404): model does not exist")
        return "GPT-OSS OK"

    monkeypatch.setattr(llm, "_call_provider", fake_call_provider)
    res = asyncio.run(
        llm.generate_text(
            [{"role": "user", "content": "hi"}],
            primary_provider="groq",
            primary_model="qwen/qwen3-32b",
            groq_api_key="gsk-test",
            openrouter_api_key="",
        )
    )
    assert res["model"] == "openai/gpt-oss-120b"
    assert res["text"] == "GPT-OSS OK"
    assert attempted == ["qwen/qwen3-32b", "openai/gpt-oss-120b"]


def test_xlsx_export_endpoint_multi_sheet(client):
    from openpyxl import load_workbook

    md = (
        "# CFOA Teaching Diary\n\n"
        "Course: CFOA | Term: Jan–Apr 2026\n\n"
        "## Teaching Diary\n"
        "| Session # | Date | Day | Period | Unit | Topic |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| 1 | 2026-01-06 | Tue | I | Unit 1.1 | $(745)_8 = 485_{10}$ |\n"
        "| 2 | 2026-01-07 | Wed | I | Unit 1.2 | $(110101)_2 \\rightarrow (65)_8$ |\n\n"
        "## Excluded Holidays & OD Days\n"
        "| Date | Day | Reason |\n"
        "| --- | --- | --- |\n"
        "| 2026-01-26 | Mon | Republic Day |\n\n"
        "## Unit-wise Summary\n"
        "| Unit | Sessions |\n"
        "| --- | --- |\n"
        "| Unit 1 | 2 |\n"
    )
    resp = client.post(
        "/api/export/xlsx",
        json={"title": "CFOA Teaching Diary", "markdown": md, "doc_type": "teaching_diary"},
    )
    assert resp.status_code == 200
    assert "spreadsheetml.sheet" in resp.headers["content-type"]

    wb = load_workbook(io.BytesIO(resp.content))
    assert "Teaching Diary" in wb.sheetnames
    assert "Excluded Holidays & OD Days" in wb.sheetnames
    assert "Unit-wise Summary" in wb.sheetnames

    ws = wb["Teaching Diary"]
    all_vals = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "(745)₈ = 485₁₀" in all_vals
    assert "(110101)₂ → (65)₈" in all_vals
    assert "$" not in all_vals


def test_unit_sort_order_for_teaching_diary():
    from backend.main import _unit_sort_key

    docs = [
        {"name": "Unit-3.2.docx", "unit_label": "Unit 3.2"},
        {"name": "CFOA-Lab-Exercises.pdf", "unit_label": "Lab / Practical"},
        {"name": "Unit-1.10.docx", "unit_label": "Unit 1.10"},
        {"name": "Unit-1.2.docx", "unit_label": "Unit 1.2"},
        {"name": "CFOA-Syllabus", "unit_label": "Syllabus"},
        {"name": "Unit-2.1.docx", "unit_label": "Unit 2.1"},
        {"name": "Unit-1.1.docx", "unit_label": "Unit 1.1"},
    ]
    ordered = [d["name"] for d in sorted(docs, key=_unit_sort_key)]
    assert ordered == [
        "CFOA-Syllabus",
        "Unit-1.1.docx",
        "Unit-1.2.docx",
        "Unit-1.10.docx",
        "Unit-2.1.docx",
        "Unit-3.2.docx",
        "CFOA-Lab-Exercises.pdf",
    ]


def test_curricular_plan_weekly_schedule_16_to_18_weeks(client):
    tt = (
        "Monday\n"
        "Tuesday | CFOA - Theory\n"
        "Wednesday | CFOA - Theory\n"
        "Thursday\n"
        "Friday | CFOA - Practical | CFOA - Practical\n"
        "Saturday | CFOA - Theory"
    )
    resp = client.post(
        "/api/schedule/preview",
        json={
            "doc_type": "curricular_plan",
            "start_date": "2026-01-05",
            "num_weeks": 17,
            "timetable_text": tt,
            "non_working_days_text": "2026-01-14 Sankranti\n2026-01-27 OD",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["week_count"] == 17
    assert len(data["weeks"]) == 17
    # Normal week has 5 hrs (Tue 1 + Wed 1 + Fri 2 + Sat 1)
    assert data["weeks"][0]["hours_available"] == 5
    # Week 2 includes Wed Jan 14 Sankranti -> 4 hrs
    assert data["weeks"][1]["hours_available"] == 4
    # Week 4 includes Tue Jan 27 OD -> 4 hrs
    assert data["weeks"][3]["hours_available"] == 4
    assert data["skipped_count"] == 2
    assert data["total_hours"] == 17 * 5 - 2


def test_curricular_plan_xlsx_exact_template(client):
    from openpyxl import load_workbook

    md = (
        "## Curricular Plan\n"
        "| S.No. | Month | Week (Start Date - End Date) | Hours Available | Paper | Topic Name | Additional Inputs / Value Addition | Curricular Activity - Activity | Curricular Activity - Hours Allotted | Co-curricular Activity - Activity | Co-curricular Activity - Hours Allotted |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| 1 | January | 05-Jan-2026 - 10-Jan-2026 | 5 | CFOA | Unit 1.1: Number Systems | Binary converter demo | Lecture & Worked Examples | 4 | Quiz & Group Discussion | 1 |\n"
        "| 2 | January | 12-Jan-2026 - 17-Jan-2026 | 4 | CFOA | Unit 1.2: Base Conversions | Practice worksheet | Problem Solving | 3 | Peer Seminar | 1 |\n"
    )
    resp = client.post(
        "/api/export/xlsx",
        json={"title": "CFOA Curricular Plan", "markdown": md, "doc_type": "curricular_plan"},
    )
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.content))
    ws = wb["Curricular Plan"]
    # Verify exact 2-row merged headers matching Curricular-Plan-Sample.pdf
    assert ws.cell(row=2, column=1).value == "S.No."
    assert ws.cell(row=2, column=2).value == "Month"
    assert ws.cell(row=2, column=3).value == "Week (Start Date - End Date)"
    assert ws.cell(row=2, column=4).value == "Hours Available"
    assert ws.cell(row=2, column=5).value == "Paper"
    assert ws.cell(row=2, column=6).value == "Topic Name"
    assert ws.cell(row=2, column=7).value == "Additional Inputs / Value Addition"
    assert ws.cell(row=2, column=8).value == "Curricular Activity"
    assert ws.cell(row=3, column=8).value == "Activity"
    assert ws.cell(row=3, column=9).value == "Hours Allotted"
    assert ws.cell(row=2, column=10).value == "Co-curricular Activity"
    assert ws.cell(row=3, column=10).value == "Activity"
    assert ws.cell(row=3, column=11).value == "Hours Allotted"
    # Verify Total row formulas
    assert ws.cell(row=6, column=1).value == "Total"
    assert ws.cell(row=6, column=4).value == "=SUM(D4:D5)"
    assert ws.cell(row=6, column=9).value == "=SUM(I4:I5)"
    assert ws.cell(row=6, column=11).value == "=SUM(K4:K5)"


def test_pptx_extraction_and_slide_ordering():
    import zipfile

    from backend.extractor import extract_text_from_bytes

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "ppt/slides/slide10.xml",
            (
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>Conclusion and Summary</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            ),
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            (
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>Kruskal's Minimum Spanning Tree</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            ),
        )
        zf.writestr(
            "ppt/slides/slide2.xml",
            (
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>Sort edges by weight</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            ),
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            (
                '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>Explain greedy cycle detection.</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:notes>"
            ),
        )
        # Media file should be ignored cleanly
        zf.writestr("ppt/media/image1.png", b"\x89PNG\r\n\x1a\n")

    raw = buf.getvalue()
    text = extract_text_from_bytes(raw, "Kruskal.pptx")
    i1 = text.index("[Slide 1]")
    i2 = text.index("[Slide 2]")
    i10 = text.index("[Slide 10]")
    assert i1 < i2 < i10
    assert "Kruskal's Minimum Spanning Tree" in text
    assert "Speaker Notes: Explain greedy cycle detection." in text
    assert "Conclusion and Summary" in text

    # Extensionless PK zip fallback should detect ppt/slides/ and avoid openpyxl error
    text_no_ext = extract_text_from_bytes(raw, "downloaded_deck", "application/octet-stream")
    assert "[Slide 1]" in text_no_ext


def test_drive_limits_configurable_and_pptx_mime(monkeypatch):
    from backend.drive_sync import _infer_mime_from_url_and_title, _int_env

    monkeypatch.setenv("TEST_DRIVE_CAP", "500")
    assert _int_env("TEST_DRIVE_CAP", 250, 10, 1000) == 500
    monkeypatch.setenv("TEST_DRIVE_CAP", "5000")
    assert _int_env("TEST_DRIVE_CAP", 250, 10, 1000) == 1000
    monkeypatch.setenv("TEST_DRIVE_CAP", "3")
    assert _int_env("TEST_DRIVE_CAP", 250, 10, 1000) == 10
    monkeypatch.setenv("TEST_DRIVE_CAP", "not-a-number")
    assert _int_env("TEST_DRIVE_CAP", 250, 10, 1000) == 250

    mime, is_folder = _infer_mime_from_url_and_title("", "Prim's Algorithm.pptx", "")
    assert not is_folder
    assert mime == "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def test_collect_entries_truncation_flag(monkeypatch):
    import asyncio

    import backend.drive_sync as ds

    fake_files = [
        ds.DriveEntry(
            file_id=f"file-{i}",
            name=f"doc-{i}.pdf",
            mime_type="application/pdf",
            is_folder=False,
            source_url=f"https://drive.google.com/file/d/file-{i}/view",
        )
        for i in range(5)
    ]

    async def fake_list_public(client, folder_id, resource_key=None):
        return "Test Folder", fake_files

    monkeypatch.setattr(ds, "_list_folder_public", fake_list_public)

    name, items, truncated = asyncio.run(
        ds._collect_entries(None, "folder-1234567890", None, max_files=3)
    )
    assert name == "Test Folder"
    assert len(items) == 3
    assert truncated is True

    _, exact_items, exact_truncated = asyncio.run(
        ds._collect_entries(None, "folder-1234567890", None, max_files=5)
    )
    assert len(exact_items) == 5
    assert exact_truncated is False


def test_drive_folder_path_tracking_and_storage(monkeypatch, client):
    import asyncio

    import backend.drive_sync as ds
    from backend.storage import list_documents, replace_drive_documents

    tree = {
        "root": (
            "Study-Material",
            [
                ds.DriveEntry("fld_dbms", "DBMS", "application/vnd.google-apps.folder", True, "https://drive.google.com/drive/folders/fld_dbms"),
                ds.DriveEntry("f_root", "Syllabus.pdf", "application/pdf", False, "https://drive.google.com/file/d/f_root/view"),
            ],
        ),
        "fld_dbms": (
            "DBMS",
            [
                ds.DriveEntry("fld_u1", "Unit-1", "application/vnd.google-apps.folder", True, "https://drive.google.com/drive/folders/fld_u1"),
                ds.DriveEntry("f_dbms", "DBMS-Notes.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", False, "https://drive.google.com/file/d/f_dbms/view"),
            ],
        ),
        "fld_u1": (
            "Unit-1",
            [
                ds.DriveEntry("f_er", "ER-Model.pdf", "application/pdf", False, "https://drive.google.com/file/d/f_er/view"),
            ],
        ),
    }

    async def fake_list_public(client_, folder_id, resource_key=None):
        return tree[folder_id]

    monkeypatch.setattr(ds, "_list_folder_public", fake_list_public)

    folder_name, items, truncated = asyncio.run(ds._collect_entries(None, "root", None))
    assert folder_name == "Study-Material"
    assert not truncated
    by_name = {it.name: it.folder_path for it in items}
    assert by_name["Syllabus.pdf"] == ""
    assert by_name["DBMS-Notes.docx"] == "DBMS"
    assert by_name["ER-Model.pdf"] == "DBMS/Unit-1"

    replace_drive_documents(
        "root",
        [
            {
                "external_id": it.file_id,
                "name": it.name,
                "folder_path": it.folder_path,
                "mime_type": it.mime_type,
                "source_url": it.source_url,
                "unit_label": "General",
                "chunks": [f"Sample text from {it.name}"],
                "status": "indexed",
            }
            for it in items
        ],
    )
    stored = {d["name"]: d["folder_path"] for d in list_documents()}
    assert stored["DBMS-Notes.docx"] == "DBMS"
    assert stored["ER-Model.pdf"] == "DBMS/Unit-1"
    resp = client.get("/api/sources")
    assert resp.status_code == 200
    api_docs = {d["name"]: d["folder_path"] for d in resp.json()["documents"]}
    assert api_docs["ER-Model.pdf"] == "DBMS/Unit-1"


def test_match_question_normalization_and_markdown():
    import json

    from backend.llm import parse_quiz_json, quiz_to_markdown

    payload = {
        "title": "DBMS Match Quiz",
        "questions": [
            # 1) Alias type + structured pairs (should deterministically shuffle B & compute matches)
            {
                "type": "match_the_following",
                "marks": 4,
                "question": "Match the SQL concepts:",
                "pairs": [
                    {"left": "PRIMARY KEY", "right": "Uniquely identifies a row"},
                    {"left": "FOREIGN KEY", "right": "Links two tables"},
                    {"left": "VIEW", "right": "Virtual table"},
                    {"left": "INDEX", "right": "Speeds up lookups"},
                ],
                "answer": {"1": "A", "2": "B", "3": "C", "4": "D"},
            },
            # 2) Inline Column A / Column B inside question string + alias 'matching'
            {
                "type": "matching",
                "marks": 3,
                "question": (
                    "Match Column A with Column B:\n"
                    "Column A:\n1. Stack\n2. Queue\n3. Tree\n"
                    "Column B:\nA. FIFO\nB. Hierarchical\nC. LIFO"
                ),
                "answer": "1-C, 2-A, 3-B",
            },
        ],
    }
    quiz = parse_quiz_json(json.dumps(payload))
    q1, q2 = quiz["questions"]

    assert q1["type"] == "match"
    assert q1["options"] == []
    assert len(q1["column_a"]) == 4 and len(q1["column_b"]) == 4
    # Must be shuffled (not trivially 1-A, 2-B, 3-C, 4-D)
    assert not all(q1["matches"].get(str(i + 1)) == chr(65 + i) for i in range(4))
    # Verify exact semantic mapping survived shuffling
    b_for_pk = q1["column_b"][ord(q1["matches"]["1"]) - 65]
    assert b_for_pk == "Uniquely identifies a row"
    assert "{" not in q1["answer"]

    assert q2["type"] == "match"
    assert q2["column_a"] == ["Stack", "Queue", "Tree"]
    assert q2["column_b"] == ["FIFO", "Hierarchical", "LIFO"]
    assert q2["matches"] == {"1": "C", "2": "A", "3": "B"}
    assert q2["answer"] == "1-C, 2-A, 3-B"

    md = quiz_to_markdown(quiz)
    assert "| Column A | Column B |" in md
    assert "| 1. PRIMARY KEY |" in md
    assert "1-C, 2-A, 3-B" in md


def test_parse_google_error_details():
    import json

    from backend.drive_sync import _parse_google_error

    api_err = json.dumps({
        "error": {
            "code": 403,
            "message": "The download quota for this file has been exceeded.",
            "errors": [{"reason": "downloadQuotaExceeded"}],
        }
    }).encode("utf-8")
    reason, msg = _parse_google_error(api_err)
    assert reason == "downloadQuotaExceeded"
    assert "download quota" in msg.lower()

    reason2, msg2 = _parse_google_error(b"<html>Too many requests / automated queries</html>")
    assert reason2 == "rateLimitExceeded"
    assert "rate limit" in msg2.lower()


def test_drive_403_falls_back_to_public_download(monkeypatch):
    import asyncio

    import backend.drive_sync as ds

    calls = []

    async def fake_download(client, url, params=None, headers=None):
        calls.append(url)
        if "googleapis.com/drive/v3/files/" in url:
            raise ds.DriveDownloadError(403, "API key not valid", "API_KEY_INVALID")
        if "drive.google.com/uc" in url:
            raise ds.DriveDownloadError(403, "Blocked", "")
        if "drive.usercontent.google.com/download" in url:
            return b"%PDF-1.4 sample content", "application/pdf"
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(ds, "_download_stream_capped", fake_download)
    entry = ds.DriveEntry(
        file_id="1NkXoHkzsSKAxj6XcrngUyA8l0j2n8NUX",
        name="CFOA-Lab-Exercises.pdf",
        mime_type="application/pdf",
        is_folder=False,
        source_url="https://drive.google.com/file/d/1NkXoHkzsSKAxj6XcrngUyA8l0j2n8NUX/view",
    )
    api_state = {"skip_api": False, "rate_hits": 0}
    data, name, mime = asyncio.run(ds._fetch_file_bytes(None, entry, "bad-key", api_state=api_state))
    assert data.startswith(b"%PDF-1.4")
    assert name == "CFOA-Lab-Exercises.pdf"
    assert mime == "application/pdf"
    # Fatal API key error trips circuit breaker so remaining files skip straight to public download
    assert api_state["skip_api"] is True
    assert any("drive.usercontent.google.com" in u for u in calls)


def test_groq_reasoning_effort_low_and_combined_errors(monkeypatch):
    import asyncio

    import httpx
    import backend.llm as llm

    seen_payloads = []

    class FakeResp:
        def __init__(self, status_code, data):
            self.status_code = status_code
            self._data = data
            self.text = str(data)

        def json(self):
            return self._data

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            seen_payloads.append(dict(json or {}))
            if len(seen_payloads) == 1:
                return FakeResp(400, {"error": {"message": "Unknown reasoning_effort field"}})
            return FakeResp(200, {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    out = asyncio.run(
        llm._call_provider(
            "groq",
            "gsk_test",
            "openai/gpt-oss-120b",
            [{"role": "user", "content": "hi"}],
            max_tokens=5000,
        )
    )
    assert out == "OK"
    assert seen_payloads[0].get("reasoning_effort") == "low"
    assert "reasoning_effort" not in seen_payloads[1]

    async def fake_fail(provider, key, model, messages, **kwargs):
        raise RuntimeError(f"{provider} ({model}) failed")

    monkeypatch.setattr(llm, "_call_provider", fake_fail)
    try:
        asyncio.run(
            llm.generate_text(
                [{"role": "user", "content": "hi"}],
                primary_provider="groq",
                primary_model="openai/gpt-oss-120b",
                groq_api_key="gsk_test",
                openrouter_api_key="sk-or-test",
            )
        )
        assert False, "Expected RuntimeError"
    except RuntimeError as exc:
        msg = str(exc)
        assert "Primary error:" in msg
        assert "groq (openai/gpt-oss-120b)" in msg
        assert "openrouter (openrouter/free)" in msg


def test_compact_diary_assembly_and_excel_export(client):
    from openpyxl import load_workbook

    from backend.schedule import assemble_teaching_diary_markdown, parse_compact_diary_rows

    sessions = [
        {"session": "1", "date": "2026-07-13", "day": "Mon", "slot": "13:25-14:10"},
        {"session": "2", "date": "2026-07-16", "day": "Thu", "slot": "13:25-14:10"},
        {"session": "3", "date": "2026-07-18", "day": "Sat", "slot": "15:45-16:30"},
        {"session": "4", "date": "2026-07-20", "day": "Mon", "slot": "13:25-14:10"},
    ]
    skipped = [{"date": "2026-07-15", "day": "Wed", "reason": "Faculty Workshop (OD)"}]
    llm_compact = (
        "1 | Unit 1 | 1.1 Intro to Data Science | Lecture & PPT | Concept check\n"
        "2 | Unit 1 | 1.2 Data Science Lifecycle | Whiteboard diagram | 5-Q quiz\n"
        "3 | Unit 2 | 2.1 Data Wrangling Basics | Live Python demo | Hands-on lab\n"
        "4 | Unit 2 | 2.2 Missing Value Handling | Case study | Practice sheet\n"
    )
    parsed = parse_compact_diary_rows(llm_compact, expected_count=4)
    assert len(parsed) == 4
    assert parsed[3]["unit"] == "Unit 2"

    # Full 9-column table line also parses cleanly; truncated row without topic is ignored
    full_line = (
        "| 1 | 2026-07-13 | Mon | 13:25-14:10 | Unit 1 | Intro | Lecture | Quiz | Planned |\n"
        "| 2 | 2026-07-16 | Thu | 13:25-14:10 | Unit"
    )
    parsed_full = parse_compact_diary_rows(full_line, expected_count=2)
    assert list(parsed_full.keys()) == [1]

    md = assemble_teaching_diary_markdown(
        title="Data Science Teaching Diary",
        sessions=sessions,
        skipped=skipped,
        llm_text=llm_compact,
        course_title="Data Science",
    )
    assert "## Teaching Diary" in md
    assert "| 1 | 2026-07-13 | Mon | 13:25 to 14:10 | Unit 1 | 1.1 Intro to Data Science |" in md
    assert "| 4 | 2026-07-20 | Mon | 13:25 to 14:10 | Unit 2 | 2.2 Missing Value Handling |" in md
    assert "| Completed |" in md
    assert "## Excluded Holidays & OD Days" in md
    assert "Faculty Workshop (OD)" in md
    assert "## Unit-wise Summary" in md
    assert "| Unit 1 |" in md and "| 2 |" in md

    resp = client.post(
        "/api/export/xlsx",
        json={"title": "Data Science Diary", "markdown": md, "doc_type": "teaching_diary"},
    )
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.content))
    assert "Teaching Diary" in wb.sheetnames
    assert "Excluded Holidays" in " ".join(wb.sheetnames)


def test_reject_truncated_and_provider_reasoning_flags(monkeypatch):
    import asyncio

    import httpx
    import backend.llm as llm

    seen = []

    class FakeResp:
        def __init__(self, status_code, data):
            self.status_code = status_code
            self._data = data
            self.text = str(data)

        def json(self):
            return self._data

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            seen.append(dict(json or {}))
            if json.get("model") == "qwen/qwen3.8-27b":
                return FakeResp(200, {"choices": [{"message": {"content": "| 1 | Unit"}, "finish_reason": "length"}]})
            return FakeResp(200, {"choices": [{"message": {"content": "complete"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    try:
        asyncio.run(
            llm._call_provider(
                "groq",
                "gsk_test",
                "qwen/qwen3.8-27b",
                [{"role": "user", "content": "hi"}],
                reject_truncated=True,
            )
        )
        assert False, "Expected truncation error"
    except RuntimeError as exc:
        assert "truncated" in str(exc).lower()
    assert seen[0].get("reasoning_effort") == "none"

    out = asyncio.run(
        llm._call_provider(
            "openrouter",
            "sk-or-test",
            "google/gemma-4-31b-it:free",
            [{"role": "user", "content": "hi"}],
            reject_truncated=True,
        )
    )
    assert out == "complete"
    assert seen[1].get("reasoning") == {"effort": "low"}


def test_diary_grounding_prompt_and_subject_aware_syllabus(client):
    from backend.llm import build_document_prompts
    from backend.main import _read_relevant_docs_text
    from backend.storage import replace_drive_documents

    # 1) Prompt must NEVER say "No course files synced yet" when syllabus text is present,
    #    and must explicitly forbid inventing unmentioned topics.
    msgs = build_document_prompts(
        doc_type="teaching_diary",
        title="Data Science",
        topic="Data Science",
        custom_type_label="",
        extra_instructions="",
        duration_or_length="",
        audience_level="",
        language="en",
        course_title="Study-Material",
        context_block="",
        diary_schedule_block="### SYLLABUS SOURCES\nUnit 1: Python Basics\nUnit 2: Pandas & Visualization",
        compact_diary_count=30,
        has_syllabus_text=True,
    )
    sys_msg, usr_msg = msgs[0]["content"], msgs[1]["content"]
    assert "No course files synced yet" not in usr_msg
    assert "generate a well-structured template" not in usr_msg
    assert "STRICTLY use ONLY the units, topics, and subtopics" in sys_msg
    assert "NEVER invent" in sys_msg
    assert "Data Science" in sys_msg

    # 2) Multi-subject syllabus PDF: Data Science section sits far past char 12,000,
    #    yet _read_relevant_docs_text must retrieve the Data Science chunks + continuation in order.
    filler = "C Programming loops arrays pointers structures functions. " * 40
    ds_part1 = "Paper: Data Science\nUnit 1: Statistical Foundations and EDA\nUnit 2: Python Pandas"
    ds_part2 = "Unit 3: Data Visualization with Matplotlib\nUnit 4: Regression Models\nUnit 5: Evaluation Metrics"
    chunks = [filler, filler, filler, filler, filler, ds_part1, ds_part2]
    replace_drive_documents(
        "test-grounding",
        [
            {
                "id": "drv_multisyl",
                "external_id": "multisyl",
                "name": "All-Subjects-Syllabus.pdf",
                "folder_path": "",
                "mime_type": "application/pdf",
                "unit_label": "Syllabus",
                "chunks": chunks,
                "status": "indexed",
            }
        ],
    )
    text, used = _read_relevant_docs_text(
        ["drv_multisyl"],
        query_hint="Data Science",
        max_total_chars=2500,
        max_per_doc=2500,
        sort_by_unit=True,
    )
    assert len(used) == 1
    assert "Unit 1: Statistical Foundations and EDA" in text
    assert "Unit 5: Evaluation Metrics" in text
    assert text.index("Unit 1:") < text.index("Unit 5:")


def test_unit_extraction_allocation_and_extraneous_cap():
    from backend.llm import build_document_prompts
    from backend.schedule import (
        assemble_teaching_diary_markdown,
        build_unit_allocation_plan,
        extract_unit_numbers,
        find_extraneous_units,
    )

    # Roman numerals without colons + textbook stray "Chapter 12" ignored
    syl = (
        "UNIT I Python IDEs and Setup\n"
        "UNIT II NumPy Arrays and Indexing\n"
        "Unit III Universal Functions\n"
        "UNIT IV Pandas Series and DataFrames\n"
        "Unit V Data Cleaning and IQR\n"
        "Reference: See Chapter 12 of McKinney book."
    )
    units = extract_unit_numbers(syl)
    assert units == [1, 2, 3, 4, 5]

    # Ensure "Unit Introduction" does NOT trigger false unit match
    assert extract_unit_numbers("Unit Introduction to course outcomes") == []

    # Explicit 51-session allocation across 5 units + Revision
    alloc = build_unit_allocation_plan(units, 51, item_label="session")
    assert "5 UNITS ONLY" in alloc
    assert "MAX UNIT IS Unit 5" in alloc
    assert "DO NOT create Unit 6" in alloc
    assert "Unit 1:" in alloc and "Unit 5:" in alloc
    assert "Revision / Assessment:" in alloc

    # Extraneous units detection catches Unit 6..9
    assert find_extraneous_units("1 | Unit 1 | ...\n40 | Unit 6 | Regression\n48 | Unit 9 | Project", 5) == [6, 9]
    assert find_extraneous_units("1 | Unit 1 | ...\n50 | Unit V | Review", 5) == []

    # Prompt embeds strict unit cap
    msgs = build_document_prompts(
        doc_type="teaching_diary",
        title="Data Science",
        topic="Data Science",
        custom_type_label="",
        extra_instructions="",
        duration_or_length="",
        audience_level="",
        language="en",
        course_title="Data Science",
        context_block="",
        diary_schedule_block=alloc,
        compact_diary_count=51,
        has_syllabus_text=True,
        max_unit_num=5,
    )
    assert "ONLY Units 1–5" in msgs[0]["content"]
    assert "DO NOT create Unit 6" in msgs[0]["content"]

    # Roman unit label normalizes to Arabic in assembled Unit-wise Summary
    md = assemble_teaching_diary_markdown(
        title="DS Diary",
        sessions=[
            {"session": "1", "date": "2026-07-13", "day": "Mon", "slot": "13:25-14:10"},
            {"session": "2", "date": "2026-07-14", "day": "Tue", "slot": "13:25-14:10"},
        ],
        skipped=[],
        llm_text="1 | UNIT I | Python IDEs | Lecture | Quiz\n2 | Unit 1 | Jupyter | Demo | Lab",
    )
    assert "| Unit 1 | Python IDEs, Jupyter | 2 |" in md


def test_diary_time_slots_excel_headers_and_status_by_date():
    from datetime import date
    from openpyxl import Workbook

    from backend.extractor import extract_text_from_bytes
    from backend.schedule import (
        _count_slots_in_note,
        assemble_teaching_diary_markdown,
        format_time_slot,
    )

    # 1) Time slot extraction strips subject text and normalizes separators to "to"
    assert format_time_slot("12:40 to 13:25 Data Science - Theory") == "12:40 to 13:25"
    assert format_time_slot("13:25-14:10 | 14:10–14:55 Lab") == "13:25 to 14:10, 14:10 to 14:55"
    assert format_time_slot("9.30-10.15 AM Theory") == "9:30 to 10:15 AM"
    assert format_time_slot("CFOA - Theory") == "CFOA - Theory"

    # 2) Period counting uses time ranges instead of over-counting "time | subject"
    assert _count_slots_in_note("12:40 to 13:25 Data Science - Theory") == 1
    assert _count_slots_in_note("13:25-14:10 | 14:10-14:55 Practical") == 2

    # 3) Excel timetable header-to-cell mapping preserves exact time slots
    wb = Workbook()
    ws = wb.active
    ws.append(["Day", "12:40 to 13:25", "13:25 to 14:10", "15:45 to 16:30"])
    ws.append(["Monday", None, None, None])
    ws.append(["Tuesday", "Data Science - Theory", None, None])
    ws.append(["Friday", None, "Data Science - Theory", "Data Science - Lab"])
    buf = io.BytesIO()
    wb.save(buf)
    extracted = extract_text_from_bytes(buf.getvalue(), "Timetable.xlsx")
    assert "Tuesday | 12:40 to 13:25 Data Science - Theory" in extracted
    assert "Friday | 13:25 to 14:10 Data Science - Theory | 15:45 to 16:30 Data Science - Lab" in extracted

    # 4) Status is Completed for past dates AND today, Planned ONLY for future dates
    md = assemble_teaching_diary_markdown(
        title="Data Science Diary",
        sessions=[
            {"session": "1", "date": "2026-12-24", "day": "Thu", "slot": "12:40 to 13:25 Data Science - Theory"},
            {"session": "2", "date": "2026-12-25", "day": "Fri", "slot": "13:25-14:10"},
            {"session": "3", "date": "2026-12-26", "day": "Sat", "slot": "15:45-16:30, 16:30-17:15 Lab"},
        ],
        skipped=[],
        llm_text=(
            "1 | Unit 1 | Topic A | Lecture | Quiz\n"
            "2 | Unit 1 | Topic B | Demo | Practice\n"
            "3 | Unit 1 | Topic C | Lab | Exercise\n"
        ),
        today_date=date(2026, 12, 25),
    )
    assert "| 1 | 2026-12-24 | Thu | 12:40 to 13:25 | Unit 1 | Topic A | Lecture | Quiz | Completed |" in md
    assert "| 2 | 2026-12-25 | Fri | 13:25 to 14:10 | Unit 1 | Topic B | Demo | Practice | Completed |" in md
    assert "| 3 | 2026-12-26 | Sat | 15:45 to 16:30, 16:30 to 17:15 | Unit 1 | Topic C | Lab | Exercise | Planned |" in md


def test_html_tags_cleaned_in_exports_and_prompt(client):
    import io
    import zipfile
    from openpyxl import load_workbook
    from backend.llm import build_document_prompts

    md = (
        "# Assignment 1\n\n"
        "| Section | Question |\n"
        "| --- | --- |\n"
        "| A | Answer in short: <br>1. Define <b>hardware</b> <br>2. Explain <i>RAM</i> |\n"
        "| B | List items: <ul><li>First item</li><li>Second item</li></ul> |\n"
        "| C | Use the HTML tag `<div>` as a container <br>Next line |\n"
    )

    # 1) Word (.docx) export converts <br> to <w:br/>, strips stray HTML tags, preserves `<div>`
    docx_resp = client.post("/api/export/docx", json={"title": "Assignment 1", "markdown": md})
    assert docx_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(docx_resp.content)) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "<w:br/>" in doc_xml
    assert "&lt;br&gt;" not in doc_xml
    assert "&lt;b&gt;" not in doc_xml
    assert "&lt;i&gt;" not in doc_xml
    assert "&lt;ul&gt;" not in doc_xml
    assert "&lt;li&gt;" not in doc_xml
    assert "• First item" in doc_xml
    assert "• Second item" in doc_xml
    assert "&lt;div&gt;" in doc_xml

    # 2) Excel (.xlsx) export converts <br> to newlines, strips stray HTML tags, preserves `<div>`
    xlsx_resp = client.post("/api/export/xlsx", json={"title": "Assignment 1", "markdown": md})
    assert xlsx_resp.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_resp.content))
    ws = wb.active
    all_cells = [str(cell.value) for row in ws.iter_rows() for cell in row if cell.value is not None]
    joined = "\n".join(all_cells)
    assert "<br>" not in joined.lower()
    assert "<b>" not in joined.lower()
    assert "<i>" not in joined.lower()
    assert "<li>" not in joined.lower()
    assert "Answer in short: \n1. Define hardware \n2. Explain RAM" in joined
    assert "• First item\n• Second item" in joined
    assert "<div>" in joined
    assert "Use the HTML tag <div> as a container \nNext line" in joined

    # 3) Document generation system prompt instructs the LLM not to emit raw HTML tags
    sys_prompt, _ = build_document_prompts(
        doc_type="assignment",
        title="Assignment 1",
        topic="Unit 1",
        custom_type_label="",
        extra_instructions="",
        duration_or_length="1 hour",
        audience_level="Degree",
        language="en",
        course_title="CFOA",
        context_block="Sample notes.",
    )
    assert "NO RAW HTML" in sys_prompt["content"]


def test_curricular_plan_12_to_18_weeks_and_no_inverted_last_week(client):
    from datetime import datetime

    # 1) Exact screenshot scenario: Jan 4 -> Apr 16, 2027 is 15 weeks, even when num_weeks=16
    resp = client.post(
        "/api/schedule/preview",
        json={
            "doc_type": "curricular_plan",
            "start_date": "2027-01-04",
            "end_date": "2027-04-16",
            "num_weeks": 16,
            "hours_per_week": 6,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["week_count"] == 15
    assert len(data["weeks"]) == 15
    assert data["weeks"][-1]["week_range"] == "12-Apr-2027 - 16-Apr-2027"
    assert data["weeks"][-1]["hours_available"] > 0
    for w in data["weeks"]:
        s_str, e_str = w["week_range"].split(" - ")
        s_dt = datetime.strptime(s_str, "%d-%b-%Y").date()
        e_dt = datetime.strptime(e_str, "%d-%b-%Y").date()
        assert s_dt <= e_dt
        assert e_dt <= datetime(2027, 4, 16).date()

    # 2) Explicit 12-week semester without end date
    r12 = client.post(
        "/api/schedule/preview",
        json={
            "doc_type": "curricular_plan",
            "start_date": "2027-01-04",
            "num_weeks": 12,
            "hours_per_week": 4,
        },
    )
    assert r12.status_code == 200
    assert r12.json()["week_count"] == 12
    assert len(r12.json()["weeks"]) == 12

    # 3) Explicit 18-week maximum semester
    r18 = client.post(
        "/api/schedule/preview",
        json={
            "doc_type": "curricular_plan",
            "start_date": "2027-01-04",
            "num_weeks": 18,
            "hours_per_week": 4,
        },
    )
    assert r18.status_code == 200
    assert r18.json()["week_count"] == 18

    # 4) Shorter than 12 weeks date span never emits an inverted week past end_date
    r_short = client.post(
        "/api/schedule/preview",
        json={
            "doc_type": "curricular_plan",
            "start_date": "2027-01-04",
            "end_date": "2027-03-12",  # 10 weeks
            "num_weeks": 12,
            "hours_per_week": 4,
        },
    )
    assert r_short.status_code == 200
    short_data = r_short.json()
    assert short_data["week_count"] == 10
    assert short_data["weeks"][-1]["week_range"] == "08-Mar-2027 - 12-Mar-2027"

    # 5) Out-of-bounds week counts are rejected by API validation
    assert client.post("/api/schedule/preview", json={"doc_type": "curricular_plan", "num_weeks": 11}).status_code == 422
    assert client.post("/api/schedule/preview", json={"doc_type": "curricular_plan", "num_weeks": 19}).status_code == 422


def test_teacher_pin_protects_endpoints_and_library(client, monkeypatch):
    from backend import main as main_mod
    from backend.storage import save_artifact

    main_mod._pin_failures.clear()

    # Seed one private teacher diary and one student quiz
    teacher_art = save_artifact(
        doc_type="teaching_diary",
        title="Private Faculty Diary",
        topic="Unit 1",
        language="en",
        mode="teacher",
        source_names=["Syllabus.pdf"],
        content_markdown="# Private Diary",
    )
    student_art = save_artifact(
        doc_type="quiz",
        title="Student Practice Quiz",
        topic="Unit 1",
        language="en",
        mode="student",
        source_names=["Unit-1.docx"],
        content_markdown="# Student Quiz",
    )

    # Configure Teacher PIN via Settings (open before first PIN is set)
    r_set = client.put("/api/settings", json={"teacher_pin": "246810"})
    assert r_set.status_code == 200
    assert r_set.json()["teacher_pin_enabled"] is True
    assert r_set.json()["teacher_pin_source"] == "settings"
    tok1 = r_set.json()["teacher_token"]
    assert tok1

    # 1) Unauthenticated calls to teacher routes are blocked (403)
    assert client.put("/api/settings", json={"course_title": "Hacked"}).status_code == 403
    assert client.post("/api/schedule/preview", json={"doc_type": "teaching_diary"}).status_code == 403
    assert client.post("/api/generate/document", json={"doc_type": "teaching_notes"}).status_code == 403
    assert client.patch(f"/api/artifacts/{teacher_art['id']}/share", json={"share_with_students": True}).status_code == 403
    assert client.delete(f"/api/artifacts/{teacher_art['id']}").status_code == 403

    # 2) Unauthenticated Saved Library hides teacher artifact even if view_mode=teacher is spoofed
    stu_list = client.get("/api/artifacts?view_mode=teacher").json()["artifacts"]
    stu_ids = [a["id"] for a in stu_list]
    assert student_art["id"] in stu_ids
    assert teacher_art["id"] not in stu_ids
    assert client.get(f"/api/artifacts/{teacher_art['id']}").status_code == 403
    assert client.get(f"/api/artifacts/{student_art['id']}").status_code == 200

    # 3) Authenticated teacher sees both items and can selectively share/unshare
    t_headers = {"X-Teacher-Token": tok1}
    assert client.get("/api/auth/status", headers=t_headers).json()["teacher_unlocked"] is True
    tea_ids = [a["id"] for a in client.get("/api/artifacts", headers=t_headers).json()["artifacts"]]
    assert teacher_art["id"] in tea_ids
    assert student_art["id"] in tea_ids

    # Teacher shares the diary -> student can now view it
    assert client.patch(
        f"/api/artifacts/{teacher_art['id']}/share",
        headers=t_headers,
        json={"share_with_students": True},
    ).status_code == 200
    assert teacher_art["id"] in [a["id"] for a in client.get("/api/artifacts").json()["artifacts"]]
    assert client.get(f"/api/artifacts/{teacher_art['id']}").status_code == 200

    # Teacher unshares -> hidden again
    client.patch(
        f"/api/artifacts/{teacher_art['id']}/share",
        headers=t_headers,
        json={"share_with_students": False},
    )
    assert client.get(f"/api/artifacts/{teacher_art['id']}").status_code == 403

    # 4) Wrong PIN rate-limiting (5 failures -> 429)
    for _ in range(5):
        assert client.post("/api/auth/teacher", json={"pin": "000000"}).status_code == 403
    assert client.post("/api/auth/teacher", json={"pin": "246810"}).status_code == 429

    # Clear rate limit bucket to test unlock + PIN rotation + env fallback
    main_mod._pin_failures.clear()
    r_unlock = client.post("/api/auth/teacher", json={"pin": "246810"})
    assert r_unlock.status_code == 200
    tok2 = r_unlock.json()["token"]
    assert client.post("/api/schedule/preview", headers={"X-Teacher-Token": tok2}, json={"doc_type": "teaching_diary"}).status_code == 200

    # 5) Rotating PIN immediately invalidates previous tokens
    r_rot = client.put("/api/settings", headers={"X-Teacher-Token": tok2}, json={"teacher_pin": "998877"})
    assert r_rot.status_code == 200
    tok3 = r_rot.json()["teacher_token"]
    assert client.post("/api/schedule/preview", headers={"X-Teacher-Token": tok2}, json={"doc_type": "teaching_diary"}).status_code == 403
    assert client.post("/api/schedule/preview", headers={"X-Teacher-Token": tok3}, json={"doc_type": "teaching_diary"}).status_code == 200

    # 6) Clearing DB PIN allows TEACHER_PIN env var fallback
    monkeypatch.setenv("TEACHER_PIN", "envsecret")
    r_clr = client.put("/api/settings", headers={"X-Teacher-Token": tok3}, json={"clear_teacher_pin": True})
    assert r_clr.status_code == 200
    assert r_clr.json()["teacher_pin_enabled"] is True
    assert r_clr.json()["teacher_pin_source"] == "env"
    assert client.post("/api/auth/teacher", json={"pin": "envsecret"}).status_code == 200
    assert client.get(f"/api/artifacts/{teacher_art['id']}").status_code == 403
    main_mod._pin_failures.clear()


