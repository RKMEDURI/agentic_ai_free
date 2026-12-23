"""Convert LaTeX math expressions into clean Unicode / printable Word-ready text."""

from __future__ import annotations

import re

SUBSCRIPT_MAP = str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")
SUPERSCRIPT_MAP = str.maketrans("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ")

LATEX_COMMANDS: dict[str, str] = {
    "times": "×",
    "div": "÷",
    "cdot": "·",
    "pm": "±",
    "mp": "∓",
    "rightarrow": "→",
    "to": "→",
    "longrightarrow": "⟶",
    "leftarrow": "←",
    "longleftarrow": "⟵",
    "leftrightarrow": "↔",
    "Rightarrow": "⇒",
    "Leftarrow": "⇐",
    "Leftrightarrow": "⇔",
    "implies": "⇒",
    "iff": "⇔",
    "leq": "≤",
    "le": "≤",
    "geq": "≥",
    "ge": "≥",
    "neq": "≠",
    "ne": "≠",
    "approx": "≈",
    "equiv": "≡",
    "sim": "∼",
    "propto": "∝",
    "infty": "∞",
    "degree": "°",
    "circ": "°",
    "sum": "∑",
    "prod": "∏",
    "int": "∫",
    "partial": "∂",
    "nabla": "∇",
    "forall": "∀",
    "exists": "∃",
    "in": "∈",
    "notin": "∉",
    "subset": "⊂",
    "subseteq": "⊆",
    "supset": "⊃",
    "supseteq": "⊇",
    "cup": "∪",
    "cap": "∩",
    "emptyset": "∅",
    "land": "∧",
    "wedge": "∧",
    "lor": "∨",
    "vee": "∨",
    "neg": "¬",
    "lnot": "¬",
    "oplus": "⊕",
    "otimes": "⊗",
    "therefore": "∴",
    "because": "∵",
    "ldots": "…",
    "cdots": "⋯",
    "dots": "…",
    "angle": "∠",
    "perp": "⊥",
    "parallel": "∥",
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "theta": "θ",
    "lambda": "λ",
    "mu": "μ",
    "pi": "π",
    "rho": "ρ",
    "sigma": "σ",
    "tau": "τ",
    "phi": "φ",
    "omega": "ω",
    "Gamma": "Γ",
    "Delta": "Δ",
    "Theta": "Θ",
    "Lambda": "Λ",
    "Sigma": "Σ",
    "Phi": "Φ",
    "Omega": "Ω",
    "quad": "  ",
    "qquad": "    ",
}

# Match display $$...$$, \[...\], inline \(...\), and carefully scoped $...$ (avoiding "$5 and $10")
_MATH_BLOCK_RE = re.compile(
    r"\$\$([\s\S]+?)\$\$"
    r"|\\\[([\s\S]+?)\\\]"
    r"|\\\(([\s\S]+?)\\\)"
    r"|(?<!\\)(?<!\$)\$(?!\s)((?:[^$\n\\]|\\.)+?)(?<!\s)\$(?!\d)",
)

_SUB_CHARS = set("0123456789+-=()aehijklmnoprstuvx")
_SUP_CHARS = set("0123456789+-=()ni")


def _extract_braced(s: str, pos: int) -> tuple[str, int]:
    """Read a balanced {...} group starting at pos (must be '{')."""
    if pos >= len(s) or s[pos] != "{":
        return "", pos
    depth = 0
    start = pos + 1
    i = pos
    while i < len(s):
        ch = s[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    return s[start:], len(s)


def _strip_latex_wrappers(expr: str) -> str:
    """Convert common LaTeX macros/commands inside a math expression to clean Unicode text."""
    out: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "\\":
            if i + 1 < n and expr[i + 1] in (" ", ",", ";", ":", "!"):
                out.append(" " if expr[i + 1] in (" ", ";", ":") else "")
                i += 2
                continue
            if i + 1 < n and expr[i + 1] in ("{", "}", "%", "$", "_", "#", "&"):
                out.append(expr[i + 1])
                i += 2
                continue
            m = re.match(r"\\([a-zA-Z]+)", expr[i:])
            if m:
                cmd = m.group(1)
                j = i + len(m.group(0))
                if cmd in ("text", "mathrm", "mathbf", "mathit", "textbf", "textit", "operatorname"):
                    if j < n and expr[j] == "{":
                        inner, j = _extract_braced(expr, j)
                        out.append(_strip_latex_wrappers(inner))
                        i = j
                        continue
                if cmd == "frac":
                    if j < n and expr[j] == "{":
                        num, j = _extract_braced(expr, j)
                        while j < n and expr[j] == " ":
                            j += 1
                        den, j = _extract_braced(expr, j) if j < n and expr[j] == "{" else ("", j)
                        out.append(f"({_strip_latex_wrappers(num)} / {_strip_latex_wrappers(den)})")
                        i = j
                        continue
                if cmd == "sqrt":
                    if j < n and expr[j] == "{":
                        inner, j = _extract_braced(expr, j)
                        out.append(f"√({_strip_latex_wrappers(inner)})")
                        i = j
                        continue
                if cmd == "overline" or cmd == "bar":
                    if j < n and expr[j] == "{":
                        inner, j = _extract_braced(expr, j)
                        out.append("".join(c + "\u0304" for c in _strip_latex_wrappers(inner)))
                        i = j
                        continue
                if cmd in ("left", "right"):
                    i = j
                    continue
                if cmd in LATEX_COMMANDS:
                    out.append(LATEX_COMMANDS[cmd])
                    i = j
                    continue
                # Unknown command: drop backslash
                out.append(cmd)
                i = j
                continue
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _to_unicode_script(text: str, kind: str) -> str:
    if kind == "sub" and all(c in _SUB_CHARS for c in text):
        return text.translate(SUBSCRIPT_MAP)
    if kind == "sup" and all(c in _SUP_CHARS for c in text):
        return text.translate(SUPERSCRIPT_MAP)
    return f"_{text}" if kind == "sub" else f"^{text}"


def latex_expr_to_segments(expr: str) -> list[tuple[str, str]]:
    """Convert a LaTeX math expression into rich text segments: list of (text, style).

    ``style`` is one of: ``'normal'``, ``'sub'``, ``'sup'``.
    Useful for generating native Microsoft Word subscript/superscript runs.
    """
    preprocessed = _strip_latex_wrappers(expr)
    segments: list[tuple[str, str]] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            segments.append(("".join(buf), "normal"))
            buf.clear()

    i = 0
    n = len(preprocessed)
    while i < n:
        ch = preprocessed[i]
        if ch in ("_", "^") and i + 1 < n:
            kind = "sub" if ch == "_" else "sup"
            j = i + 1
            if preprocessed[j] == "{":
                inner, j = _extract_braced(preprocessed, j)
            else:
                inner = preprocessed[j]
                j += 1
            flush()
            segments.append((inner.strip(), kind))
            i = j
            continue
        if ch in ("{", "}"):
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return segments


def latex_expr_to_unicode(expr: str) -> str:
    """Convert a single LaTeX math expression to clean printable Unicode text."""
    parts = []
    for text, style in latex_expr_to_segments(expr):
        if style == "normal":
            parts.append(text)
        else:
            parts.append(_to_unicode_script(text, style))
    result = "".join(parts)
    result = re.sub(r"[ \t]{2,}", " ", result).strip()
    return result


def convert_latex_in_text(text: str) -> str:
    """Replace inline/display LaTeX math delimiters in a document with readable Unicode math."""
    if not text or ("$" not in text and "\\" not in text):
        return text

    def _repl(match: re.Match[str]) -> str:
        expr = next((g for g in match.groups() if g is not None), "")
        return latex_expr_to_unicode(expr)

    return _MATH_BLOCK_RE.sub(_repl, text)


def split_text_with_latex_segments(text: str) -> list[tuple[str, str]]:
    """Split prose containing optional LaTeX math into (text, style) segments for Word export."""
    if not text or ("$" not in text and "\\" not in text):
        return [(text, "normal")] if text else []

    out: list[tuple[str, str]] = []
    last = 0
    for match in _MATH_BLOCK_RE.finditer(text):
        if match.start() > last:
            out.append((text[last : match.start()], "normal"))
        expr = next((g for g in match.groups() if g is not None), "")
        out.extend(latex_expr_to_segments(expr))
        last = match.end()
    if last < len(text):
        out.append((text[last:], "normal"))
    return out
