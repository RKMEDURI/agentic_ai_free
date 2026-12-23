"""Pure-Python BM25 + unit/filename boosting retriever for grounded course Q&A.

Deliberately avoids heavy embedding models so VidyaAI deploys smoothly on
free-tier containers (512 MB RAM) with instant startup and zero GPU needs.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from .storage import get_chunks

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "at", "by",
    "for", "with", "about", "against", "between", "into", "through", "during", "before",
    "after", "above", "below", "to", "from", "up", "down", "in", "out", "on", "off",
    "over", "under", "again", "further", "once", "here", "there", "where", "why", "how",
    "all", "any", "both", "each", "few", "more", "most", "other", "some", "such", "no",
    "nor", "not", "only", "own", "same", "so", "than", "too", "very", "s", "t", "can",
    "will", "just", "don", "should", "now", "is", "am", "are", "was", "were", "be",
    "been", "being", "have", "has", "had", "do", "does", "did", "of", "this", "that",
    "these", "those", "what", "which", "who", "whom", "me", "my", "you", "your", "it",
    "its", "explain", "describe", "define", "tell", "give", "please", "write", "make",
    "create", "generate", "notes", "question", "questions", "answer", "answers",
    "quiz", "mcqs", "mcq", "from", "using", "based",
}


def tokenize(text: str) -> list[str]:
    """Tokenize English, Telugu, Hindi, and numeric identifiers cleanly."""
    lower = (text or "").lower()
    # Keep Unicode word characters (supports Telugu & Devanagari scripts too)
    raw_tokens = re.findall(r"[\w\u0900-\u097f\u0c00-\u0c7f]+", lower)
    return [tok for tok in raw_tokens if len(tok) > 1 and tok not in STOPWORDS]


def _extract_unit_hints(query: str) -> set[str]:
    hints: set[str] = set()
    q = (query or "").lower()
    for m in re.finditer(r"(?:unit|chapter|module)\s*[-._]?\s*(\d+(?:\.\d+)?)", q):
        hints.add(m.group(1))
    if "syllabus" in q:
        hints.add("syllabus")
    if "lab" in q or "experiment" in q:
        hints.add("lab")
    if "important" in q:
        hints.add("important")
    return hints


def retrieve_chunks(
    query: str,
    *,
    doc_ids: list[str] | None = None,
    top_k: int = 7,
    extra_keywords: str = "",
) -> list[dict[str, Any]]:
    """Retrieve the most relevant chunks using BM25 + metadata/unit boosting."""
    chunks = get_chunks(doc_ids=doc_ids if doc_ids else None)
    if not chunks:
        return []

    combined_query = f"{query} {extra_keywords}".strip()
    query_tokens = tokenize(combined_query)
    if not query_tokens:
        # Broad request (e.g. "summarize everything") — sample evenly across documents
        return _sample_diverse_chunks(chunks, top_k)

    unit_hints = _extract_unit_hints(combined_query)

    # Precompute document frequencies
    tokenized_docs: list[list[str]] = []
    doc_freqs: Counter[str] = Counter()
    for ch in chunks:
        meta_prefix = f"{ch.get('doc_name', '')} {ch.get('unit_label', '')}"
        tokens = tokenize(f"{meta_prefix} {ch.get('content', '')}")
        tokenized_docs.append(tokens)
        for tok in set(tokens):
            doc_freqs[tok] += 1

    num_docs = len(chunks)
    avgdl = sum(len(d) for d in tokenized_docs) / max(num_docs, 1)
    k1 = 1.5
    b = 0.75

    q_tf = Counter(query_tokens)
    scored: list[tuple[float, dict[str, Any]]] = []
    for ch, tokens in zip(chunks, tokenized_docs):
        if not tokens:
            continue
        tf = Counter(tokens)
        dl = len(tokens)
        score = 0.0
        for term, q_weight in q_tf.items():
            f = tf.get(term, 0)
            if f == 0:
                continue
            df = doc_freqs.get(term, 0)
            idf = math.log(1 + (num_docs - df + 0.5) / (df + 0.5))
            denom = f + k1 * (1 - b + b * dl / max(avgdl, 1.0))
            score += q_weight * idf * (f * (k1 + 1)) / denom

        # Boost exact phrase matches
        lower_content = (ch.get("content") or "").lower()
        lower_name = (ch.get("doc_name") or "").lower()
        lower_unit = (ch.get("unit_label") or "").lower()
        q_clean = re.sub(r"\s+", " ", (query or "").lower()).strip()
        if len(q_clean) >= 6 and q_clean in lower_content:
            score += 4.0

        # Boost explicit unit / document hints (e.g., "Unit 2.1", "syllabus", "lab")
        for hint in unit_hints:
            if hint in lower_name or hint in lower_unit:
                score += 5.5

        if score > 0:
            scored.append((score, ch))

    if not scored:
        return _sample_diverse_chunks(chunks, top_k)

    scored.sort(key=lambda pair: pair[0], reverse=True)

    # Light diversity cap so a single doc doesn't crowd out other relevant units
    results: list[dict[str, Any]] = []
    per_doc_counts: Counter[str] = Counter()
    max_per_doc = max(2, (top_k + 1) // 2) if not doc_ids else top_k
    for score, ch in scored:
        doc_key = ch["doc_id"]
        if per_doc_counts[doc_key] >= max_per_doc and len(scored) > top_k:
            continue
        item = dict(ch)
        item["score"] = round(score, 3)
        results.append(item)
        per_doc_counts[doc_key] += 1
        if len(results) >= top_k:
            break

    # Fill remainder if diversity cap left room
    if len(results) < top_k:
        seen_ids = {r["id"] for r in results}
        for score, ch in scored:
            if ch["id"] not in seen_ids:
                item = dict(ch)
                item["score"] = round(score, 3)
                results.append(item)
                if len(results) >= top_k:
                    break

    return results


def _sample_diverse_chunks(chunks: list[dict[str, Any]], top_k: int) -> list[dict[str, Any]]:
    """Evenly sample chunks across distinct documents for broad requests."""
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for ch in chunks:
        by_doc.setdefault(ch["doc_id"], []).append(ch)
    picked: list[dict[str, Any]] = []
    round_idx = 0
    while len(picked) < top_k:
        added = False
        for doc_chunks in by_doc.values():
            if round_idx < len(doc_chunks):
                item = dict(doc_chunks[round_idx])
                item["score"] = 0.0
                picked.append(item)
                added = True
                if len(picked) >= top_k:
                    break
        if not added:
            break
        round_idx += 1
    return picked


def format_context_block(chunks: list[dict[str, Any]], max_total_chars: int = 12000) -> str:
    """Format retrieved chunks into a clean, citation-ready context block for the LLM."""
    parts: list[str] = []
    used = 0
    for idx, ch in enumerate(chunks, start=1):
        label = ch.get("unit_label") or ""
        name = ch.get("doc_name") or f"Source {idx}"
        header = f"[Source {idx}: {name}" + (f" | {label}]" if label else "]")
        body = (ch.get("content") or "").strip()
        block = f"{header}\n{body}"
        if used + len(block) > max_total_chars and parts:
            break
        parts.append(block)
        used += len(block)
    return "\n\n---\n\n".join(parts)


def unique_citations(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build compact unique source citation records for the UI."""
    seen: set[str] = set()
    citations: list[dict[str, Any]] = []
    for ch in chunks:
        doc_id = ch["doc_id"]
        if doc_id in seen:
            continue
        seen.add(doc_id)
        snippet = (ch.get("content") or "").strip().replace("\n", " ")
        citations.append(
            {
                "doc_id": doc_id,
                "name": ch.get("doc_name"),
                "unit_label": ch.get("unit_label"),
                "source_url": ch.get("source_url"),
                "excerpt": snippet[:220] + ("…" if len(snippet) > 220 else ""),
            }
        )
    return citations
