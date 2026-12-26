"""Unified Groq & OpenRouter free-tier LLM client, multilingual prompt builder, and JSON quiz parser."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

PROVIDER_CONFIGS: dict[str, dict[str, Any]] = {
    "groq": {
        "label": "Groq (Free Tier)",
        "base_url": "https://api.groq.com/openai/v1/chat/completions",
        "default_model": "openai/gpt-oss-120b",
        "models": [
            {"id": "openai/gpt-oss-120b", "label": "GPT-OSS 120B (Recommended, Fastest 500 tok/s)"},
            {"id": "openai/gpt-oss-20b", "label": "GPT-OSS 20B (Ultra Fast)"},
            {"id": "qwen/qwen3.8-27b", "label": "Qwen 3.8 27B (Great for Telugu & Hindi)"},
        ],
    },
    "openrouter": {
        "label": "OpenRouter (Free Models)",
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "google/gemma-4-31b-it:free",
        "models": [
            {"id": "google/gemma-4-31b-it:free", "label": "Gemma 4 31B IT (Free, Best Multilingual)"},
            {"id": "openrouter/free", "label": "OpenRouter Free Auto-Router (Never expires)"},
            {"id": "google/gemma-4-26b-a4b-it:free", "label": "Gemma 4 26B A4B (Free, Fast)"},
            {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "label": "Nemotron 3 Ultra 550B (Free)"},
            {"id": "nvidia/nemotron-3.5-lightning:free", "label": "Nemotron 3.5 Lightning (Free, Fast)"},
            {"id": "z-ai/glm-5.3:free", "label": "GLM 5.3 (Free, Strong JSON & Reasoning)"},
        ],
    },
}

GROQ_FALLBACK_MODELS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen/qwen3.8-27b",
]

OPENROUTER_FALLBACK_MODELS = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "z-ai/glm-5.3:free",
    "nvidia/nemotron-3.5-lightning:free",
    "openrouter/free",
]

LANGUAGE_INSTRUCTIONS: dict[str, str] = {
    "en": "Respond in clear, well-structured English.",
    "te": (
        "Respond strictly in natural, grammatically accurate Telugu (తెలుగు script). "
        "Keep essential technical terms, acronyms, formulas, and file names in English "
        "inside parentheses where helpful for students (e.g., ద్వియాంశ సంఖ్యా వ్యవస్థ (Binary Number System))."
    ),
    "hi": (
        "Respond strictly in natural, grammatically accurate Hindi (हिन्दी / Devanagari script). "
        "Keep essential technical terms, acronyms, formulas, and file names in English "
        "inside parentheses where helpful for students (e.g., द्विआधारी संख्या प्रणाली (Binary Number System))."
    ),
}

LANGUAGE_NAMES = {"en": "English", "te": "Telugu (తెలుగు)", "hi": "Hindi (हिन्दी)"}


class LLMNotConfiguredError(RuntimeError):
    """Raised when neither Groq nor OpenRouter API key is configured."""


def _clean_model_output(text: str) -> str:
    """Strip reasoning <think>...</think> blocks (including unclosed trailing think tags)."""
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE)
    # Remove any unclosed <think>... if no JSON object appears inside
    if re.search(r"<think>", cleaned, re.IGNORECASE) and "{" not in cleaned.split("<think>")[-1]:
        cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


def _extract_message_text(message: dict[str, Any]) -> str:
    """Extract text from OpenAI/OpenRouter message content (string, parts list, or reasoning fallback)."""
    raw_content = message.get("content")
    text = ""
    if isinstance(raw_content, str):
        text = raw_content
    elif isinstance(raw_content, list):
        parts = []
        for part in raw_content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
        text = "\n".join(parts)

    cleaned = _clean_model_output(text)
    if cleaned:
        return cleaned

    # Some reasoning models put output in reasoning / reasoning_content when content is empty
    for field in ("reasoning", "reasoning_content"):
        r_val = message.get(field)
        if isinstance(r_val, str) and "{" in r_val and "}" in r_val:
            return _clean_model_output(r_val)
    return ""


async def _call_provider(
    provider: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.35,
    max_tokens: int = 2400,
    json_mode: bool = False,
    reject_truncated: bool = False,
) -> str:
    cfg = PROVIDER_CONFIGS[provider]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/RKMEDURI/agentic_ai_free"
        headers["X-Title"] = "VidyaAI Academic Agent"

    payload: dict[str, Any] = {
        "model": model or cfg["default_model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    used_model = payload["model"]
    if provider == "groq" and used_model.startswith("openai/gpt-oss-"):
        payload["reasoning_effort"] = "low"
    elif provider == "groq" and used_model.startswith("qwen/qwen3.8"):
        payload["reasoning_effort"] = "none"
    elif provider == "openrouter" and used_model != "openrouter/free":
        payload["reasoning"] = {"effort": "low"}
    if json_mode and provider == "groq":
        payload["response_format"] = {"type": "json_object"}

    timeout = httpx.Timeout(connect=12.0, read=42.0, write=15.0, pool=12.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(cfg["base_url"], headers=headers, json=payload)
        # If a provider/model rejects reasoning params, retry once without them
        if resp.status_code == 400 and (
            ("reasoning_effort" in payload or "reasoning" in payload)
            and "reasoning" in resp.text.lower()
        ):
            payload.pop("reasoning_effort", None)
            payload.pop("reasoning", None)
            resp = await client.post(cfg["base_url"], headers=headers, json=payload)

    if resp.status_code != 200:
        detail = resp.text[:300]
        try:
            err_json = resp.json()
            detail = err_json.get("error", {}).get("message") or detail
        except Exception:
            pass
        raise RuntimeError(f"{cfg['label']} error ({resp.status_code}): {detail}")

    data = resp.json()
    if data.get("error"):
        err_msg = data["error"].get("message") if isinstance(data["error"], dict) else str(data["error"])
        raise RuntimeError(f"{cfg['label']} error: {err_msg}")
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"{cfg['label']} returned no choices.")
    message = choices[0].get("message") or {}
    finish_reason = choices[0].get("finish_reason") or ""
    cleaned = _extract_message_text(message)
    if not cleaned:
        raise RuntimeError(
            f"{cfg['label']} ({model}) returned empty content (finish_reason={finish_reason or 'unknown'})."
        )
    if reject_truncated and finish_reason == "length":
        raise RuntimeError(
            f"{cfg['label']} ({model}) truncated output before finishing (finish_reason=length)."
        )
    return cleaned


async def generate_text(
    messages: list[dict[str, str]],
    *,
    primary_provider: str,
    primary_model: str | None,
    groq_api_key: str | None,
    openrouter_api_key: str | None,
    temperature: float = 0.35,
    max_tokens: int = 2400,
    json_mode: bool = False,
    reject_truncated: bool = False,
    validator: Any | None = None,
    total_budget_seconds: float = 75.0,
) -> dict[str, Any]:
    """Call the primary free LLM provider with automatic fallback across models/providers.

    If ``validator`` is provided (callable taking raw text), any exception raised by it
    triggers automatic fallback to the next candidate model.
    """
    candidates: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(prov: str, key: str, model_id: str) -> None:
        if not key or (prov, model_id) in seen:
            return
        seen.add((prov, model_id))
        candidates.append((prov, key, model_id))

    primary = primary_provider if primary_provider in PROVIDER_CONFIGS else "groq"
    secondary = "openrouter" if primary == "groq" else "groq"

    keys = {"groq": (groq_api_key or "").strip(), "openrouter": (openrouter_api_key or "").strip()}
    if keys[primary]:
        model = (primary_model or "").strip() or PROVIDER_CONFIGS[primary]["default_model"]
        _add(primary, keys[primary], model)
        if primary == "groq":
            for fb in GROQ_FALLBACK_MODELS:
                _add("groq", keys["groq"], fb)
        elif primary == "openrouter":
            for fb in OPENROUTER_FALLBACK_MODELS:
                _add("openrouter", keys["openrouter"], fb)
    if keys[secondary]:
        _add(secondary, keys[secondary], PROVIDER_CONFIGS[secondary]["default_model"])
        if secondary == "groq":
            for fb in GROQ_FALLBACK_MODELS:
                _add("groq", keys["groq"], fb)
        elif secondary == "openrouter":
            for fb in OPENROUTER_FALLBACK_MODELS:
                _add("openrouter", keys["openrouter"], fb)

    if not candidates:
        raise LLMNotConfiguredError(
            "No free AI API key is configured yet. Open Teacher Mode → Settings and add a free "
            "Groq (console.groq.com) or OpenRouter (openrouter.ai) API key, or set GROQ_API_KEY / "
            "OPENROUTER_API_KEY on your server."
        )

    deadline = time.monotonic() + total_budget_seconds
    last_error: Exception | None = None
    first_error: Exception | None = None
    openrouter_daily_exhausted = False
    for provider, key, model in candidates:
        if provider == "openrouter" and openrouter_daily_exhausted:
            continue
        if last_error is not None and time.monotonic() >= deadline:
            logger.warning("LLM fallback time budget (%.0fs) exhausted.", total_budget_seconds)
            break
        try:
            text = await _call_provider(
                provider,
                key,
                model,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                reject_truncated=reject_truncated,
            )
            result: dict[str, Any] = {"text": text, "provider": provider, "model": model}
            if validator is not None:
                result["validated"] = validator(text)
            return result
        except Exception as exc:
            logger.warning("LLM provider %s (%s) failed: %s", provider, model, exc)
            err_lower = str(exc).lower()
            if provider == "openrouter" and "free-models-per-day" in err_lower:
                openrouter_daily_exhausted = True
                last_error = RuntimeError(
                    "OpenRouter daily free limit reached (50 requests/day without credits). "
                    "Add a free Groq API key (console.groq.com — no credit card needed, much higher "
                    "daily limits & faster responses) in Settings or GROQ_API_KEY env var."
                )
                if first_error is None:
                    first_error = last_error
                continue
            # If Groq rejected json_mode on a particular model, retry once without it
            if json_mode and provider == "groq":
                try:
                    text = await _call_provider(
                        provider,
                        key,
                        model,
                        messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        json_mode=False,
                    )
                    result = {"text": text, "provider": provider, "model": model}
                    if validator is not None:
                        result["validated"] = validator(text)
                    return result
                except Exception as retry_exc:
                    last_error = retry_exc
                    if first_error is None:
                        first_error = retry_exc
                    continue
            if first_error is None:
                first_error = exc
            last_error = exc

    if first_error and last_error and str(first_error) != str(last_error):
        raise RuntimeError(f"{last_error} | Primary error: {first_error}")
    raise RuntimeError(str(last_error) if last_error else "All AI providers failed.")


async def expand_query_to_english(
    query: str,
    language: str,
    *,
    primary_provider: str,
    primary_model: str | None,
    groq_api_key: str | None,
    openrouter_api_key: str | None,
) -> str:
    """When a user asks in Telugu or Hindi, generate brief English keywords for better Drive search."""
    if language == "en" and not re.search(r"[\u0900-\u097f\u0c00-\u0c7f]", query):
        return ""
    if not ((groq_api_key or "").strip() or (openrouter_api_key or "").strip()):
        return ""
    try:
        res = await generate_text(
            [
                {
                    "role": "system",
                    "content": (
                        "Translate the student's academic question into 5-10 concise English "
                        "search keywords (comma-separated, nothing else) for document retrieval."
                    ),
                },
                {"role": "user", "content": query},
            ],
            primary_provider=primary_provider,
            primary_model=primary_model,
            groq_api_key=groq_api_key,
            openrouter_api_key=openrouter_api_key,
            temperature=0.0,
            max_tokens=300,
            total_budget_seconds=20.0,
        )
        return res["text"].replace(",", " ").strip()[:200]
    except Exception:
        return ""


def build_chat_system_prompt(mode: str, language: str, course_title: str, has_context: bool) -> str:
    lang_rule = LANGUAGE_INSTRUCTIONS.get(language, LANGUAGE_INSTRUCTIONS["en"])
    math_rule = (
        "MATH & SYMBOLS: Write mathematical expressions in clean printable Unicode/plain format "
        "(e.g., (745)₈ = (7 × 8²) + (4 × 8¹) + (5 × 8⁰) = 485₁₀, →, ×, ÷, ≤, ≥, ≠) instead of raw LaTeX ($...$)."
    )
    if mode == "student":
        if has_context:
            return (
                f"You are VidyaAI, a warm, clear, strictly grounded academic tutor for {course_title}.\n"
                "RULES:\n"
                "1. Answer the student's question STRICTLY using the provided Google Drive course excerpts below.\n"
                "2. Cite the exact source file name in brackets like [Unit-1.1.docx] whenever you state a fact.\n"
                "3. If the answer is NOT present in the provided course excerpts, clearly say you could not "
                "find it in the teacher's uploaded course materials and briefly suggest which topic/unit to check — "
                "do NOT invent facts outside the source.\n"
                "4. Format answers clearly with short headings, bullet points, worked examples, or tables when helpful.\n"
                f"5. {math_rule}\n"
                f"6. LANGUAGE: {lang_rule}"
            )
        return (
            f"You are VidyaAI, an academic tutor for {course_title}. Currently no Google Drive source "
            "materials have been synced yet. Politely inform the student to ask their teacher to configure "
            "and sync the Google Drive folder in Teacher Mode → Settings.\n"
            f"LANGUAGE: {lang_rule}"
        )

    # Teacher mode conversational assistant
    return (
        f"You are VidyaAI, an intelligent academic co-pilot for teachers of {course_title}.\n"
        "You help create quizzes, Q&A banks, teaching notes, teaching diaries, curricular plans, "
        "assignments, rubrics, viva questions, and any other academic documents.\n"
        "Ground all course-specific facts in the provided Google Drive excerpts and cite filenames like [Unit-1.1.docx]. "
        "Use clean, print-ready Markdown with tables, headings, and numbered sections where appropriate.\n"
        f"{math_rule}\n"
        f"LANGUAGE: {lang_rule}"
    )


def build_quiz_prompts(
    *,
    topic: str,
    question_types: list[str],
    num_questions: int,
    difficulty: str,
    bloom_level: str,
    marks_per_question: int,
    language: str,
    course_title: str,
    context_block: str,
    custom_instructions: str,
) -> list[dict[str, str]]:
    lang_rule = LANGUAGE_INSTRUCTIONS.get(language, LANGUAGE_INSTRUCTIONS["en"])
    types_str = ", ".join(question_types) if question_types else "mcq"
    system_prompt = (
        f"You are VidyaAI, an expert academic assessment designer for {course_title}.\n"
        "Create a high-quality, factually accurate quiz grounded in the provided course excerpts.\n"
        "OUTPUT FORMAT: Return ONLY a valid JSON object (no markdown fences, no commentary outside JSON) "
        "matching this exact schema:\n"
        "{\n"
        '  "title": "Descriptive quiz title",\n'
        '  "subtitle": "Unit / difficulty / format summary",\n'
        '  "instructions": "Brief student instructions",\n'
        '  "total_marks": 10,\n'
        '  "questions": [\n'
        "    {\n"
        '      "id": 1,\n'
        '      "type": "mcq | true_false | fill_blank | short_answer | long_answer | match",\n'
        '      "marks": 1,\n'
        '      "difficulty": "easy | medium | hard",\n'
        '      "bloom_level": "Remember | Understand | Apply | Analyze | Evaluate | Create",\n'
        '      "question": "Question text",\n'
        '      "options": ["Option A", "Option B", "Option C", "Option D"],\n'
        '      "answer": "Exact correct option text (for mcq/true_false) or concise model answer",\n'
        '      "explanation": "Brief explanation referencing the source material",\n'
        '      "source": "Filename.docx"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Rules:\n"
        "- For `mcq`, always provide exactly 4 distinct options and make `answer` EXACTLY match one of them.\n"
        "- For `true_false`, provide options `[\"True\", \"False\"]` (or localized equivalents) and match `answer` exactly.\n"
        "- For `fill_blank`, include `_____` in the question and put the missing term(s) in `answer`, `options: []`.\n"
        "- For `short_answer` and `long_answer`, put `options: []` and provide a clear model answer in `answer`.\n"
        "- For `match`, ALWAYS set `options: []` and include structured fields:\n"
        '  `"column_a": ["Term 1", "Term 2", "Term 3", "Term 4"]`,\n'
        '  `"column_b": ["Definition for Term 3", "Definition for Term 1", "Definition for Term 4", "Definition for Term 2"]`,\n'
        '  `"matches": {"1": "B", "2": "D", "3": "A", "4": "C"}`,\n'
        '  `"answer": "1-B, 2-D, 3-A, 4-C"`,\n'
        '  and keep `"question"` as a concise instruction like `"Match the following items in Column A with Column B:"`.\n'
        "  IMPORTANT: Provide 4 or 5 distinct pairs, SHUFFLE `column_b` so answers are NOT in sequential 1-A, 2-B, 3-C, 4-D order, "
        "and map each 1-based Column A number to the exact Column B letter (A, B, C, D, E).\n"
        "- Distribute question types across the requested list.\n"
        "- Ensure every JSON string is properly escaped (no raw newlines inside strings).\n"
        "- Do NOT emit raw LaTeX ($...$, \\times, \\rightarrow); use clean Unicode math like (745)₈ = (7 × 8²) = 485₁₀, →, ×.\n"
        f"- LANGUAGE: {lang_rule} (Keep JSON keys strictly in English!)"
    )

    match_note = (
        "\nIMPORTANT FOR MATCH QUESTIONS: Use exact keys `column_a`, `column_b`, `matches`, and `answer` (e.g., \"1-B, 2-D, 3-A, 4-C\"), "
        "with shuffled `column_b` and `options: []`.\n"
        if any("match" in t.lower() for t in (question_types or []))
        else ""
    )

    user_prompt = (
        f"Topic / Scope: {topic or 'Key concepts across the synced course materials'}\n"
        f"Question Formats: {types_str}\n"
        f"Number of Questions: {num_questions}\n"
        f"Difficulty: {difficulty}\n"
        f"Bloom's Taxonomy Focus: {bloom_level or 'Mixed'}\n"
        f"Default Marks per Question: {marks_per_question}\n"
        + match_note
        + (f"Extra Instructions: {custom_instructions}\n" if custom_instructions else "")
        + "\nCOURSE SOURCE EXCERPTS:\n"
        + (context_block or "(No course files synced yet — create general academic questions on the requested topic.)")
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _strip_item_prefix(text: str) -> str:
    """Remove leading list numbering/lettering like '1. ', 'A) ', '(b) ', '- '."""
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"^\s*(?:[-*•]\s*|\(?\d+\)?[.):\-]\s*|\(?[A-Za-z]\)?[.):\-]\s+)", "", cleaned)
    return cleaned.strip()


def _stringify_answer(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict):
        return ", ".join(f"{str(k).strip()}-{str(v).strip()}" for k, v in raw.items() if str(k).strip())
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, dict):
                left = item.get("left") or item.get("a") or item.get("term") or item.get("from") or ""
                right = item.get("right") or item.get("b") or item.get("definition") or item.get("to") or ""
                if left or right:
                    parts.append(f"{left} → {right}".strip())
                else:
                    parts.append(_stringify_answer(item))
            else:
                s = str(item).strip()
                if s:
                    parts.append(s)
        return ", ".join(p for p in parts if p)
    return str(raw).strip()


def _parse_match_answer_map(raw_matches: Any, raw_answer: Any, col_a: list[str], col_b: list[str]) -> dict[str, str]:
    """Build a normalized {'1': 'B', '2': 'A', ...} map from LLM output."""
    mapping: dict[str, str] = {}
    b_index_by_text = {_strip_item_prefix(b).lower(): chr(65 + i) for i, b in enumerate(col_b)}

    def _assign(k_raw: Any, v_raw: Any) -> None:
        ks = str(k_raw or "").strip()
        vs = str(v_raw or "").strip()
        if not ks or not vs:
            return
        # Resolve Column A key to 1-based string index
        m_num = re.match(r"^\(?(\d+)\)?[.)]?$", ks)
        if m_num:
            a_key = m_num.group(1)
        else:
            a_key = ""
            ks_clean = _strip_item_prefix(ks).lower()
            for idx, item in enumerate(col_a, start=1):
                if item.lower() == ks_clean or ks_clean in item.lower():
                    a_key = str(idx)
                    break
        if not a_key or not (1 <= int(a_key) <= len(col_a)):
            return
        # Resolve Column B value to uppercase letter
        m_let = re.match(r"^\(?([A-Za-z])\)?[.)]?$", vs)
        if m_let:
            letter = m_let.group(1).upper()
            if 0 <= ord(letter) - 65 < len(col_b):
                mapping[a_key] = letter
                return
        vs_clean = _strip_item_prefix(vs).lower()
        if vs_clean in b_index_by_text:
            mapping[a_key] = b_index_by_text[vs_clean]

    if isinstance(raw_matches, dict):
        for k, v in raw_matches.items():
            _assign(k, v)
    elif isinstance(raw_matches, list):
        for entry in raw_matches:
            if isinstance(entry, dict):
                _assign(
                    entry.get("a") or entry.get("key") or entry.get("left") or entry.get("index"),
                    entry.get("b") or entry.get("value") or entry.get("right") or entry.get("match"),
                )
            elif isinstance(entry, str):
                m = re.match(r"^\s*([^:=\-→>]+?)\s*(?:[-–—:=→>]+)\s*(.+?)\s*$", entry)
                if m:
                    _assign(m.group(1), m.group(2))

    if len(mapping) < len(col_a) and isinstance(raw_answer, dict):
        for k, v in raw_answer.items():
            _assign(k, v)
    elif len(mapping) < len(col_a):
        ans_text = _stringify_answer(raw_answer)
        for token in re.split(r"[,;\n]+", ans_text):
            m = re.search(r"(?:^|\b)(\d+)\s*[-–—:=→>]+\s*\(?([A-Za-z])\)?(?:\b|$)", token.strip())
            if m:
                _assign(m.group(1), m.group(2))
            else:
                m2 = re.match(r"^\s*([^:=\-→>]+?)\s*(?:[-–—:=→>]+)\s*(.+?)\s*$", token.strip())
                if m2:
                    _assign(m2.group(1), m2.group(2))

    return mapping


def _parse_inline_match_columns(question_text: str) -> tuple[str, list[str], list[str]]:
    """Fallback extractor when an LLM writes Column A / Column B inside the question string."""
    text = str(question_text or "").replace("\r\n", "\n")
    col_a: list[str] = []
    col_b: list[str] = []
    stem = text

    # Pattern 1: Markdown table with Column A | Column B
    table_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("|") and ln.strip().endswith("|")]
    if len(table_lines) >= 3:
        data_rows = []
        for ln in table_lines:
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                continue
            if len(cells) >= 2 and not re.search(r"column\s*a|list\s*a", cells[0], re.IGNORECASE):
                data_rows.append((cells[0], cells[1]))
        if len(data_rows) >= 2:
            col_a = [_strip_item_prefix(r[0]) for r in data_rows if r[0]]
            col_b = [_strip_item_prefix(r[1]) for r in data_rows if r[1]]
            first_pipe = text.find("|")
            stem = text[:first_pipe].strip() or "Match the following items in Column A with Column B:"
            return stem, col_a, col_b

    # Pattern 2: "Column A: ... Column B: ..." section headers (anchored at line start so prose like
    # "Match Column A with Column B:" isn't mistaken for the section header)
    sec_match = re.search(
        r"([\s\S]*?)^\s*(?:[#*_\-\s]*)(?:column|list|group)\s*(?:a|1|i)\s*[:\-–—*#]*\s*\n"
        r"([\s\S]*?)^\s*(?:[#*_\-\s]*)(?:column|list|group)\s*(?:b|2|ii)\s*[:\-–—*#]*\s*\n"
        r"([\s\S]*)",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    if sec_match:
        stem = sec_match.group(1).strip() or "Match the following items in Column A with Column B:"
        raw_a = sec_match.group(2).strip()
        raw_b = sec_match.group(3).strip()
        col_a = [_strip_item_prefix(ln) for ln in raw_a.splitlines() if _strip_item_prefix(ln)]
        col_b = [_strip_item_prefix(ln) for ln in raw_b.splitlines() if _strip_item_prefix(ln)]
        if len(col_a) >= 2 and len(col_b) >= 2:
            return stem, col_a, col_b

    return question_text.strip(), [], []


def _normalize_match_question(q: dict[str, Any], seed_idx: int) -> dict[str, Any]:
    """Normalize any LLM match-pair shape into clean column_a, column_b, matches, and answer."""
    question_text = str(q.get("question") or "").strip()
    raw_a = q.get("column_a") or q.get("columnA") or q.get("col_a") or q.get("list_a") or q.get("left")
    raw_b = q.get("column_b") or q.get("columnB") or q.get("col_b") or q.get("list_b") or q.get("right")
    raw_pairs = q.get("pairs") or q.get("match_pairs")
    raw_matches = q.get("matches") or q.get("answer_map") or q.get("correct_matches")
    raw_answer = q.get("answer")

    col_a: list[str] = []
    col_b: list[str] = []
    came_from_pairs = False

    if isinstance(raw_a, list) and isinstance(raw_b, list) and raw_a and raw_b:
        col_a = [_strip_item_prefix(x) for x in raw_a if _strip_item_prefix(x)]
        col_b = [_strip_item_prefix(x) for x in raw_b if _strip_item_prefix(x)]
    elif isinstance(raw_pairs, list) and raw_pairs:
        for p in raw_pairs:
            if isinstance(p, dict):
                a_val = p.get("left") or p.get("a") or p.get("term") or p.get("item") or p.get("question")
                b_val = p.get("right") or p.get("b") or p.get("definition") or p.get("match") or p.get("answer")
                if a_val and b_val:
                    col_a.append(_strip_item_prefix(a_val))
                    col_b.append(_strip_item_prefix(b_val))
            elif isinstance(p, (list, tuple)) and len(p) >= 2:
                col_a.append(_strip_item_prefix(p[0]))
                col_b.append(_strip_item_prefix(p[1]))
        if col_a and len(col_a) == len(col_b):
            came_from_pairs = True

    if not (col_a and col_b):
        stem, inline_a, inline_b = _parse_inline_match_columns(question_text)
        if inline_a and inline_b:
            question_text = stem
            col_a = inline_a
            col_b = inline_b

    if not (col_a and col_b):
        return {
            "question": question_text or "Match the following pairs:",
            "column_a": [],
            "column_b": [],
            "matches": {},
            "answer": _stringify_answer(raw_answer),
        }

    # Build matches mapping
    if came_from_pairs:
        matches = {str(i + 1): chr(65 + i) for i in range(len(col_b))}
    else:
        matches = _parse_match_answer_map(raw_matches, raw_answer, col_a, col_b)

    # Shuffle Column B if pairs came in order or if the LLM left them trivially 1-A, 2-B, 3-C...
    n = min(len(col_a), len(col_b))
    is_identity = (
        n >= 3
        and len(matches) == n
        and all(matches.get(str(i + 1)) == chr(65 + i) for i in range(n))
    )
    if (came_from_pairs or is_identity) and len(col_b) >= 2:
        orig_order = list(range(len(col_b)))
        rng = random.Random(f"{seed_idx}:{'|'.join(col_a)}")
        shuffled = orig_order[:]
        for _ in range(8):
            rng.shuffle(shuffled)
            if shuffled != orig_order:
                break
        if shuffled == orig_order:
            shuffled = orig_order[1:] + orig_order[:1]
        new_col_b = [col_b[i] for i in shuffled]
        old_to_new_letter = {chr(65 + old_i): chr(65 + new_i) for new_i, old_i in enumerate(shuffled)}
        col_b = new_col_b
        matches = {k: old_to_new_letter[v] for k, v in matches.items() if v in old_to_new_letter}

    ordered_keys = sorted(matches.keys(), key=lambda k: int(k) if k.isdigit() else 999)
    formatted_answer = (
        ", ".join(f"{k}-{matches[k]}" for k in ordered_keys)
        if matches
        else _stringify_answer(raw_answer)
    )
    # Strip any redundant inline "Column A ... Column B ..." tail if question already had clean stem
    if len(question_text) > 120 and re.search(r"column\s*a", question_text, re.IGNORECASE):
        stem, _, _ = _parse_inline_match_columns(question_text)
        question_text = stem

    return {
        "question": question_text or "Match the following items in Column A with Column B:",
        "column_a": col_a,
        "column_b": col_b,
        "matches": matches,
        "answer": formatted_answer,
    }


def parse_quiz_json(raw_text: str, fallback_title: str = "Generated Quiz") -> dict[str, Any]:
    """Robustly extract and normalize quiz JSON even if wrapped in prose or code fences."""
    cleaned = _clean_model_output(raw_text)
    if not cleaned:
        raise ValueError("Model returned an empty response while generating the quiz.")

    # Strip markdown ```json ... ``` fences (pick the fence that contains JSON if multiple exist)
    fence_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    json_fences = [f.strip() for f in fence_matches if "{" in f or "[" in f]
    candidate = json_fences[-1] if json_fences else cleaned

    # Narrow to outermost JSON object or array (pick whichever opener appears first)
    obj_start, obj_end = candidate.find("{"), candidate.rfind("}")
    arr_start, arr_end = candidate.find("["), candidate.rfind("]")
    has_obj = obj_start != -1 and obj_end > obj_start
    has_arr = arr_start != -1 and arr_end > arr_start
    if has_arr and (not has_obj or arr_start < obj_start):
        candidate = candidate[arr_start : arr_end + 1]
    elif has_obj:
        candidate = candidate[obj_start : obj_end + 1]
    else:
        snippet = cleaned[:160].replace("\n", " ")
        raise ValueError(f"Model did not return valid JSON (preview: {snippet!r}).")

    # Repair common LLM trailing commas before } or ]
    repaired = re.sub(r",\s*([}\]])", r"\1", candidate)

    parsed_any: Any
    try:
        parsed_any = json.loads(repaired, strict=False)
    except json.JSONDecodeError:
        sanitized = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", repaired)
        try:
            parsed_any = json.loads(sanitized, strict=False)
        except json.JSONDecodeError as exc:
            snippet = sanitized[:160].replace("\n", " ")
            raise ValueError(f"Malformed quiz JSON ({exc.msg}; preview: {snippet!r}).") from exc

    parsed: dict[str, Any] = {"questions": parsed_any} if isinstance(parsed_any, list) else parsed_any
    if not isinstance(parsed, dict):
        raise ValueError("Quiz JSON root must be an object or array of questions.")

    questions = parsed.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError("Model response did not contain a valid 'questions' list.")

    normalized_qs: list[dict[str, Any]] = []
    total_marks = 0
    for idx, q in enumerate(questions, start=1):
        if not isinstance(q, dict):
            continue
        q_type = str(q.get("type") or "mcq").lower().strip()
        if q_type in ("multiple_choice", "multiple-choice", "mcqs"):
            q_type = "mcq"
        elif q_type in ("true/false", "tf", "boolean"):
            q_type = "true_false"
        elif q_type in ("fill-in-the-blank", "fill_in_the_blank", "blank", "fib"):
            q_type = "fill_blank"
        elif q_type in ("short", "vsa", "sa"):
            q_type = "short_answer"
        elif q_type in ("long", "essay", "la", "descriptive"):
            q_type = "long_answer"
        elif q_type in (
            "match", "matching", "match_pairs", "match-pairs", "match pair", "match pairs",
            "match_the_following", "match-the-following", "match the following",
            "match_following", "match-following",
        ) or q_type.startswith("match"):
            q_type = "match"

        options = q.get("options") if isinstance(q.get("options"), list) else []
        options = [str(o).strip() for o in options if str(o).strip()]
        marks = int(q.get("marks") or 1) if str(q.get("marks") or "1").isdigit() else 1
        total_marks += marks

        base_q: dict[str, Any] = {
            "id": idx,
            "type": q_type,
            "marks": marks,
            "difficulty": str(q.get("difficulty") or "medium").lower(),
            "bloom_level": str(q.get("bloom_level") or ""),
            "question": str(q.get("question") or "").strip(),
            "options": options,
            "answer": _stringify_answer(q.get("answer")),
            "explanation": str(q.get("explanation") or "").strip(),
            "source": str(q.get("source") or "").strip(),
        }

        if q_type == "match":
            norm_match = _normalize_match_question(q, idx)
            base_q["question"] = norm_match["question"]
            base_q["column_a"] = norm_match["column_a"]
            base_q["column_b"] = norm_match["column_b"]
            base_q["matches"] = norm_match["matches"]
            base_q["answer"] = norm_match["answer"]
            base_q["options"] = []

        normalized_qs.append(base_q)

    return {
        "title": str(parsed.get("title") or fallback_title).strip(),
        "subtitle": str(parsed.get("subtitle") or "").strip(),
        "instructions": str(parsed.get("instructions") or "").strip(),
        "total_marks": int(parsed.get("total_marks") or total_marks),
        "questions": normalized_qs,
    }


def quiz_to_markdown(quiz: dict[str, Any]) -> str:
    """Convert structured quiz JSON to clean printable Markdown (with answer key)."""
    lines = [f"# {quiz.get('title', 'Quiz')}"]
    if quiz.get("subtitle"):
        lines.append(f"*{quiz['subtitle']}*")
    if quiz.get("total_marks"):
        lines.append(f"\n**Total Marks:** {quiz['total_marks']}")
    if quiz.get("instructions"):
        lines.append(f"\n**Instructions:** {quiz['instructions']}")
    lines.append("\n---\n")

    for q in quiz.get("questions", []):
        qtype = q.get("type", "mcq").replace("_", " ").title()
        lines.append(f"**Q{q['id']}.** ({qtype} · {q.get('marks', 1)} mark(s)) {q['question']}")
        if q.get("type") == "match" and q.get("column_a") and q.get("column_b"):
            col_a = q["column_a"]
            col_b = q["column_b"]
            lines.append("")
            lines.append("| Column A | Column B |")
            lines.append("| --- | --- |")
            for i in range(max(len(col_a), len(col_b))):
                left = f"{i + 1}. {col_a[i]}" if i < len(col_a) else ""
                right = f"{chr(65 + i)}. {col_b[i]}" if i < len(col_b) else ""
                lines.append(f"| {left} | {right} |")
        elif q.get("options"):
            for i, opt in enumerate(q["options"]):
                lines.append(f"   - {chr(65 + i)}) {opt}")
        lines.append("")

    lines.append("---\n\n## Answer Key & Explanations\n")
    for q in quiz.get("questions", []):
        src = f" *(Source: {q['source']})*" if q.get("source") else ""
        lines.append(f"- **Q{q['id']}:** {q.get('answer', '')}{src}")
        if q.get("explanation"):
            lines.append(f"  - {q['explanation']}")
    return "\n".join(lines)


DOC_TYPE_TEMPLATES: dict[str, str] = {
    "qa_bank": (
        "Create a comprehensive Q&A Bank organized into Part A (Short Answer Questions, 2 marks each) "
        "and Part B (Long/Analytical Questions, 5–10 marks each), each with accurate model answers "
        "grounded in the course sources and cited filenames."
    ),
    "teaching_notes": (
        "Create detailed, classroom-ready Teaching Notes with: Learning Objectives, Introduction, "
        "Core Concepts (with clear explanations, examples, comparisons/tables, or ASCII diagrams), "
        "Common Student Misconceptions, Key Takeaways/Summary, and Quick Board-Check Questions."
    ),
    "teaching_diary": (
        "Create a complete, accurate, Excel-ready Faculty Teaching Diary / Session Log strictly aligned "
        "with the provided Syllabus, Timetable, and Working Calendar.\n"
        "Include these exact clearly titled Markdown table sections:\n"
        "1. `## Teaching Diary` — a single clean pipe-delimited Markdown table with columns:\n"
        "   `| Session # | Date | Day | Period / Time | Unit | Topic (strictly in Unit order) | Teaching Method & Aids | Student Activity / Assignment | Status / Remarks |`\n"
        "2. `## Excluded Holidays & OD Days` — Markdown table listing every skipped non-working / holiday / on-duty day (`| Date | Day | Reason |`).\n"
        "3. `## Unit-wise Summary` — Markdown table summarizing hours/sessions per Unit (`| Unit | Key Topics | Sessions Planned |`).\n"
        "CRITICAL RULES:\n"
        "- STRICT UNIT ORDER: Progress sequentially from Unit 1 (1.1, 1.2, 1.3, 1.4...) through Unit 2, Unit 3, Unit 4, Unit 5 (and Lab/Practical sessions in syllabus order). NEVER jump ahead to later units or reorder topics out of sequence.\n"
        "- ONLY schedule classes on the exact valid working teaching dates listed in the schedule block; NEVER place a class on a listed holiday, non-working day, or on-duty (OD) day.\n"
        "- In `Period / Time`, show ONLY the time slot (e.g., `12:40 to 13:25`, `13:25 to 14:10`).\n"
        "- In `Status / Remarks`, mark `Completed` for all dates on or before today and `Planned` ONLY for future dates.\n"
        "- Keep each cell concise (short phrase, 3–8 words) when there are 30+ sessions so the ENTIRE table finishes cleanly without truncation.\n"
        "- Keep every table row on a single line (no blank lines inside tables) so it exports cleanly to Excel (.xlsx)."
    ),
    "curricular_plan": (
        "Create a complete, Excel-ready week-based **Curricular Plan** spanning **12 to 18 weeks** "
        "matching the exact 11-column college template below.\n"
        "Output this primary table section FIRST with these EXACT 11 column headers:\n"
        "`## Curricular Plan`\n"
        "`| S.No. | Month | Week (Start Date - End Date) | Hours Available | Paper | Topic Name | Additional Inputs / Value Addition | Curricular Activity - Activity | Curricular Activity - Hours Allotted | Co-curricular Activity - Activity | Co-curricular Activity - Hours Allotted |`\n"
        "Followed by a concise summary table `## Unit-wise Summary` (`| Unit | Key Topics | Weeks Covered | Hours |`).\n"
        "CRITICAL RULES:\n"
        "- Generate EXACTLY the number of weekly rows listed in the provided WEEKLY SCHEDULE block (12 to 18 weeks, one row per week, S.No. 1 through N).\n"
        "- Copy `S.No.`, `Month`, `Week (Start Date - End Date)`, and `Hours Available` EXACTLY from the provided schedule block (if a week has holidays/OD days, reflect the reduced hours and mention them briefly if helpful).\n"
        "- Progress `Topic Name` STRICTLY in ascending Unit order (Unit 1 → Unit 2 → Unit 3 → Unit 4 → Unit 5, followed by Revision / Practicals / Internal Assessment).\n"
        "- Use concise numeric values ONLY (e.g., `2`, `3`, `1`, `0`) in `Hours Available` and both `Hours Allotted` columns so Excel `=SUM()` formulas calculate accurately.\n"
        "- Make sure `Curricular Activity - Hours Allotted` + `Co-curricular Activity - Hours Allotted` does NOT exceed `Hours Available` (when a week has 0 hours, write `Holiday / Non-working`).\n"
        "- Fill `Additional Inputs / Value Addition` with meaningful real-world links, videos, case studies, or hands-on tips; fill `Curricular Activity` with classroom methods (lecture, demo, lab, quiz, problem solving) and `Co-curricular Activity` with seminars, group discussions, mini-projects, workshops, or guest lectures.\n"
        "- Keep every table row on a single line so it exports cleanly into the merged-header Excel (.xlsx) template."
    ),
    "assignment": (
        "Create a ready-to-distribute Student Assignment Sheet including: Title, Learning Objectives, "
        "Submission Instructions & Format, Graded Tasks/Problems (easy to challenging, with marks), "
        "Bonus/Challenge Question, and a clear Evaluation Rubric table (plus brief Faculty Answer Hints at the end)."
    ),
    "custom": (
        "Act as a versatile academic document architect and create exactly the document requested by the teacher "
        "in a clean, structured, print-ready Markdown format grounded in the course materials."
    ),
}


def build_document_prompts(
    *,
    doc_type: str,
    title: str,
    topic: str,
    custom_type_label: str,
    extra_instructions: str,
    duration_or_length: str,
    audience_level: str,
    language: str,
    course_title: str,
    context_block: str,
    diary_schedule_block: str = "",
    compact_diary_count: int = 0,
    has_syllabus_text: bool = False,
    max_unit_num: int = 0,
) -> list[dict[str, str]]:
    lang_rule = LANGUAGE_INSTRUCTIONS.get(language, LANGUAGE_INSTRUCTIONS["en"])
    template_guide = DOC_TYPE_TEMPLATES.get(doc_type, DOC_TYPE_TEMPLATES["custom"])
    doc_label = custom_type_label.strip() if doc_type == "custom" and custom_type_label.strip() else doc_type.replace("_", " ").title()
    target_subject = (title or topic or course_title).strip()
    unit_cap_rule = (
        f"- STRICT UNIT CAP: The provided course sources contain ONLY Units 1–{max_unit_num}. "
        f"DO NOT create Unit {max_unit_num + 1}, Unit {max_unit_num + 2}, or any higher unit number!\n"
        if max_unit_num > 0
        else ""
    )

    if doc_type == "teaching_diary" and compact_diary_count > 0:
        system_prompt = (
            f"You are VidyaAI, an expert academic planner for {target_subject}.\n"
            f"Produce EXACTLY {compact_diary_count} concise teaching-diary session plan lines — "
            "ONE single line per session, numbered 1 through "
            f"{compact_diary_count}, STRICTLY in ascending Unit order matching the provided syllabus/sources.\n"
            "EXACT OUTPUT FORMAT (NO headers, NO markdown fences, NO dates, NO commentary — ONLY the pipe-delimited lines):\n"
            "Session# | Unit | Topic (4–8 words) | Teaching Method & Aids (3–6 words) | Student Activity (3–6 words)\n"
            "Format template:\n"
            "1 | Unit 1 | <Exact subtopic 1 from provided source> | Lecture & Slides | Concept check\n"
            "2 | Unit 1 | <Exact subtopic 2 from provided source> | Lecture & Examples | Practice problems\n"
            "CRITICAL GROUNDING RULES (DO NOT VIOLATE):\n"
            + unit_cap_rule
            + "- STRICTLY use ONLY the units, topics, and subtopics explicitly present in the provided SYLLABUS SOURCES "
            "and/or COURSE SOURCE EXCERPTS below.\n"
            "- NEVER invent, assume, or pad with outside textbook topics that are NOT written in the provided documents "
            "(for example, do NOT add Hadoop, MapReduce, Spark, Machine Learning, Regression, Classification, K-Means, "
            "Clustering, scikit-learn, Mini-Project, etc. unless they explicitly appear in the sources).\n"
            f"- If a provided syllabus covers multiple subjects, extract ONLY the units/topics belonging to '{target_subject}'.\n"
            "- Follow the EXACT unit-to-session allocation plan given below! If there are more sessions than bullet subtopics "
            "in a unit, split EXISTING subtopics into Part 1 / Part 2 / Worked Examples / Practice / Lab / Quiz / Revision "
            "inside that SAME unit — NEVER invent new units or unrelated topics.\n"
            "- Output EVERY single session from 1 to "
            f"{compact_diary_count} without skipping, stopping early, or adding prose.\n"
            "- Use plain Unicode math symbols instead of LaTeX ($...$).\n"
            f"- LANGUAGE: {lang_rule}"
        )
    else:
        system_prompt = (
            f"You are VidyaAI, an expert academic document generator for {target_subject}.\n"
            f"Document Type: {doc_label}\n"
            f"Structure Guidance: {template_guide}\n"
            "RULES:\n"
            + unit_cap_rule
            + "- STRICT GROUNDING: Base ALL units, topics, and factual content ONLY on the provided Google Drive "
            "SYLLABUS SOURCES and/or COURSE SOURCE EXCERPTS below. Do NOT invent or add outside syllabus topics "
            "that are not present in the provided documents.\n"
            f"- If the provided sources contain multiple subjects, include ONLY content relevant to '{target_subject}'.\n"
            "- If more sessions/weeks exist than listed subtopics, expand the existing topics (Part 1/2, Examples, "
            "Practice, Lab, Revision) inside those same units rather than introducing unmentioned units/topics.\n"
            "- Cite source filenames like [Unit-1.1.docx] where appropriate.\n"
            "- Output clean, polished, print-ready Markdown with clear headings, tables, and bullet points.\n"
            "- NO RAW HTML: Do NOT emit HTML tags like `<br>`, `<b>`, `<i>`, `<p>`, `<ul>`, or `<li>` inside Markdown tables or prose; use plain Markdown formatting (e.g., `1) ... 2) ...` or bullet points outside tables).\n"
            "- MATH & FORMATTING: Do NOT emit raw LaTeX delimiters like $...$ or commands like \\times, \\rightarrow. "
            "Use clean printable Unicode math (e.g., (745)₈ = (7 × 8²) + (4 × 8¹) + (5 × 8⁰) = 485₁₀, "
            "(110101)₂ → 110 101 → (65)₈) so the document exports directly to Microsoft Word and PDF cleanly.\n"
            f"- LANGUAGE: {lang_rule}"
        )

    schedule_section = (
        f"\n\nTEACHING DIARY SCHEDULE, TIMETABLE & EXCLUDED DAYS:\n{diary_schedule_block}\n"
        if diary_schedule_block
        else ""
    )

    if context_block:
        source_section = f"\nCOURSE SOURCE EXCERPTS:\n{context_block}"
    elif has_syllabus_text:
        # Never tell the model "no course files synced yet" when SYLLABUS SOURCES are already above!
        source_section = "\n(Use STRICTLY the SYLLABUS SOURCES listed above — do NOT add outside topics.)"
    else:
        source_section = "\nCOURSE SOURCE EXCERPTS:\n(No course files selected/synced — clearly note that no source document was provided.)"

    user_prompt = (
        f"Requested Document Title: {title or f'{doc_label} — {topic or course_title}'}\n"
        f"Topic / Unit Scope: {topic or 'All selected course materials'}\n"
        f"Target Audience / Level: {audience_level or 'Undergraduate / Diploma students'}\n"
        f"Length / Duration / Scope: {duration_or_length or 'Standard comprehensive length'}\n"
        + (f"Specific Teacher Instructions: {extra_instructions}\n" if extra_instructions else "")
        + schedule_section
        + source_section
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_offline_grounded_reply(
    query: str,
    chunks: list[dict[str, Any]],
    language: str,
) -> str:
    """Helpful extractive response when no Groq/OpenRouter API key is configured yet."""
    headers = {
        "en": (
            "**Free AI API key not configured yet** — showing direct matching excerpts from your "
            "synced Google Drive course materials.\n\n"
            "*Tip: Open **Teacher Mode → Settings** and paste a free **Groq** or **OpenRouter** API key "
            "(or set `GROQ_API_KEY` / `OPENROUTER_API_KEY` as server environment variables) to unlock full "
            "AI explanations, quizzes, teaching notes, and multilingual answers.*"
        ),
        "te": (
            "**ఉచిత AI API కీ ఇంకా సెట్ చేయబడలేదు** — మీ Google Drive కోర్సు ఫైళ్ల నుండి సరిపోయే భాగాలు కింద చూపబడ్డాయి.\n\n"
            "*సూచన: పూర్తి తెలుగు AI సమాధానాలు, క్విజ్‌లు మరియు నోట్స్ కోసం **Teacher Mode → Settings** లో "
            "ఉచిత **Groq** లేదా **OpenRouter** API కీను నమోదు చేయండి.*"
        ),
        "hi": (
            "**निःशुल्क AI API कुंजी अभी सेट नहीं की गई है** — आपके Google Drive कोर्स फ़ाइलों से मेल खाने वाले अंश नीचे दिखाए गए हैं।\n\n"
            "*सुझाव: पूर्ण हिंदी AI उत्तर, क्विज़ और नोट्स के लिए **Teacher Mode → Settings** में "
            "निःशुल्क **Groq** या **OpenRouter** API कुंजी जोड़ें।*"
        ),
    }
    intro = headers.get(language, headers["en"])
    if not chunks:
        return intro + "\n\n*(No course materials are indexed yet. Sync a Google Drive folder in Teacher Mode → Settings.)*"

    bullets = [intro, "", f"### Top Matching Excerpts for: *{query}*"]
    for ch in chunks[:4]:
        name = ch.get("doc_name") or "Source"
        unit = f" ({ch['unit_label']})" if ch.get("unit_label") else ""
        excerpt = (ch.get("content") or "").strip()[:480]
        bullets.append(f"\n**[{name}]{unit}**\n> {excerpt}")
    return "\n".join(bullets)
