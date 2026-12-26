"""Teaching Diary calendar helper: expand non-working/on-duty dates and compute timetable-aligned class sessions."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

DAY_NAME_MAP = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _parse_single_date(token: str) -> date | None:
    s = token.strip()
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    return None


def parse_non_working_days(raw_text: str) -> dict[date, str]:
    """Parse single dates and date ranges with optional labels into {date: reason}."""
    excluded: dict[date, str] = {}
    if not raw_text:
        return excluded

    date_pat = r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}"
    for line in re.split(r"[\n;]+", raw_text):
        item = line.strip()
        if not item:
            continue
        # Range: DATE to DATE (reason)  or  DATE - DATE (reason)
        rm = re.search(rf"({date_pat})\s*(?:to|–|—|\s-\s)\s*({date_pat})(.*)", item, re.IGNORECASE)
        if rm:
            d1 = _parse_single_date(rm.group(1))
            d2 = _parse_single_date(rm.group(2))
            reason = rm.group(3).strip(" :-–—(),") or "Non-working / On-Duty"
            if d1 and d2:
                if d2 < d1:
                    d1, d2 = d2, d1
                # Safety cap of 180 days per single range
                cur = d1
                steps = 0
                while cur <= d2 and steps < 180:
                    excluded[cur] = reason
                    cur += timedelta(days=1)
                    steps += 1
                continue

        # Single date(s) on the line
        found = list(re.finditer(date_pat, item))
        if len(found) == 1:
            d_obj = _parse_single_date(found[0].group(0))
            if d_obj:
                reason = (item[: found[0].start()] + " " + item[found[0].end() :]).strip(" :-–—(),")
                excluded[d_obj] = reason or "Non-working / On-Duty"
        else:
            for fm in found:
                d_obj = _parse_single_date(fm.group(0))
                if d_obj:
                    excluded[d_obj] = "Non-working / On-Duty"

    return excluded


def parse_class_days_from_timetable(timetable_text: str, selected_days: list[str] | None = None) -> dict[int, str]:
    """Infer teaching weekdays and optional period details as {weekday_int: note}.

    When ``timetable_text`` contains explicit day rows (such as from an Excel timetable),
    empty day rows (e.g. ``Monday`` or ``Thursday | | -``) are ignored, and the explicit
    timetable days take precedence over default weekday checkboxes.
    """
    tt_days: dict[int, str] = {}
    if timetable_text:
        for line in re.split(r"[\n;]+", timetable_text):
            cleaned = line.strip()
            if not cleaned:
                continue
            # Split tabular rows like "Friday | CFOA - Practical | CFOA - Practical"
            parts = [p.strip() for p in cleaned.split("|")]
            head = parts[0]
            m = re.match(
                r"^(mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b[:\s-]*(.*)$",
                head,
                re.IGNORECASE,
            )
            if not m:
                continue
            wd = DAY_NAME_MAP[m.group(1).lower()]
            cell_values = []
            if m.group(2).strip():
                cell_values.append(m.group(2).strip())
            cell_values.extend(p for p in parts[1:] if p and p.lower() not in ("-", "—", "none", "free", "nil", "n/a", "blank"))
            if not cell_values:
                # Bare weekday with no scheduled class — skip!
                continue
            note = " | ".join(cell_values)
            tt_days[wd] = f"{tt_days[wd]}; {note}" if wd in tt_days else note

    if tt_days:
        return tt_days

    day_notes: dict[int, str] = {}
    for d in selected_days or []:
        key = d.strip().lower()
        if key in DAY_NAME_MAP:
            day_notes[DAY_NAME_MAP[key]] = "Scheduled class"
    return day_notes


def build_teaching_calendar_summary(
    *,
    start_date_str: str = "",
    end_date_str: str = "",
    timetable_text: str = "",
    class_days: list[str] | None = None,
    non_working_text: str = "",
    max_sessions: int = 80,
) -> dict[str, Any]:
    """Compute exact working teaching sessions skipping Sundays and non-working/on-duty days."""
    start = _parse_single_date(start_date_str) if start_date_str else None
    end = _parse_single_date(end_date_str) if end_date_str else None
    excluded = parse_non_working_days(non_working_text)
    day_notes = parse_class_days_from_timetable(timetable_text, class_days)

    summary_lines: list[str] = []
    sessions: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []

    if start and end and end >= start:
        active_weekdays = set(day_notes.keys()) if day_notes else {0, 1, 2, 3, 4, 5}
        cur = start
        days_checked = 0
        while cur <= end and days_checked < 240:
            if cur in excluded:
                skipped.append({"date": cur.isoformat(), "day": WEEKDAY_LABELS[cur.weekday()], "reason": excluded[cur]})
            elif cur.weekday() in active_weekdays:
                sessions.append({
                    "session": str(len(sessions) + 1),
                    "date": cur.isoformat(),
                    "day": WEEKDAY_LABELS[cur.weekday()],
                    "slot": day_notes.get(cur.weekday(), "Scheduled class"),
                })
            cur += timedelta(days=1)
            days_checked += 1

        summary_lines.append(
            f"Date Range: {start.isoformat()} to {end.isoformat()} | "
            f"Total Valid Teaching Sessions: {len(sessions)} | Excluded Holidays/OD Days: {len(skipped)}"
        )
        if sessions:
            summary_lines.append("EXACT WORKING TEACHING DATES (ONLY schedule classes on these dates):")
            for s in sessions[:max_sessions]:
                summary_lines.append(
                    f"  - Session {s['session']}: {s['date']} ({s['day']}) — {s['slot']}"
                )
            if len(sessions) > max_sessions:
                summary_lines.append(f"  ... ({len(sessions) - max_sessions} additional sessions omitted)")
        if skipped:
            summary_lines.append("EXCLUDED NON-WORKING / HOLIDAY / ON-DUTY DAYS (DO NOT schedule classes on these dates):")
            for sk in skipped[:40]:
                summary_lines.append(f"  - {sk['date']} ({sk['day']}): {sk['reason']}")
    elif excluded:
        summary_lines.append("EXCLUDED NON-WORKING / HOLIDAY / ON-DUTY DAYS (DO NOT schedule classes on these dates):")
        for dt, reason in sorted(excluded.items()):
            summary_lines.append(f"  - {dt.isoformat()} ({WEEKDAY_LABELS[dt.weekday()]}): {reason}")

    if day_notes:
        days_fmt = ", ".join(f"{WEEKDAY_LABELS[wd]} ({note})" for wd, note in sorted(day_notes.items()))
        summary_lines.insert(0, f"Class Days / Timetable Pattern: {days_fmt}")

    return {
        "session_count": len(sessions),
        "skipped_count": len(skipped),
        "sessions": sessions[:max_sessions],
        "skipped": skipped,
        "prompt_block": "\n".join(summary_lines),
    }


_TIME_TOKEN = r"\d{1,2}[:.]\d{2}(?:\s*[AaPp][Mm])?"
_TIME_RANGE_RE = re.compile(
    rf"({_TIME_TOKEN})\s*(?:to|–|—|-)\s*({_TIME_TOKEN})",
    re.IGNORECASE,
)


def get_today_local() -> date:
    """Return today's date in Asia/Kolkata (IST) with graceful fallback to system date."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Kolkata")).date()
    except Exception:
        return date.today()


def format_time_slot(note: str) -> str:
    """Extract clean time slot range(s) like '12:40 to 13:25' from a timetable slot description."""
    raw = (note or "").strip()
    if not raw:
        return "Scheduled class"
    matches = _TIME_RANGE_RE.findall(raw)
    if matches:
        seen: list[str] = []
        for start_t, end_t in matches:
            s_clean = re.sub(r"\s+", " ", start_t.strip()).replace(".", ":")
            e_clean = re.sub(r"\s+", " ", end_t.strip()).replace(".", ":")
            slot = f"{s_clean} to {e_clean}"
            if slot not in seen:
                seen.append(slot)
        return ", ".join(seen)
    return raw


def _count_slots_in_note(note: str) -> int:
    """Count scheduled periods on a weekday from a timetable slot string."""
    matches = _TIME_RANGE_RE.findall(note or "")
    if matches:
        return max(1, len(matches))
    parts = [p.strip() for p in (note or "").split("|") if p.strip()]
    return max(1, len(parts))


def build_weekly_plan_schedule(
    *,
    start_date_str: str = "",
    end_date_str: str = "",
    num_weeks: int = 16,
    hours_per_week: int = 4,
    timetable_text: str = "",
    class_days: list[str] | None = None,
    non_working_text: str = "",
) -> dict[str, Any]:
    """Build a 12-18 week schedule matching the college Curricular Plan template."""
    clamped_weeks = max(12, min(18, int(num_weeks or 16)))
    start = _parse_single_date(start_date_str) if start_date_str else None
    end = _parse_single_date(end_date_str) if end_date_str else None
    excluded = parse_non_working_days(non_working_text)
    day_notes = parse_class_days_from_timetable(timetable_text, class_days)

    # Calculate default weekly hours from timetable if present
    active_weekdays = set(day_notes.keys()) if day_notes else {0, 1, 2, 3, 4}
    timetable_weekly_hours = sum(_count_slots_in_note(day_notes.get(wd, "")) for wd in active_weekdays) if day_notes else 0
    default_week_hours = timetable_weekly_hours if (timetable_text.strip() and timetable_weekly_hours > 0) else max(1, int(hours_per_week or 4))

    # If both start and end date are given, respect their exact span within 12-18 weeks
    # (and never emit a week whose start date is after end_date).
    if start and end and end >= start:
        span_weeks = ((end - start).days // 7) + 1
        if 12 <= span_weeks <= 18:
            clamped_weeks = span_weeks

    weeks: list[dict[str, Any]] = []
    total_hours = 0
    total_skipped = 0

    if start:
        for w_idx in range(clamped_weeks):
            wk_start = start + timedelta(days=w_idx * 7)
            if end and wk_start > end:
                break
            wk_end = wk_start + timedelta(days=5 if 6 not in active_weekdays else 6)
            if end and wk_end > end:
                wk_end = end

            # Count valid teaching hours in this week skipping non-working / OD days
            wk_hours = 0
            wk_holidays: list[str] = []
            cur = wk_start
            while cur <= wk_end:
                if cur in excluded:
                    wk_holidays.append(f"{cur.strftime('%d-%b')} ({excluded[cur]})")
                    if cur.weekday() in active_weekdays:
                        total_skipped += 1
                elif cur.weekday() in active_weekdays:
                    wk_hours += _count_slots_in_note(day_notes.get(cur.weekday(), "")) if day_notes else 1
                cur += timedelta(days=1)

            if not day_notes and not wk_holidays:
                wk_hours = default_week_hours

            m1 = wk_start.strftime("%B")
            m2 = wk_end.strftime("%B")
            month_lbl = m1 if m1 == m2 else f"{wk_start.strftime('%b')} - {wk_end.strftime('%b')}"
            date_range_lbl = f"{wk_start.strftime('%d-%b-%Y')} - {wk_end.strftime('%d-%b-%Y')}"
            weeks.append({
                "s_no": w_idx + 1,
                "month": month_lbl,
                "week_range": date_range_lbl,
                "hours_available": wk_hours,
                "holidays": ", ".join(wk_holidays),
            })
            total_hours += wk_hours
    else:
        for w_idx in range(clamped_weeks):
            month_num = (w_idx // 4) + 1
            weeks.append({
                "s_no": w_idx + 1,
                "month": f"Month {month_num}",
                "week_range": f"Week {w_idx + 1} (Start - End)",
                "hours_available": default_week_hours,
                "holidays": "",
            })
            total_hours += default_week_hours

    actual_weeks = len(weeks)
    lines = [
        f"CURRICULAR PLAN WEEKLY SCHEDULE: EXACTLY {actual_weeks} WEEKS | Total Hours Available: {total_hours} | Skipped Class Days (Holidays/OD): {total_skipped}"
    ]
    if day_notes:
        lines.append(
            "Timetable Pattern: " + ", ".join(
                f"{WEEKDAY_LABELS[wd]} ({day_notes[wd]})" for wd in sorted(day_notes.keys())
            )
        )
    lines.append("EXACT WEEKLY ROWS (generate one table row for EACH S.No. from 1 to " + str(actual_weeks) + "):")
    for w in weeks:
        hol_note = f" | Holidays/OD: {w['holidays']}" if w["holidays"] else ""
        lines.append(
            f"  - S.No. {w['s_no']} | Month: {w['month']} | Week: {w['week_range']} | Hours Available: {w['hours_available']}{hol_note}"
        )

    return {
        "week_count": actual_weeks,
        "total_hours": total_hours,
        "skipped_count": total_skipped,
        "weeks": weeks,
        "prompt_block": "\n".join(lines),
    }


def _clean_cell(val: str) -> str:
    return re.sub(r"\s+", " ", (val or "").replace("|", "/")).strip()


def parse_compact_diary_rows(raw_text: str, expected_count: int = 0) -> dict[int, dict[str, str]]:
    """Parse compact LLM diary lines into {session_num: {unit, topic, method, activity, status}}.

    Supports both:
    - 5/6-column compact format: ``1 | Unit 1 | Topic | Method & Aids | Activity [| Status]``
    - Full 9-column Markdown table: ``| 1 | 2026-07-13 | Mon | Time | Unit | Topic | Method | Activity | Status |``
    """
    rows: dict[int, dict[str, str]] = {}
    if not raw_text:
        return rows

    date_re = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$|^\d{1,2}[-/]\d{1,2}[-/]\d{4}$")
    for raw_line in raw_text.replace("\r\n", "\n").splitlines():
        line = raw_line.strip()
        if not line or "|" not in line:
            continue
        # Strip optional outer pipes and split
        cells = [_clean_cell(c) for c in line.strip("|").split("|")]
        if len(cells) < 3:
            continue
        # Skip markdown divider rows or header rows
        if all(re.match(r"^:?-{2,}:?$", c) or not c for c in cells):
            continue
        first_num_m = re.match(r"^(?:session\s*)?#?(\d+)$", cells[0], re.IGNORECASE)
        if not first_num_m:
            continue
        s_num = int(first_num_m.group(1))
        if s_num <= 0 or (expected_count and s_num > expected_count + 5):
            continue

        # Detect full 9-column table (col 1 looks like a date) vs compact 5/6-column row
        if date_re.match(cells[1]):
            if len(cells) < 6:
                continue
            unit = cells[4] if len(cells) > 4 else ""
            topic = cells[5] if len(cells) > 5 else ""
            method = cells[6] if len(cells) > 6 else ""
            activity = cells[7] if len(cells) > 7 else ""
            status = cells[8] if len(cells) > 8 else "Planned"
        else:
            unit = cells[1] if len(cells) > 1 else ""
            topic = cells[2] if len(cells) > 2 else ""
            method = cells[3] if len(cells) > 3 else ""
            activity = cells[4] if len(cells) > 4 else ""
            status = cells[5] if len(cells) > 5 else "Planned"

        if not topic:
            continue
        rows[s_num] = {
            "unit": unit or "General",
            "topic": topic,
            "method": method or "Lecture & Discussion",
            "activity": activity or "Q&A / Practice",
            "status": status or "Planned",
        }
    return rows


def assemble_teaching_diary_markdown(
    *,
    title: str,
    sessions: list[dict[str, str]],
    skipped: list[dict[str, str]],
    llm_text: str,
    course_title: str = "",
    today_date: date | None = None,
) -> str:
    """Deterministically build a complete 9-column Excel-ready Teaching Diary Markdown document."""
    parsed = parse_compact_diary_rows(llm_text, expected_count=len(sessions))
    ref_today = today_date if today_date is not None else get_today_local()
    date_span = ""
    if sessions:
        date_span = f"*{sessions[0]['date']} to {sessions[-1]['date']} · {len(sessions)} sessions · {len(skipped)} holiday/OD day(s) skipped*"

    lines: list[str] = [f"# {title}"]
    if course_title and course_title.lower() not in title.lower():
        lines.append(f"**Course / Subject:** {course_title}")
    if date_span:
        lines.append(date_span)

    lines.append("")
    lines.append("## Teaching Diary")
    lines.append(
        "| Session # | Date | Day | Period / Time | Unit | Topic (strictly in Unit order) | Teaching Method & Aids | Student Activity / Assignment | Status / Remarks |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")

    unit_order: list[str] = []
    unit_counts: dict[str, int] = {}
    unit_topics: dict[str, list[str]] = {}
    last_unit = "Unit 1"

    for idx, s in enumerate(sessions, start=1):
        s_num = int(s.get("session") or idx)
        row = parsed.get(s_num) or parsed.get(idx)
        if row:
            unit = row["unit"] or last_unit
            topic = row["topic"]
            method = row["method"]
            activity = row["activity"]
            last_unit = unit
        else:
            unit = last_unit
            topic = "Revision / Guided Practice & Doubt Clearing"
            method = "Interactive Review"
            activity = "Short practice problems"

        s_date = _parse_single_date(s.get("date", ""))
        if s_date is not None:
            status = "Completed" if s_date <= ref_today else "Planned"
        else:
            status = row["status"] if row else "Planned"

        um = re.match(
            r"^\s*(?:unit|module|chapter)[\s._:\-]*((?:xii|xi|ix|x|viii|vii|vi|iv|v|iii|ii|i)|\d{1,2})\b\s*$",
            unit,
            re.IGNORECASE,
        )
        if um:
            parsed_u = _parse_unit_token(um.group(1))
            if parsed_u is not None:
                unit = f"Unit {parsed_u}"
                last_unit = unit

        if unit not in unit_counts:
            unit_order.append(unit)
            unit_counts[unit] = 0
            unit_topics[unit] = []
        unit_counts[unit] += 1
        if len(unit_topics[unit]) < 4 and topic not in unit_topics[unit]:
            unit_topics[unit].append(topic)

        time_slot_cell = format_time_slot(s.get("slot", "Scheduled class"))
        lines.append(
            f"| {s_num} | {s['date']} | {s['day']} | {_clean_cell(time_slot_cell)} | "
            f"{_clean_cell(unit)} | {_clean_cell(topic)} | {_clean_cell(method)} | "
            f"{_clean_cell(activity)} | {_clean_cell(status)} |"
        )

    lines.append("")
    lines.append("## Excluded Holidays & OD Days")
    if skipped:
        lines.append("| Date | Day | Reason |")
        lines.append("| --- | --- | --- |")
        for sk in skipped:
            lines.append(f"| {sk['date']} | {sk['day']} | {_clean_cell(sk.get('reason', 'Non-working'))} |")
    else:
        lines.append("| Date | Day | Reason |")
        lines.append("| --- | --- | --- |")
        lines.append("| — | — | None specified |")

    lines.append("")
    lines.append("## Unit-wise Summary")
    lines.append("| Unit | Key Topics | Sessions Planned |")
    lines.append("| --- | --- | --- |")
    for u in unit_order:
        topics_preview = ", ".join(unit_topics[u][:4])
        lines.append(f"| {_clean_cell(u)} | {_clean_cell(topics_preview)} | {unit_counts[u]} |")

    return "\n".join(lines)


_ROMAN_MAP = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5,
    "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
    "xi": 11, "xii": 12,
}


def _parse_unit_token(token: str) -> int | None:
    t = (token or "").strip().lower()
    if t.isdigit():
        num = int(t)
        return num if 1 <= num <= 12 else None
    return _ROMAN_MAP.get(t)


def extract_unit_numbers(text: str) -> list[int]:
    """Extract sorted distinct unit numbers (Arabic & Roman) referenced in syllabus/source text."""
    if not text:
        return []
    found: set[int] = set()
    # Match Unit/Module/Chapter followed by 1..12 or Roman numeral I..XII
    # Word boundary \b prevents "Unit I" from matching "Unit Introduction" while allowing "Unit I Intro"
    pattern = re.compile(
        r"\b(?:unit|module|chapter)[\s._:\-]*((?:xii|xi|ix|x|viii|vii|vi|iv|v|iii|ii|i)|\d{1,2})\b",
        re.IGNORECASE,
    )
    for m in pattern.finditer(text):
        num = _parse_unit_token(m.group(1))
        if num is not None:
            found.add(num)
    if not found:
        return []
    # Keep only plausible contiguous course unit numbering starting near 1
    # (avoids stray references like "Chapter 12" in a textbook citation inflating a 5-unit syllabus)
    ordered = sorted(found)
    if 1 in found:
        clean: list[int] = []
        last = 0
        for n in ordered:
            if n <= last + 1 or (last >= 2 and n <= last + 2 and n <= 8):
                clean.append(n)
                last = n
            else:
                break
        return clean
    return [n for n in ordered if n <= 8]


def find_extraneous_units(raw_text: str, max_unit: int) -> list[int]:
    """Return sorted unit numbers present in LLM output that exceed max_unit."""
    if max_unit <= 0 or not raw_text:
        return []
    extras: set[int] = set()
    pattern = re.compile(
        r"\b(?:unit|module|chapter)[\s._:\-]*((?:xii|xi|ix|x|viii|vii|vi|iv|v|iii|ii|i)|\d{1,2})\b",
        re.IGNORECASE,
    )
    for m in pattern.finditer(raw_text):
        num = _parse_unit_token(m.group(1))
        if num is not None and num > max_unit:
            extras.add(num)
    return sorted(extras)


def build_unit_allocation_plan(unit_numbers: list[int], total_sessions: int, item_label: str = "session") -> str:
    """Build an explicit per-unit session/week allocation block so the LLM never invents extra units."""
    if not unit_numbers or total_sessions <= 0:
        return ""
    # Reserve final 1-2 sessions for Revision only when there are plenty of sessions (>3 per unit)
    n_units = len(unit_numbers)
    max_u = max(unit_numbers)
    if item_label == "session" and total_sessions >= n_units * 4:
        revision_slots = 2 if total_sessions >= 25 else 1
    else:
        revision_slots = 0
    teaching_slots = max(n_units, total_sessions - revision_slots)
    base, rem = divmod(teaching_slots, n_units)

    lines = [
        f"### EXACT ALLOWED UNITS ({n_units} UNITS ONLY — MAX UNIT IS Unit {max_u})",
        f"ONLY the following {n_units} units exist in the provided course sources. "
        f"DO NOT create Unit {max_u + 1}, Unit {max_u + 2}, or any unit beyond Unit {max_u}!",
    ]
    cur = 1
    for i, u in enumerate(unit_numbers):
        count = base + (1 if i < rem else 0)
        end = min(total_sessions, cur + count - 1)
        if cur <= end:
            plural = f"{item_label}s" if count != 1 else item_label
            lines.append(f"- Unit {u}: {item_label.title()}s {cur}–{end} ({count} {plural}) — expand ONLY topics from Unit {u} in the sources")
            cur = end + 1
    if revision_slots and cur <= total_sessions:
        lines.append(f"- Revision / Assessment: {item_label.title()}s {cur}–{total_sessions} (Unit 1–{max_u} review & practice only)")
    return "\n".join(lines)



