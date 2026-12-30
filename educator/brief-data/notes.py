"""Parse the Markdown notes: events calendar, topic ideas and the thumbnail experiment."""
from __future__ import annotations

import datetime as dt
import re

MONTHS = {name: i + 1 for i, name in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}
MONTH_RE = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
            r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")
DATE_RE = re.compile(
    rf"^(?P<by>by\s+)?(?P<d1>\d{{1,2}})(?:\s+(?P<m1>{MONTH_RE}))?(?:\s+(?P<y1>\d{{4}}))?"
    rf"(?:\s*(?:[-–—]|to)\s*(?P<d2>\d{{1,2}})\s+(?P<m2>{MONTH_RE})(?:\s+(?P<y2>\d{{4}}))?)?",
    re.IGNORECASE)
BULLET_RE = re.compile(r"^[-*]\s+(.*\S)")


# --- events -----------------------------------------------------------------

def parse_event_date(text, today):
    """Return (start, end, is_deadline), or None if the date is not understood."""
    m = DATE_RE.match(text.strip())
    if not m or not (m["m1"] or m["m2"]):
        return None
    ranged = m["d2"] is not None
    end_month = MONTHS[(m["m2"] if ranged else m["m1"])[:3].lower()]
    start_month = MONTHS[(m["m1"] or m["m2"])[:3].lower()]
    end_day = int(m["d2"] if ranged else m["d1"])
    end_year = (m["y2"] or (m["y1"] if start_month <= end_month else None)) if ranged else m["y1"]
    try:
        if end_year:
            end = dt.date(int(end_year), end_month, end_day)
        elif m["y1"]:  # "30 Dec 2026 - 2 Jan"
            end = dt.date(int(m["y1"]) + 1, end_month, end_day)
        else:  # no year at all: the next time this date comes round
            end = dt.date(today.year, end_month, end_day)
            if end < today:
                end = dt.date(today.year + 1, end_month, end_day)
        start_year = int(m["y1"]) if m["y1"] else end.year - (start_month > end_month)
        start = dt.date(start_year, start_month, int(m["d1"]))
    except ValueError:
        return None
    return (start, end, bool(m["by"])) if start <= end else None


def parse_events(text, today):
    """Return (events, unparsed bullet lines)."""
    events, unparsed = [], []
    for line in text.splitlines():
        bullet = BULLET_RE.match(line)
        if not bullet:
            continue
        cells = [c.strip() for c in bullet[1].split("|")]
        parsed = parse_event_date(cells[0], today) if len(cells) >= 2 else None
        if not parsed:
            unparsed.append(bullet[1])
            continue
        start, end, deadline = parsed
        cells += [None] * (4 - len(cells))
        events.append({"date": cells[0], "start": start.isoformat(), "end": end.isoformat(),
                       "deadline": deadline, "event": cells[1], "concept": cells[2],
                       "publish_window": cells[3],
                       "days_until": max(0, (start - today).days)})
    return events, unparsed


def events_in_window(events, today, days=21):
    last = (today + dt.timedelta(days=days)).isoformat()
    hits = [e for e in events if e["start"] <= last and e["end"] >= today.isoformat()]
    return sorted(hits, key=lambda e: e["start"])


# --- topics -----------------------------------------------------------------

DATE_PREFIX_RE = re.compile(rf"^\d{{1,2}}\s+{MONTH_RE}(?:\s+\d{{4}})?\s*:\s*", re.IGNORECASE)
QUOTED_RE = re.compile(r'"([^"]+)"|“([^”]+)”')
CLAUSE_END_RE = re.compile(r"[(,;:]|\.\s|\.$")
FILLER_RE = re.compile(r"\b(?:relatable|redo|remake|in the new format)\b", re.IGNORECASE)
# Notes about the video itself rather than its subject.
META_RE = re.compile(rf"\b(?:josef|funny|old version|decision)\b|\d{{1,2}}\s+{MONTH_RE}", re.IGNORECASE)


def parse_topic_bullet(text):
    """Return (label, search query) for one topic-ideas bullet.

    Text before a quoted title names the subject, so it wins. A bullet that starts with
    the title is searched by the first clause after it, which is normally the concept.
    """
    text = DATE_PREFIX_RE.sub("", text.replace("**", "").strip())
    quoted = QUOTED_RE.search(text)
    lead = text[:quoted.start()] if quoted else text
    lead = re.split(r"[(;:]|\.\s|\.$", lead)[0].strip(" ,-–—")
    if lead or not quoted:
        query = " ".join(FILLER_RE.sub(" ", lead).split())
        return lead or text, query or lead or text
    title = (quoted[1] or quoted[2]).strip()
    after = text[quoted.end():].strip().lstrip("(")
    clause = CLAUSE_END_RE.split(after)[0].strip(" )-–—")
    if not clause or META_RE.search(clause):
        clause = title.strip(" ?!.")
    return title, clause


def parse_topic_ideas(text):
    topics, section = [], ""
    for line in text.splitlines():
        if line.startswith("#"):
            section = line.lstrip("# ").strip()
        bullet = BULLET_RE.match(line)
        if bullet:
            label, query = parse_topic_bullet(bullet[1])
            topics.append({"label": label, "query": query, "source": "topic-ideas",
                           "parked": section.lower().startswith("parked")})
    return topics


def topics_from_events(events, today):
    """Events that are not over yet, as topics."""
    return [{"label": e["event"], "query": re.split(r"\s*\(", e["event"])[0],
             "source": "events-calendar", "parked": False}
            for e in events if e["end"] >= today.isoformat()]


def plain_lines(text):
    """Non-empty lines without comments or bullet markers (--topics-file, --wiki-map)."""
    lines = (re.sub(r"^\s*[-*]\s+", "", line).strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


# --- thumbnail experiment ---------------------------------------------------

VIDEO_ID_RE = re.compile(r"[\[`]([A-Za-z0-9_-]{11})[\]`]")


def _id_sections(text):
    """Map each '## ' heading to its [(video id, line)] list and the count in its title."""
    sections, current = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            count = re.search(r"\((\d+)", line)
            current = {"rows": [], "count": int(count[1]) if count else None}
            sections[line[3:].strip().lower()] = current
        elif current is not None and line.startswith(("|", "- ")):
            found = VIDEO_ID_RE.search(line)
            if found:
                current["rows"].append((found[1], line))
    return sections


def parse_experiment(plan_text, log_text):
    """Combine PLAN.md and EXPERIMENT_LOG.md. Either may be None."""
    plan = _id_sections(plan_text or "")
    log = _id_sections(log_text or "")
    warnings = []

    def rows(sections, prefix, where):
        for heading, section in sections.items():
            if heading.startswith(prefix):
                found = section["rows"]
                if section["count"] is not None and section["count"] != len(found):
                    warnings.append(f"{where}: '{heading}' lists {len(found)} ids")
                return found
        return []

    groups = {}
    for group in ("treated", "control"):
        in_plan = [vid for vid, _ in rows(plan, f"{group} videos", "PLAN.md")]
        in_log = [vid for vid, _ in rows(log, f"{group} videos", "EXPERIMENT_LOG.md")]
        if in_plan and in_log and set(in_plan) != set(in_log):
            warnings.append(f"{group} ids differ between PLAN.md and EXPERIMENT_LOG.md; using PLAN.md")
        groups[group] = in_plan or in_log
    if not groups["treated"] and not groups["control"]:
        raise ValueError("no treated or control video ids found")

    result = {"status": "ok",
              "treated": {"count": len(groups["treated"]), "ids": groups["treated"]},
              "control": {"count": len(groups["control"]), "ids": groups["control"]},
              "thumbnails_set": None, "thumbnails_skipped": None, "thumbnails_pending": None,
              "warnings": warnings}
    if log_text is None:
        return result  # Without the log, set/skipped is unknown rather than empty.

    done = []
    for vid, line in rows(log, "thumbnails set", "EXPERIMENT_LOG.md"):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        done.append({"video_id": vid, "set_at": cells[2] if len(cells) > 2 else None})
    skipped = [{"video_id": vid, "reason": line.split("`", 2)[-1].strip()}
               for vid, line in rows(log, "skipped treated", "EXPERIMENT_LOG.md")]
    handled = {r["video_id"] for r in done + skipped}
    stray = sorted(handled - set(groups["treated"]))
    if stray:
        warnings.append("set or skipped but not in the treated group: " + ", ".join(stray))
    result.update(thumbnails_set=done, thumbnails_skipped=skipped,
                  thumbnails_pending=[v for v in groups["treated"] if v not in handled])
    return result
