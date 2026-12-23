"""Teaching Diary calendar helper: expand non-working/on-duty dates and compute timetable-aligned class sessions."""

from __future__ import annotations

import re
from datetime import date, timedelta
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
