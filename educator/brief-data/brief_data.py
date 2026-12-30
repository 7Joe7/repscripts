#!/usr/bin/env python3
"""Gather the morning brief's data into <out-dir>/<YYYY-MM-DD>.json and .md. See README.md."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import hype
import notes
import youtube
from youtube import Quota, describe

PRAGUE = ZoneInfo("Europe/Prague")
OUT_DIR = "/workspace/brief_data"
ROUTINES = "/cursor/stores/store-3445c678-7ff4-49b5-9f6f-05803f800597/routines"
PLAN_PATH = "/workspace/thumbnail_samples/PLAN.md"
LOG_PATH = "/workspace/thumbnail_samples/EXPERIMENT_LOG.md"
CHANNELS = [
    {"name": "Built From Zero Labs", "channel_id": "UCUXWgseUFjJD3auuf9TGrIw",
     "token": "/workspace/youtube_auth/token.json",
     "thumbnails_changed": dt.date(2026, 12, 30)},  # the thumbnail experiment
    {"name": "Hecho Desde Cero Labs", "channel_id": "UCG5WkoLUH0ev1TVOPsoJJaQ",
     "token": "/workspace/youtube_auth/token_es.json"},
]
EVENT_DAYS = 21
VELOCITY_DAYS = 7
MD_COMMENT_CHARS = 300
MD_BREAKOUTS = 5  # per topic


def parse_args(argv):
    def day(text):
        return dt.datetime.strptime(text, "%Y-%m-%d").date()

    def count(text):
        if int(text) < 0:
            raise ValueError
        return int(text)

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--date", type=day, help="report date, YYYY-MM-DD (default: today in Prague)")
    p.add_argument("--out-dir", type=Path, default=Path(OUT_DIR))
    p.add_argument("--skip-youtube", action="store_true", help="no YouTube calls at all")
    p.add_argument("--skip-hype", action="store_true", help="no topic signals")
    p.add_argument("--topic", action="append", default=[], help="topic to check (repeatable)")
    p.add_argument("--topics-file", type=Path, help="topics to check, one per line")
    p.add_argument("--topic-ideas", type=Path, default=Path(ROUTINES, "topic-ideas.md"))
    p.add_argument("--events-calendar", type=Path, default=Path(ROUTINES, "events-calendar.md"))
    p.add_argument("--wiki", action="append", default=[], metavar="TOPIC=ARTICLE",
                   help="Wikipedia article for a topic (repeatable)")
    p.add_argument("--wiki-map", type=Path, help="file of TOPIC=ARTICLE lines")
    p.add_argument("--max-youtube-topics", type=count, default=6,
                   help="topics that get a YouTube search, 100 units each (default: 6)")
    args = p.parse_args(argv)
    if any("=" not in w for w in args.wiki):
        p.error("--wiki needs TOPIC=ARTICLE")
    return args


# --- files ------------------------------------------------------------------

def write_atomic(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path, source, errors):
    """The file's JSON object, or None if it is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        errors.append({"source": source, "error": f"{path.name}: {describe(e)}"})
        return None


def read_text(path, source, errors):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        errors.append({"source": source, "error": describe(e)})
        return None


def channel_in(report, channel_id):
    for channel in ((report or {}).get("youtube") or {}).get("channels", []):
        if channel["channel_id"] == channel_id:
            return channel
    return None


def previous_lookup(out_dir, report_date, errors):
    """Return a function: channel id -> its record in the latest earlier file with good stats."""
    names = sorted((p for p in out_dir.glob("*.json")
                    if re.fullmatch(r"\d{4}-\d\d-\d\d", p.stem) and p.stem < report_date.isoformat()),
                   reverse=True)
    cache = {}

    def lookup(channel_id):
        for path in names:
            if path not in cache:
                cache[path] = read_json(path, "previous_file", errors)
            channel = channel_in(cache[path], channel_id)
            if channel and channel["status"] == "ok":
                return {**channel, "date": path.stem}
        return None
    return lookup


# --- gathering --------------------------------------------------------------

def gather_youtube(args, *, report_date, now, as_of, quota, errors):
    """Return (youtube section, a client for searches or None, updated seen-comments state)."""
    state = read_json(args.out_dir / "comments_seen.json", "comments_seen", errors) or {}
    seen_by_channel = state.get("channels", {})
    today = read_json(args.out_dir / f"{report_date}.json", "today_file", errors)
    previous = previous_lookup(args.out_dir, report_date, errors)
    records, client = [], None
    for spec in CHANNELS:
        cid = spec["channel_id"]
        # A second run on the same day replaces the file, so keep what it already reported.
        carried = ((channel_in(today, cid) or {}).get("comments") or {}).get("new", [])
        seen = set(seen_by_channel[cid]) if cid in seen_by_channel else None
        record, yt, fetched = youtube.gather_channel(
            spec, quota=quota, previous=previous, seen=seen, carried=carried,
            now=now, as_of=as_of, errors=errors)
        records.append(record)
        client = client or yt
        if fetched is not None:
            seen_by_channel[cid] = sorted(fetched | (seen or set()))
    section = {"status": "ok" if any(r["status"] == "ok" for r in records) else "unavailable",
               "top_movers": youtube.top_movers(records), "channels": records}
    return section, client, {"channels": seen_by_channel}


def gather_hype(args, events, *, report_date, now, as_of, yt, quota, errors):
    texts = list(args.topic)
    if args.topics_file:
        texts += notes.plain_lines(read_text(args.topics_file, "topics_file", errors) or "")
    if args.topic or args.topics_file:
        topics = [{"label": t, "query": t, "source": "arguments", "parked": False} for t in texts]
    else:
        topics = notes.parse_topic_ideas(read_text(args.topic_ideas, "topic_ideas", errors) or "")
        topics += notes.topics_from_events(events, report_date)

    lines = notes.plain_lines(read_text(args.wiki_map, "wiki_map", errors) or "") if args.wiki_map else []
    wiki_map = {}
    for line in lines + args.wiki:
        topic, separator, article = line.rpartition("=")
        if separator and topic.strip() and article.strip():
            wiki_map[topic.strip().lower()] = article.strip()
        else:
            errors.append({"source": "wiki_map", "error": f"not TOPIC=ARTICLE: {line}"})
    names = {t[k].lower() for t in topics for k in ("label", "query")}
    for unused in sorted(set(wiki_map) - names):
        errors.append({"source": "wiki_map", "error": f"no topic matches '{unused}'"})

    return {"status": "ok" if topics else "unavailable", "topics": hype.gather(
        topics, wiki_map=wiki_map, report_date=report_date,
        since=as_of - dt.timedelta(days=VELOCITY_DAYS), now=now, yt=yt,
        yt_missing="skipped: --skip-youtube" if args.skip_youtube else "unavailable: no YouTube client",
        quota=quota, max_youtube=args.max_youtube_topics, errors=errors)}


def compare_groups(section, windows, pool, groups):
    """Treated against control in the first of the windows that has data for both."""
    if not section:
        return {"status": "unavailable", "error": "no YouTube data"}
    if section["status"] != "ok":
        return {k: section[k] for k in ("status", "error", "note") if k in section}
    changed = CHANNELS[0]["thumbnails_changed"].isoformat()
    for name in windows:
        window = section.get(name, {})
        values = {g: pool(window.get("videos", {}), groups[g]["ids"]) for g in ("treated", "control")}
        if all(values.values()):
            period = ("before the thumbnail change" if window["end"] < changed
                      else "partly before the thumbnail change" if window["start"] < changed
                      else "since the thumbnail change")
            return {"status": "ok", "window": name, "period": period,
                    "start": window["start"], "end": window["end"], **values}
    return {"status": "unavailable", "error": "no period has data for both groups"}


def gather_experiment(channels, errors):
    source = "thumbnail_experiment"
    plan = read_text(Path(PLAN_PATH), source, errors)
    # The log is optional: no error if it does not exist.
    log = read_text(Path(LOG_PATH), source, errors) if Path(LOG_PATH).exists() else None
    if plan is None and log is None:
        return {"status": "unavailable", "error": "no plan or log could be read"}
    result = notes.parse_experiment(plan, log)
    # The experiment runs on the English channel only.
    channel = channel_in({"youtube": {"channels": channels}}, CHANNELS[0]["channel_id"]) or {}
    result["ctr"] = compare_groups(channel.get("reporting"), ("since_thumbnail_change", "all_available"),
                                   youtube.pooled_ctr, result)
    result["average_view_percentage"] = compare_groups(
        channel.get("analytics"), ("last_7_days", "since_upload"), youtube.pooled_view_percentage, result)
    result["measure"] = next((m for m in ("ctr", "average_view_percentage")
                              if result[m]["status"] == "ok"), None)
    result["note"] = "treated includes videos whose new thumbnail was skipped or is still pending"
    return result


def gather(args, report_date, now):
    """Return (report, new seen-comments state or None). A failing source never raises."""
    errors, quota = [], Quota()
    # "Last N days" windows end now, or at the end of the day given with --date.
    end_of_day = dt.datetime.combine(report_date, dt.time(23, 59, 59), PRAGUE)
    as_of = now if report_date == now.astimezone(PRAGUE).date() else end_of_day.astimezone(dt.timezone.utc)

    def guarded(source, func):
        try:
            return func()
        except Exception as e:
            errors.append({"source": source, "error": describe(e)})
            return {"status": "unavailable", "error": describe(e)}

    calendar = read_text(args.events_calendar, "events_calendar", errors)
    all_events = []

    def events_section():
        if calendar is None:
            return {"status": "unavailable", "error": "events calendar could not be read"}
        parsed, unparsed = notes.parse_events(calendar, report_date)
        all_events.extend(parsed)
        return {"status": "ok", "window_days": EVENT_DAYS, "unparsed": unparsed,
                "upcoming": notes.events_in_window(parsed, report_date, EVENT_DAYS)}

    events = guarded("events", events_section)

    yt = seen_state = None
    if args.skip_youtube:
        youtube_section = {"status": "skipped"}
    else:
        def youtube_part():
            nonlocal yt, seen_state
            section, yt, seen_state = gather_youtube(
                args, report_date=report_date, now=now, as_of=as_of, quota=quota, errors=errors)
            return section
        youtube_section = guarded("youtube", youtube_part)

    hype_section = {"status": "skipped"} if args.skip_hype else guarded("hype", lambda: gather_hype(
        args, all_events, report_date=report_date, now=now, as_of=as_of, yt=yt, quota=quota, errors=errors))
    experiment = guarded("thumbnail_experiment",
                         lambda: gather_experiment(youtube_section.get("channels", []), errors))
    return {"date": report_date.isoformat(), "timezone": "Europe/Prague",
            "generated_at": now.astimezone(PRAGUE).isoformat(timespec="seconds"),
            "youtube": youtube_section, "thumbnail_experiment": experiment, "hype": hype_section,
            "events": events, "quota": quota.report(), "errors": errors}, seen_state


# --- Markdown ---------------------------------------------------------------

def num(value):
    return "n/a" if value is None else f"{value:,}"


def with_delta(value, delta):
    return f"{num(value)} ({'n/a' if delta is None else f'{delta:+,}'})"


def one_line(text, limit=MD_COMMENT_CHARS):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def unavailable(section):
    reason = section.get("error") or section.get("note")
    return section["status"] + (f" ({reason})" if reason else "")


def render_analytics(section):
    if section["status"] != "ok":
        return f"- Analytics: {unavailable(section)}"
    parts = []
    for name, label in (("last_7_days", "last 7 days"), ("since_upload", "since upload")):
        window = section[name]
        if window["status"] != "ok":
            parts.append(f"{label} {window['status']}")
            continue
        rows = window["videos"].values()
        pooled = youtube.pooled_view_percentage(window["videos"], window["videos"])
        parts.append(f"{label} (to {window['end']}) {pooled['views']:,} views, "
                     f"{sum(r['estimated_minutes_watched'] for r in rows):,} min, "
                     f"{pooled['weighted']:.1f}% viewed" if pooled else f"{label} no data")
    return "- Analytics: " + "; ".join(parts)


def render_reporting(section):
    if section["status"] != "ok":
        return f"- Impressions and CTR: {unavailable(section)}"
    parts = []
    for name in ("last_7_days", "all_available"):
        window = section[name]
        pooled = youtube.pooled_ctr(window["videos"], window["videos"])
        parts.append(f"{len(window['days'])} days {window['start']} to {window['end']}: "
                     + (f"{pooled['impressions']:,}, CTR {pooled['ctr']:.4g}" if pooled else "none"))
    missing = f"; {len(section['missing_days'])} days missing" if section["missing_days"] else ""
    return "- Impressions and CTR (CTR unit as in YouTube's report): " + "; ".join(parts) + missing


def render_youtube(section):
    lines = ["## YouTube"]
    if "channels" not in section:
        return lines + [unavailable(section)]
    for c in section["channels"]:
        lines += ["", f"### {c['name']}"]
        if c["status"] != "ok":
            lines.append(f"- Stats: {unavailable(c)}")
        else:
            before = c["compared_to"]
            lines.append("- " + " · ".join(f"{k.replace('_', ' ')} {with_delta(c['totals'][k], c['deltas'][k])}"
                                           for k in youtube.TOTALS))
            lines.append(f"- Change since {before['date']} ({before['hours']} h)" if before
                         else "- Change: n/a, no previous file")
            health = c["health"]
            lines.append(f"- Health: {health['checked']} videos checked, "
                         + ("no issues" if health["clean"] else f"{len(health['issues'])} with issues"))
            lines += [f"  - {i['title'] or 'unknown title'} (`{i['video_id']}`): {', '.join(i['problems'])}"
                      for i in health["issues"]]
            lines += [f"  - scheduled {s['publish_at']}: {s['title']} (`{s['video_id']}`)"
                      for s in health["scheduled"]]
            lines.append(f"- Uploads, last {youtube.RECENT_UPLOAD_DAYS} days (views / likes / comments):"
                         + ("" if c["recent_uploads"] else " none"))
            lines += [f"  - {v['title']} (`{v['video_id']}`): "
                      + " / ".join(with_delta(v[k], v["deltas"][k]) for k in youtube.STATS)
                      for v in c["recent_uploads"]]
        lines += [render_analytics(c["analytics"]), render_reporting(c["reporting"])]
        comments = c["comments"]
        lines.append(f"- New comments: {len(comments['new'])}"
                     + ("" if comments["status"] == "ok" else f"; {unavailable(comments)}"))
        lines += [f"  - {'reply, ' if m['is_reply'] else ''}{m['author']} on "
                  f"{m['video_title'] or m['video_id']} ({m['published_at']}, `{m['comment_id']}`): "
                  f"“{one_line(m['text'])}”" for m in comments["new"]]
    movers = section["top_movers"]
    lines += ["", "### Top movers"]
    if movers["status"] != "ok":
        return lines + [unavailable(movers)]
    lines += [f"- {v['title']} ({v['channel']}): {v['views_delta']:+,} in {v['hours']} h"
              + (", new" if v["new_since_previous"] else "") for v in movers["videos"]]
    if not movers["videos"]:
        lines.append("No video gained views.")
    if movers["not_compared"]:
        lines.append(f"Not compared: {', '.join(movers['not_compared'])}")
    return lines


def render_experiment(section):
    lines = ["## Thumbnail experiment"]
    if section["status"] != "ok":
        return lines + [unavailable(section)]
    lines.append(f"- Treated {section['treated']['count']}, control {section['control']['count']}")
    if section["thumbnails_set"] is None:
        lines.append("- Set / skipped: unknown, no experiment log")
    else:
        skipped = ", ".join(f"`{s['video_id']}`" for s in section["thumbnails_skipped"]) or "none"
        lines.append(f"- Set {len(section['thumbnails_set'])}; skipped: {skipped}; "
                     f"pending {len(section['thumbnails_pending'])}")
    for key, label, show in (
            ("ctr", "CTR", lambda g: f"{g['ctr']:.4g} ({g['impressions']:,} impressions)"),
            ("average_view_percentage", "Average % viewed",
             lambda g: f"{g['weighted']:.1f} (median {g['median']:.1f}, {g['videos']} videos)")):
        found = section[key]
        lines.append(f"- {label}: treated {show(found['treated'])}, control {show(found['control'])}; "
                     f"{found['start']} to {found['end']}, {found['period']}" if found["status"] == "ok"
                     else f"- {label}: {unavailable(found)}")
    lines.append(f"- Note: {section['note']}")
    return lines + [f"- Warning: {w}" for w in section["warnings"]]


def render_hype(section):
    lines = ["## Hype signals"]
    if not section.get("topics"):
        return lines + [unavailable(section)]
    lines.append("X volume: unavailable. Gap: left for the model. No total score.")
    for t in section["topics"]:
        wiki, velocity, trends = t["wikipedia"], t["youtube_velocity"], t["google_trends"]
        lines += ["", f"**{t['label']}**" + (" (parked)" if t["parked"] else "")]
        if wiki["status"] == "ok":
            guess = "" if wiki["matched_on"] in ("given", "default map", t["query"]) else f", matched on “{wiki['matched_on']}”"
            lines.append(f"- Wikipedia {wiki['score']}/2: {wiki['ratio']}x"
                         f"{', spike' if wiki['spike'] else ''} ({wiki['recent_daily_avg']:,}/day vs "
                         f"{wiki['baseline_daily_avg']:,}; {wiki['article']}{guess}; to {wiki['data_through']})")
        else:
            lines.append(f"- Wikipedia: {unavailable(wiki)}")
        if velocity["status"] != "ok":
            lines.append(f"- YouTube: {unavailable(velocity)}")
        else:
            top = "; ".join(f"{v['views_per_hour']:,}/h {one_line(v['title'], 60)}"
                            for v in velocity["top_videos"])
            lines.append(f"- YouTube “{t['query']}”: {top or 'no videos in the last 7 days'}")
            # The JSON lists breakouts among all checked videos; here only those in the top list.
            breakouts = {v["video_id"] for key in ("small_channel_breakouts", "breakout_unknown_subscribers")
                         for v in velocity[key]}
            for v in [v for v in velocity["top_videos"] if v["video_id"] in breakouts][:MD_BREAKOUTS]:
                if v["subscribers"] is None:
                    lines.append(f"  - {v['views']:,} views, subscriber count {v['subscribers_note']}: "
                                 f"{one_line(v['title'], 60)}")
                else:
                    lines.append(f"  - Small-channel breakout: {one_line(v['title'], 60)} "
                                 f"({v['views']:,} views, {v['subscribers']:,} subscribers)")
        if trends["status"] == "ok":
            lines.append(f"- Trends: {trends['first_half_avg']} → {trends['second_half_avg']}, "
                         f"latest {trends['latest']}")
    failed = [t["google_trends"] for t in section["topics"] if t["google_trends"]["status"] != "ok"]
    if failed:
        lines += ["", f"Google Trends, {len(failed)} of {len(section['topics'])} topics: {unavailable(failed[0])}"]
    return lines


def render_events(section):
    lines = [f"## Events, next {EVENT_DAYS} days"]
    if section["status"] != "ok":
        return lines + [unavailable(section)]
    lines += [f"- {e['date']} (in {e['days_until']} d): {e['event']}. Concept: {e['concept'] or 'n/a'}. "
              f"Publish: {e['publish_window'] or 'n/a'}" for e in section["upcoming"]]
    if not section["upcoming"]:
        lines.append("None.")
    return lines + [f"- Date not understood: {u}" for u in section["unparsed"]]


def render(report):
    quota = report["quota"]
    lines = [f"# Brief data, {report['date']}", ""]
    for part in (render_youtube(report["youtube"]), render_experiment(report["thumbnail_experiment"]),
                 render_hype(report["hype"]), render_events(report["events"])):
        lines += part + [""]
    lines += ["## Run", f"- Quota estimate: {quota['estimated_units']} units ("
              + (", ".join(f"{m} ×{n}" for m, n in quota["calls"].items()) or "no calls") + ")"]
    lines.append(f"- Errors: {len(report['errors']) or 'none'}")
    lines += [f"  - {e['source']}: {e['error']}" for e in report["errors"]]
    return "\n".join(lines) + "\n"


# --- main -------------------------------------------------------------------

def write_report(report, out_dir):
    write_atomic(out_dir / f"{report['date']}.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    write_atomic(out_dir / f"{report['date']}.md", render(report))


def main(argv=None):
    args = parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    report_date = args.date or now.astimezone(PRAGUE).date()
    try:
        args.out_dir.mkdir(parents=True, exist_ok=True)  # fail before spending quota
        report, seen_state = gather(args, report_date, now)
        write_report(report, args.out_dir)
    except OSError as e:
        print(f"could not write the output files: {e}", file=sys.stderr)
        return 1
    if seen_state is not None:
        # Only after the comments are safely in the output files.
        try:
            write_atomic(args.out_dir / "comments_seen.json", json.dumps(seen_state, indent=1) + "\n")
        except OSError as e:
            report["errors"].append({"source": "comments_seen", "error": describe(e)})
            try:
                write_report(report, args.out_dir)
            except OSError:
                print(f"could not save comments_seen.json: {e}", file=sys.stderr)
    print(f"{args.out_dir / report['date']}.json and .md written, {len(report['errors'])} errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
