"""Conservative parser for student-provided WhatsApp text exports."""

import re
from datetime import date, datetime, timedelta

HEADER_PATTERNS = [
    re.compile(r"^\[?(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}),?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap][Mm])?)\]?\s+-\s+([^:]+?):\s?(.*)$"),
    re.compile(r"^\[(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}),?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap][Mm])?)\]\s+([^:]+?):\s?(.*)$"),
    re.compile(r"^(\d{4}-\d{2}-\d{2}),?\s+(\d{1,2}:\d{2}(?::\d{2})?)\s+-\s+([^:]+?):\s?(.*)$"),
]
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
MONTH_RE = "|".join(MONTHS)
DATE_PATTERNS = [
    re.compile(r"\b(20\d{2}-\d{1,2}-\d{1,2})\b"),
    re.compile(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b"),
    re.compile(rf"\b(\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTH_RE})(?:\s+20\d{{2}})?)\b", re.I),
    re.compile(rf"\b((?:{MONTH_RE})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+20\d{{2}})?)\b", re.I),
]


def parse_timestamp(date_text: str, time_text: str):
    value = f"{date_text} {time_text}"
    for fmt in ("%d/%m/%y %H:%M", "%d/%m/%Y %H:%M", "%d-%m-%y %H:%M", "%d-%m-%Y %H:%M",
                "%m/%d/%y %H:%M", "%m/%d/%Y %H:%M", "%d/%m/%y %I:%M %p", "%d/%m/%Y %I:%M %p",
                "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%y %H:%M:%S", "%d/%m/%Y %H:%M:%S",
                "%d/%m/%y %I:%M:%S %p", "%d/%m/%Y %I:%M:%S %p"):
        try:
            return datetime.strptime(value, fmt).isoformat(timespec="minutes")
        except ValueError:
            pass
    return None


def extract_candidate_date(text: str, source_at: str | None):
    base_date = datetime.fromisoformat(source_at).date() if source_at else None
    lowered = text.lower()
    if base_date and re.search(r"\btomorrow\b", lowered):
        return (base_date + timedelta(days=1)).isoformat()
    if base_date and re.search(r"\btoday\b", lowered):
        return base_date.isoformat()
    for pattern in DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        raw = match.group(1)
        try:
            if re.fullmatch(r"20\d{2}-\d{1,2}-\d{1,2}", raw):
                return date.fromisoformat(raw).isoformat()
            if re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", raw):
                if len(re.split(r"[/-]", raw)[-1]) <= 2 and not base_date:
                    return None
                left, right = re.split(r"[/-]", raw)[:2]
                dayfirst = int(left) > 12 or int(right) <= 12
                parsed = datetime.strptime(raw, "%d/%m/%Y") if "/" in raw and len(raw.split("/")[-1]) == 4 and dayfirst else None
                if parsed is None:
                    from dateutil.parser import parse
                    parsed = parse(raw, dayfirst=dayfirst, yearfirst=False, default=datetime(2000, 1, 1))
                if len(re.split(r"[/-]", raw)[-1]) <= 2 and base_date:
                    parsed = parsed.replace(year=base_date.year)
                return parsed.date().isoformat()
            from dateutil.parser import parse
            if not re.search(r"20\d{2}", raw) and not base_date:
                return None
            default = datetime(base_date.year, 1, 1) if base_date else datetime(2000, 1, 1)
            parsed = parse(raw, fuzzy=False, default=default, dayfirst=True)
            if base_date and not re.search(r"20\d{2}", raw):
                parsed = parsed.replace(year=base_date.year)
            return parsed.date().isoformat()
        except (ValueError, OverflowError):
            return None
    return None


def categorize(text: str):
    lowered = text.lower()
    if re.search(r"\b(exam|examination|midterm|finals?|test|quiz)\b", lowered):
        return "exam"
    if re.search(r"\b(assignment|homework|submit|submission|due|deadline|project)\b", lowered):
        return "assignment"
    if re.search(r"\b(lecture|class|lab|timetable|cancelled|postponed|rescheduled|bring|instruction|notice)\b", lowered):
        return "announcement"
    return None


def parse_export(text: str):
    messages = []
    for line in text.splitlines():
        line = line.strip("\ufeff\r")
        match = next((pattern.match(line) for pattern in HEADER_PATTERNS if pattern.match(line)), None)
        if match:
            source_at = parse_timestamp(match.group(1), match.group(2))
            messages.append({"source_at": source_at, "sender": match.group(3).strip(), "message": match.group(4).strip()})
        elif line and messages:
            messages[-1]["message"] += "\n" + line
        elif line:
            messages.append({"source_at": None, "sender": "", "message": line})

    candidates = []
    for message in messages:
        category = categorize(message["message"])
        if not category:
            continue
        candidates.append({
            **message,
            "category": category,
            "candidate_date": extract_candidate_date(message["message"], message["source_at"]),
            "status": "pending",
        })
    return candidates
