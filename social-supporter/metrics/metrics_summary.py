#!/usr/bin/env python3
"""Compact text summary of the collector's latest.json, for the 07:00 morning brief.

  metrics-summary                      # new comments since yesterday 07:00 Europe/Prague
  metrics-summary --since-hours 12
  metrics-summary --since "2027-01-01 18:00"   # Europe/Prague unless a zone is given
  metrics-summary --json

Numbers in brackets are the change against the run about 24 h earlier. Always exits 0:
a missing, unreadable or stale latest.json is reported in the output.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PRAGUE = ZoneInfo("Europe/Prague")
UTC = timezone.utc
DEFAULT_FILE = "~/metrics/latest.json"
STALE_AFTER = timedelta(hours=2)  # the collector runs hourly
MORNING_HOUR = 7
MAX_COMMENT_LINES = 30


def parse_time(text, naive_zone=UTC):
    if not text:
        return None
    text = str(text).strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if len(text) > 5 and text[-5] in "+-" and text[-4:].isdigit():  # Meta's +0000
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (parsed.replace(tzinfo=naive_zone) if parsed.tzinfo is None else parsed).astimezone(UTC)


def local(moment, pattern="%d %b %H:%M"):
    return moment.astimezone(PRAGUE).strftime(pattern) if moment else "?"


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def fmt(value):
    if not is_number(value):
        return "–"
    return f"{value:,}" if isinstance(value, int) else f"{value:,.1f}"


def signed(value):
    return "±0" if value == 0 else ("+" if value > 0 else "−") + fmt(abs(value))


def short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def default_since(now):
    """Yesterday 07:00 Europe/Prague."""
    morning = (now.astimezone(PRAGUE) - timedelta(days=1)).replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0)
    return morning.astimezone(UTC)


def new_comments(latest, since):
    found = [comment for comment in latest.get("comments") or []
             if (seen := parse_time(comment.get("first_seen"))) and seen >= since]
    return sorted(found, key=lambda comment: comment.get("first_seen") or "")


def grouped(sources, field):
    """{text: [source names]} so the same error or note on several sources prints once."""
    out = {}
    for name, status in sources.items():
        for text in status.get(field) or []:
            out.setdefault(text, []).append(name)
    return out


def top_item(items, fields):
    score = lambda item: sum(item.get(field) or 0 for field in fields)
    best = max(items or [], key=score, default=None)
    return best if best and score(best) else None


def render(latest, now, since):
    day = (latest.get("deltas") or {}).get("day") or {}
    changes = day.get("values") or {}
    sources = latest.get("sources") or {}

    def val(label, value, key=None):
        change = changes.get(key)
        return f"{label} {fmt(value)}" + (f" ({signed(change)})" if change is not None else "")

    generated = parse_time((latest.get("generated_at") or {}).get("utc"))
    age = now - generated if generated else None
    lines = [f"Metrics, last updated {local(generated, '%d %b %Y %H:%M %Z')}"
             + (f" ({round(age.total_seconds() / 60)} min ago)" if age is not None else "")]
    if age is None or age > STALE_AFTER:
        lines.append("WARN: the data is stale (the hourly collector has not written for over 2 h)")
    lines.append(f"Changes in brackets are vs {local(parse_time(day.get('at')))}" if day
                 else "No run from about 24 h ago to compare with yet")

    for key, brand in (latest.get("meta") or {}).items():
        lines += ["", brand.get("label") or key]
        fb = brand.get("facebook")
        if fb:
            totals, base = fb.get("totals") or {}, f"meta.{key}.fb."
            lines.append("  Facebook: " + ", ".join([val("followers", fb.get("followers"), base + "followers"),
                                                     val("page likes", fb.get("fans"), base + "fans")]))
            if fb.get("posts") is None:
                lines.append("    posts: unavailable")
            else:
                lines.append("    30 d: " + ", ".join(val(label, totals.get(field), base + field) for label, field in (
                    ("posts", "posts"), ("reactions", "reactions"), ("comments", "comments"), ("shares", "shares"),
                    ("views", "views"), ("reach", "reach"))))
                best = top_item(fb["posts"], ("reactions", "comments", "shares"))
                if best:
                    lines.append(f"    top post: \"{short(best.get('text'), 60)}\" ({local(parse_time(best.get('created_time')), '%d %b')}): "
                                 f"{fmt(best.get('reactions'))} reactions, {fmt(best.get('comments'))} comments, {fmt(best.get('views'))} views")
        ig = brand.get("instagram")
        if ig:
            totals, base = ig.get("totals") or {}, f"meta.{key}.ig."
            lines.append("  Instagram: " + val("followers", ig.get("followers"), base + "followers"))
            if ig.get("media") is None:
                lines.append("    media: unavailable")
            else:
                lines.append("    30 d: " + ", ".join(val(label, totals.get(field), base + field) for label, field in (
                    ("media", "media"), ("likes", "likes"), ("comments", "comments"), ("views", "views"), ("reach", "reach"))))
                best = top_item(ig["media"], ("likes", "comments"))
                if best:
                    lines.append(f"    top media: \"{short(best.get('text'), 60)}\" ({local(parse_time(best.get('timestamp')), '%d %b')}): "
                                 f"{fmt(best.get('likes'))} likes, {fmt(best.get('comments'))} comments, {fmt(best.get('views'))} views")
        messages = [f"{network} {fmt(info.get('conversations'))} conversations, {fmt(info.get('unread'))} unread"
                    for network, info in (brand.get("messages") or {}).items() if info.get("available")]
        if messages:
            lines.append("  Messages: " + "; ".join(messages))
    for name, status in sources.items():
        if name.startswith("meta.") and name.split(".", 1)[1] not in (latest.get("meta") or {}):
            lines += ["", f"{name.split('.', 1)[1]}: no data ({status.get('status')})"]

    labels = {key: brand.get("label") or key for key, brand in (latest.get("meta") or {}).items()}
    fresh = new_comments(latest, since)
    lines += ["", f"New comments since {local(since, '%d %b %H:%M %Z')}: {len(fresh) or 'none'}"]
    for comment in fresh[:MAX_COMMENT_LINES]:
        network = "FB" if comment.get("network") == "facebook" else "IG"
        kind = "reply" if comment.get("parent") else "comment"
        lines.append(f"  {labels.get(comment.get('brand'), comment.get('brand'))} {network} {kind} by {comment.get('author') or 'someone'}"
                     f" ({local(parse_time(comment.get('created_time')))}): {short(comment.get('text'), 140)}")
    if len(fresh) > MAX_COMMENT_LINES:
        lines.append(f"  … and {len(fresh) - MAX_COMMENT_LINES} more")

    lines += ["", "YouTube"]
    channels = (latest.get("youtube") or {}).get("channels") or []
    if not channels:
        status = sources.get("youtube") or {}
        lines.append("  " + ("; ".join((status.get("notes") or []) + (status.get("errors") or [])) or "no data"))
    for channel in channels:
        base = f"youtube.{channel.get('id')}."
        subscribers = "subscribers hidden" if channel.get("subscribers_hidden") else val("subscribers", channel.get("subscribers"), base + "subscribers")
        lines.append(f"  {channel.get('name')}: " + ", ".join([subscribers, val("views", channel.get("views"), base + "views"),
                                                            val("videos", channel.get("video_count"), base + "video_count")]))
        videos = channel.get("videos") or []
        if videos:
            video = videos[0]
            lines.append(f"    latest: \"{short(video.get('title'), 60)}\" ({local(parse_time(video.get('published_at')), '%d %b')}): "
                         f"{fmt(video.get('views'))} views, {fmt(video.get('likes'))} likes, {fmt(video.get('comments'))} comments")

    lines += ["", "Websites"]
    websites = latest.get("websites") or {}
    for key, site in websites.items():
        windows = site.get("windows") or {}
        w24, base = windows.get("last_24h") or {}, f"web.{key}.last_24h."
        pick = lambda window, field: fmt((windows.get(window) or {}).get(field))
        if site.get("kind") == "nginx":
            lines.append(f"  {site.get('label')}: requests today {pick('today', 'requests')} · "
                         f"{val('24 h', w24.get('requests'), base + 'requests')} · 7 d {pick('last_7d', 'requests')}")
            lines.append("    24 h: " + ", ".join([val("page loads", w24.get("page_loads"), base + "page_loads"),
                                                   val("blocked by basic auth (401)", w24.get("blocked_401"), base + "blocked_401"),
                                                   val("404s", w24.get("not_found"), base + "not_found")])
                         + "; visitors and referrers unavailable")
            continue
        lines.append(f"  {site.get('label')} (visitors / pageviews): today {pick('today', 'visitors')} / {pick('today', 'pageviews')} · "
                     f"{val('24 h', w24.get('visitors'), base + 'visitors')} / {val('', w24.get('pageviews'), base + 'pageviews').strip()} · "
                     f"7 d {pick('last_7d', 'visitors')} / {pick('last_7d', 'pageviews')}")
        if "orders" in w24:
            lines.append("    funnel 24 h: " + " · ".join([
                val("product views", w24.get("product_views"), base + "product_views"),
                f"add-to-cart {fmt(w24.get('add_to_cart_actions'))} actions ({fmt(w24.get('add_to_cart_units'))} units)",
                val("checkout starts", w24.get("checkout_starts"), base + "checkout_starts"),
                val("orders", w24.get("orders"), base + "orders"),
                val("restock signups", w24.get("restock_signups"), base + "restock_signups")]))
        if w24.get("not_found") or w24.get("js_errors"):
            lines.append(f"    24 h: 404s {fmt(w24.get('not_found'))}, JS errors {fmt(w24.get('js_errors'))}")
    for name, status in sources.items():
        if name.startswith("web.") and name.split(".", 1)[1] not in websites:
            lines.append(f"  {name.split('.', 1)[1]}: no data ({status.get('status')})")

    for title, field in (("Problems", "errors"), ("Notes", "notes")):
        items = grouped(sources, field)
        if items:
            lines += ["", title] + [f"  {', '.join(names)}: {text}" for text, names in items.items()]
    return "\n".join(lines)


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", default=os.environ.get("METRICS_LATEST", DEFAULT_FILE), help="path of latest.json")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--since", help="new comments since this ISO time (Europe/Prague unless a zone is given)")
    group.add_argument("--since-hours", type=float, help="new comments of the last N hours")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    now = now or datetime.now(UTC)
    if args.since:
        since = parse_time(args.since, PRAGUE)
        if since is None:
            parser.error(f"bad --since time: {args.since}")
    elif args.since_hours is not None:
        since = now - timedelta(hours=args.since_hours)
    else:
        since = default_since(now)

    path = os.path.expanduser(args.file)
    problem = None
    try:
        with open(path, encoding="utf-8") as handle:
            latest = json.load(handle)
        if not isinstance(latest, dict):
            raise ValueError
    except FileNotFoundError:
        problem = f"{path} not found (has metrics-collect run yet?)"
    except (OSError, ValueError) as error:
        problem = f"cannot read {path} ({type(error).__name__})"
    if problem:
        print(json.dumps({"error": problem}) if args.json else f"Metrics: no data. {problem}")
        return 0

    if args.json:
        generated = parse_time((latest.get("generated_at") or {}).get("utc"))
        print(json.dumps({
            "generated_at": latest.get("generated_at"),
            "age_minutes": round((now - generated).total_seconds() / 60) if generated else None,
            "stale": generated is None or now - generated > STALE_AFTER,
            "comments_since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "new_comments": new_comments(latest, since),
            "counters": latest.get("counters") or {},
            "changes_24h": (latest.get("deltas") or {}).get("day"),
            "problems": grouped(latest.get("sources") or {}, "errors"),
            "notes": grouped(latest.get("sources") or {}, "notes"),
        }, ensure_ascii=False, indent=1))
    else:
        print(render(latest, now, since))
    return 0


if __name__ == "__main__":
    sys.exit(main())
