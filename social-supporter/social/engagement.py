#!/usr/bin/env python3
"""Facebook Page and Instagram engagement snapshot (Meta Graph API).

Prints follower counts, per-post engagement for the last 30 days, new comments since
the previous snapshot, and what is waiting in the post queue. Writes the new snapshot
atomically unless --dry-run is given. Never prints the access token and never
modifies the queue file.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

API_BASE = "https://graph.facebook.com/v27.0"
STORE = "/cursor/stores/store-a0f51740-bc20-4e22-a428-067bdc37935d/social"
DEFAULT_TOKEN_FILE = "/home/box/.secrets/meta_page_token"
DEFAULT_IDS_FILE = "/home/box/.secrets/meta_ids.json"
PRAGUE = ZoneInfo("Europe/Prague")
UTC = timezone.utc
WINDOW_DAYS = 30
MAX_PAGES = 10          # pagination cap per list
MAX_SEEN_IDS = 5000
TIMEOUT = 20
DRAFT_STATUSES = {"draft", "pending", "pending_approval", "awaiting_approval", "needs_approval", "proposed", "review"}
APPROVED_STATUSES = {"approved", "scheduled", "ready"}
FINISHED_STATUSES = {"posted", "published", "done", "rejected", "cancelled", "canceled", "skipped", "archived"}


class ApiError(Exception):
    """Carries a short, token-free reason."""


class Graph:
    def __init__(self, token, base):
        self.token = token
        self.base = base.rstrip("/")

    def _scrub(self, text):
        return str(text).replace(self.token, "<token>") if self.token else str(text)

    def _short_error(self, status, body):
        try:
            error = json.loads(body)["error"]
            message, code = str(error.get("message", "")), error.get("code")
        except (ValueError, KeyError, TypeError, AttributeError):
            return f"HTTP {status}"
        permissions = list(dict.fromkeys(re.findall(r"\b((?:pages|instagram|business|ads)_[a-z_]+|read_insights)\b", message)))
        if permissions:
            return "needs " + " or ".join(permissions) + " permission"
        if code == 190:
            return "access token invalid or expired"
        if code in (4, 17, 32, 613):
            return "rate limited by Meta"
        return self._scrub(f"HTTP {status} (#{code}) {' '.join(message.split())[:90]}")

    def get_url(self, url):
        request = urllib.request.Request(url, headers={"User-Agent": "engagement-snapshot"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise ApiError(self._short_error(error.code, error.read().decode("utf-8", "replace"))) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise ApiError(self._scrub(f"network error: {reason}")) from None
        except ValueError:
            raise ApiError("unreadable response") from None

    def get(self, path, **params):
        params["access_token"] = self.token
        return self.get_url(f"{self.base}/{path.lstrip('/')}?{urllib.parse.urlencode(params)}")

    def get_list(self, path, keep=lambda item: True, **params):
        """All items of a paged edge, stopping at the first item `keep` rejects."""
        items = []
        page = self.get(path, **params)
        for _ in range(MAX_PAGES):
            for item in page.get("data") or []:
                if not keep(item):
                    return items
                items.append(item)
            next_url = (page.get("paging") or {}).get("next")
            if not next_url or not next_url.startswith(self.base.split("/v")[0]):
                break
            page = self.get_url(next_url)
        return items


def parse_time(text):
    if not text:
        return None
    for parser in (datetime.fromisoformat, lambda value: datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")):
        try:
            parsed = parser(str(text))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def local(text_or_time, fmt="%d %b %H:%M"):
    moment = parse_time(text_or_time) if isinstance(text_or_time, str) else text_or_time
    return moment.astimezone(PRAGUE).strftime(fmt) if moment else "?"


def short(text, limit=70):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        raise SystemExit(f"cannot read {path}: {type(error).__name__}")


def delta(now, before):
    if not isinstance(now, int) or not isinstance(before, int):
        return ""
    return f" ({now - before:+d})" if now != before else " (no change)"


def metric(label, post, previous, key):
    value = post.get(key)
    if value is None:
        return f"{label} unreadable"
    return f"{label} {value}{delta(value, (previous or {}).get(key)) if previous else ''}"


def summary_count(node, key):
    try:
        return int(node[key]["summary"]["total_count"])
    except (KeyError, TypeError, ValueError):
        return None


def shares_count(node):
    """Share count, or None when Meta left the shares field out (0 would look like a real count)."""
    if "shares" not in node:
        return None
    return int((node["shares"] or {}).get("count", 0))


def fb_comment(item, post_id):
    return {
        "id": item.get("id"),
        "post_id": post_id,
        "from": (item.get("from") or {}).get("name"),
        "message": item.get("message"),
        "created_time": item.get("created_time"),
        "parent": (item.get("parent") or {}).get("id"),
    }


def fetch_facebook(graph, page_id, since, previous, errors):
    fb = {"page_id": page_id, "followers_count": None, "fan_count": None, "posts_source": "published_posts",
          "posts": None, "visitor_posts": None, "reviews": None}
    try:
        page = graph.get(page_id, fields="followers_count,fan_count")
        fb["followers_count"], fb["fan_count"] = page.get("followers_count"), page.get("fan_count")
    except ApiError as error:
        errors["facebook_page"] = str(error)

    in_window = lambda item: (parse_time(item.get("created_time")) or since) >= since
    posts = None
    for fields in ("id,created_time,message,story,permalink_url", "id,created_time,message,story"):
        try:
            posts = graph.get_list(f"{page_id}/published_posts", keep=in_window, fields=fields, limit=100)
            errors.pop("facebook_posts", None)
            break
        except ApiError as error:
            errors["facebook_posts"] = str(error)
    if posts is None:
        fb["posts"] = (previous.get("facebook") or {}).get("posts")  # keep the last known list
        fb["posts_source"] = "previous snapshot"
    else:
        for post in posts:
            post.update(reactions=None, comments=None, shares=None, shares_field_returned=False, comment_items=None)
        fb["posts"] = posts
        fetch_fb_engagement(graph, page_id, posts, errors)

    for key, edge, fields in (
        ("visitor_posts", "visitor_posts", "id,created_time,message,from,permalink_url"),
        ("reviews", "ratings", "created_time,reviewer,review_text,recommendation_type,open_graph_story"),
    ):
        try:
            fb[key] = graph.get_list(f"{page_id}/{edge}", keep=in_window, fields=fields, limit=100)
        except ApiError as error:
            errors[f"facebook_{key}"] = str(error)
    return fb


def fetch_fb_engagement(graph, page_id, posts, errors):
    """Fill reactions, comments, shares. Each kind is tried on its own so one refusal loses only that kind."""
    if not posts:
        return
    by_id = {post["id"]: post for post in posts}
    try:  # one call for everything; refused when the token lacks the content permissions
        fields = "id,shares,reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0).filter(stream)"
        for item in graph.get_list(f"{page_id}/published_posts", fields=fields, limit=100,
                                   keep=lambda item: item.get("id") in by_id):
            post = by_id[item["id"]]
            post["reactions"], post["comments"] = summary_count(item, "reactions"), summary_count(item, "comments")
            post["shares_field_returned"] = "shares" in item
            post["shares"] = shares_count(item)
        bulk = True
    except ApiError:
        bulk = False

    blocked = set()  # a kind refused once is not asked again for the other posts
    for post in posts:
        if not bulk:
            for kind, read in (
                ("reactions", lambda: summary_count({"r": graph.get(f"{post['id']}/reactions", summary="total_count", limit=0)}, "r")),
                ("comments", lambda: summary_count({"c": graph.get(f"{post['id']}/comments", summary="total_count", limit=0, filter="stream")}, "c")),
                ("shares", lambda: graph.get(post["id"], fields="shares")),
            ):
                if kind in blocked:
                    continue
                try:
                    value = read()
                except ApiError as error:
                    blocked.add(kind)
                    errors[f"facebook_{kind}"] = str(error)
                    continue
                if kind == "shares":
                    post["shares_field_returned"] = "shares" in value
                    post["shares"] = shares_count(value)
                else:
                    post[kind] = value
        if post["comments"] and "comment_items" not in blocked:
            try:
                items = graph.get_list(f"{post['id']}/comments", fields="id,from,message,created_time,parent",
                                       filter="stream", order="chronological", limit=100)
                post["comment_items"] = [fb_comment(item, post["id"]) for item in items]
            except ApiError as error:
                blocked.add("comment_items")
                errors["facebook_comment_texts"] = str(error)
        elif post["comments"] == 0:
            post["comment_items"] = []


def fetch_instagram(graph, ig_id, since, previous, errors):
    ig = {"ig_id": ig_id, "followers_count": None, "media_count": None, "media": None}
    try:
        account = graph.get(ig_id, fields="followers_count,media_count")
        ig["followers_count"], ig["media_count"] = account.get("followers_count"), account.get("media_count")
    except ApiError as error:
        errors["instagram_account"] = str(error)
    try:
        ig["media"] = graph.get_list(
            f"{ig_id}/media", fields="id,caption,media_type,permalink,timestamp,like_count,comments_count", limit=100,
            keep=lambda item: (parse_time(item.get("timestamp")) or since) >= since,
        )
    except ApiError as error:
        errors["instagram_media"] = str(error)
        ig["media"] = (previous.get("instagram") or {}).get("media")
        return ig
    for media in ig["media"]:
        media["comment_items"] = None
        if "instagram_comments" in errors:
            continue
        try:
            items = graph.get_list(f"{media['id']}/comments", limit=100,
                                   fields="id,text,username,timestamp,replies{id,text,username,timestamp}")
        except ApiError as error:
            errors["instagram_comments"] = str(error)
            continue
        flat = []
        for item in items:
            flat.append({"id": item.get("id"), "media_id": media["id"], "from": item.get("username"),
                         "message": item.get("text"), "created_time": item.get("timestamp"), "parent": None})
            for reply in (item.get("replies") or {}).get("data") or []:
                flat.append({"id": reply.get("id"), "media_id": media["id"], "from": reply.get("username"),
                             "message": reply.get("text"), "created_time": reply.get("timestamp"), "parent": item.get("id")})
        media["comment_items"] = flat
    return ig


def review_id(review):
    story = (review.get("open_graph_story") or {}).get("id")
    return story or f"{(review.get('reviewer') or {}).get('id', '?')}:{review.get('created_time', '?')}"


def post_title(post):
    return short(post.get("message") or post.get("caption") or post.get("story") or "(no text)", 60)


def queue_lines(path, today):
    queue = load_json(path)
    if queue is None:
        return [f"Queue: file not found ({path})"]
    items = queue.get("items", []) if isinstance(queue, dict) else queue
    drafts, due, other = [], [], []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "")).strip().lower()
        name = f"{item.get('title') or item.get('id') or '?'} [{item.get('id', '?')}]"
        scheduled = parse_time(item.get("scheduled_at"))
        if scheduled and scheduled.tzinfo is None:
            scheduled = scheduled.replace(tzinfo=PRAGUE)
        when = scheduled.astimezone(PRAGUE) if scheduled else None
        if status in DRAFT_STATUSES or (not status and not item.get("approved_at")):
            drafts.append(name + (f", proposed for {when:%d %b %H:%M}" if when else ""))
        elif status in APPROVED_STATUSES:
            if when and when.date() == today:
                due.append(f"{name} at {when:%H:%M}")
            elif when and when.date() < today:
                other.append(f"{name}: approved for {when:%d %b %H:%M} but not posted")
        elif status not in FINISHED_STATUSES:
            other.append(f"{name}: status {status or 'missing'}")
    lines = ["Queue:"]
    lines.append("  drafts awaiting approval: " + ("; ".join(drafts) or "none"))
    lines.append("  approved and scheduled today: " + ("; ".join(due) or "none"))
    if other:
        lines.append("  needs a look: " + "; ".join(other))
    return lines


def carry(current, previous, keys):
    """Keep the last known value when a number could not be read this time."""
    stale = []
    for key in keys:
        if current.get(key) is None and isinstance((previous or {}).get(key), int):
            current[key] = previous[key]
            stale.append(key)
    return stale


def write_atomic(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    handle, temp = tempfile.mkstemp(prefix=".engagement.", suffix=".tmp", dir=directory)
    try:
        os.chmod(temp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


ERROR_LABELS = {
    "facebook_page": "FB follower counts", "facebook_posts": "FB post list", "facebook_reactions": "FB post reactions",
    "facebook_comments": "FB post comment counts", "facebook_shares": "FB post shares", "facebook_comment_texts": "FB comment texts",
    "facebook_visitor_posts": "FB visitor posts", "facebook_reviews": "FB reviews", "instagram_account": "IG follower count",
    "instagram_media": "IG media list", "instagram_comments": "IG comments",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--token-file", default=os.environ.get("META_PAGE_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    parser.add_argument("--ids-file", default=os.environ.get("META_IDS_FILE", DEFAULT_IDS_FILE))
    parser.add_argument("--state", default=os.environ.get("ENGAGEMENT_STATE", f"{STORE}/engagement.json"))
    parser.add_argument("--queue", default=os.environ.get("SOCIAL_QUEUE", f"{STORE}/queue.json"))
    parser.add_argument("--dry-run", action="store_true", help="fetch and print, do not write the snapshot")
    parser.add_argument("--api-base", default=os.environ.get("META_GRAPH_BASE", API_BASE), help=argparse.SUPPRESS)
    args = parser.parse_args()

    now = datetime.now(UTC)
    today = now.astimezone(PRAGUE).date()
    queue = queue_lines(args.queue, today)

    problems = []
    token = ""
    try:
        with open(args.token_file, encoding="utf-8") as handle:
            token = handle.read().strip()
        if not token:
            problems.append(f"token file is empty: {args.token_file}")
    except OSError as error:
        problems.append(f"cannot read token file {args.token_file} ({type(error).__name__})")
    ids = {}
    try:
        with open(args.ids_file, encoding="utf-8") as handle:
            ids = json.load(handle)
        if not isinstance(ids, dict) or not ids.get("page_id") or not ids.get("ig_id"):
            problems.append(f"ids file needs page_id and ig_id: {args.ids_file}")
    except (OSError, ValueError) as error:
        problems.append(f"cannot read ids file {args.ids_file} ({type(error).__name__})")
    if problems:
        print("Social engagement: could not be read. " + "; ".join(problems) + ". Snapshot left unchanged.")
        print("\n".join(queue))
        return 1

    previous = load_json(args.state, {}) or {}
    for post in (previous.get("facebook") or {}).get("posts") or []:
        if post.get("shares_field_returned") is False:
            post["shares"] = None  # older snapshots stored 0 when Meta returned no shares field
    since = now - timedelta(days=WINDOW_DAYS)
    graph = Graph(token, args.api_base)
    errors = {}
    fb = fetch_facebook(graph, str(ids["page_id"]), since, previous, errors)
    ig = fetch_instagram(graph, str(ids["ig_id"]), since, previous, errors)
    prev_fb, prev_ig = previous.get("facebook") or {}, previous.get("instagram") or {}
    stale_fb = carry(fb, prev_fb, ("followers_count", "fan_count"))
    stale_ig = carry(ig, prev_ig, ("followers_count", "media_count"))

    def count(value, before, stale):
        if value is None:
            return "unreadable"
        return f"{value} (not refreshed, last known)" if stale else f"{value}{delta(value, before) if previous else ''}"

    lines = [f"Social engagement, {local(now, '%d %b %Y %H:%M %Z')}"
             + (f" (previous snapshot {local(previous.get('captured_at'), '%d %b %H:%M %Z')})" if previous.get("captured_at") else " (first snapshot)")]
    lines.append(f"Facebook: followers {count(fb['followers_count'], prev_fb.get('followers_count'), 'followers_count' in stale_fb)}"
                 f", page likes {count(fb['fan_count'], prev_fb.get('fan_count'), 'fan_count' in stale_fb)}")
    lines.append(f"Instagram: followers {count(ig['followers_count'], prev_ig.get('followers_count'), 'followers_count' in stale_ig)}"
                 f", media {count(ig['media_count'], prev_ig.get('media_count'), 'media_count' in stale_ig)}")

    prev_posts = {post.get("id"): post for post in prev_fb.get("posts") or []}
    lines.append("")
    if "facebook_posts" in errors:
        lines.append("Facebook posts: list could not be read this time")
    else:
        lines.append(f"Facebook posts, last {WINDOW_DAYS} days: {len(fb['posts'])}")
        for post in fb["posts"]:
            before = prev_posts.get(post["id"])
            new = " NEW" if previous and before is None else ""
            numbers = ", ".join(metric(label, post, before, key) for label, key in (("reactions", "reactions"), ("comments", "comments"), ("shares", "shares")))
            if all(post.get(key) is None for key in ("reactions", "comments", "shares")):
                numbers = "reactions, comments and shares unreadable"
            lines.append(f"  {local(post.get('created_time'))}{new} \"{post_title(post)}\": {numbers}")
    prev_media = {media.get("id"): media for media in prev_ig.get("media") or []}
    if "instagram_media" in errors:
        lines.append("Instagram media: list could not be read this time")
    else:
        lines.append(f"Instagram media, last {WINDOW_DAYS} days: {len(ig['media'])}")
        for media in ig["media"]:
            before = prev_media.get(media["id"])
            new = " NEW" if previous and before is None else ""
            numbers = ", ".join(metric(label, media, before, key) for label, key in (("likes", "like_count"), ("comments", "comments_count")))
            lines.append(f"  {local(media.get('timestamp'))}{new} \"{post_title(media)}\": {numbers}")

    # New comments, replies, visitor posts and reviews since the previous snapshot.
    prev_seen = previous.get("seen_comment_ids") or {}
    seen = {}
    fresh = []
    titles = {post["id"]: post_title(post) for post in fb["posts"] or []}
    titles.update({media["id"]: post_title(media) for media in ig["media"] or []})

    def track(key, readable, entries):
        """entries: (id, line). Returns the updated seen list (None while never readable)."""
        old = prev_seen.get(key)
        if not readable:
            return old
        known = set(old or [])
        for entry_id, line in entries:
            if entry_id and entry_id not in known:
                known.add(entry_id)
                fresh.append(line)
        ordered = [entry_id for entry_id in (old or []) if entry_id in known]
        ordered += [entry_id for entry_id, _ in entries if entry_id and entry_id not in set(ordered)]
        return list(dict.fromkeys(ordered))[-MAX_SEEN_IDS:]

    def comment_line(network, item, parent_key):
        kind = "reply" if item.get("parent") else "comment"
        return (item.get("id"), f"  {network} {kind} by {item.get('from') or 'someone'} on \"{titles.get(item.get(parent_key), '?')}\""
                f" ({local(item.get('created_time'))}): {short(item.get('message'), 120)}")

    fb_items = [item for post in fb["posts"] or [] for item in post.get("comment_items") or []]
    fb_readable = "facebook_posts" not in errors and not ({"facebook_comments", "facebook_comment_texts"} & set(errors))
    seen["facebook"] = track("facebook", fb_readable, [comment_line("FB", item, "post_id") for item in fb_items])
    ig_items = [item for media in ig["media"] or [] for item in media.get("comment_items") or []]
    ig_readable = not ({"instagram_media", "instagram_comments"} & set(errors))
    seen["instagram"] = track("instagram", ig_readable, [comment_line("IG", item, "media_id") for item in ig_items])
    seen["facebook_visitor_posts"] = track("facebook_visitor_posts", fb["visitor_posts"] is not None, [
        (item.get("id"), f"  FB visitor post by {(item.get('from') or {}).get('name') or 'someone'} ({local(item.get('created_time'))}): {short(item.get('message'), 120)}")
        for item in fb["visitor_posts"] or []])
    seen["facebook_reviews"] = track("facebook_reviews", fb["reviews"] is not None, [
        (review_id(item), f"  FB review by {(item.get('reviewer') or {}).get('name') or 'someone'}, {item.get('recommendation_type') or 'no rating'}"
         f" ({local(item.get('created_time'))}): {short(item.get('review_text'), 120)}")
        for item in fb["reviews"] or []])

    lines.append("")
    if fresh:
        lines.append(f"New comments since the last snapshot: {len(fresh)}")
        lines += fresh
    else:
        unread = [name for name, ok in (("Facebook", fb_readable), ("Instagram", ig_readable)) if not ok]
        lines.append("no new comments" + (f" ({' and '.join(unread)} comments could not be read)" if unread else ""))
    if errors:
        grouped = {}
        for key, reason in errors.items():
            grouped.setdefault(reason, []).append(ERROR_LABELS.get(key, key))
        lines.append("Could not read: " + "; ".join(f"{', '.join(names)} ({reason})" for reason, names in grouped.items()))
    lines.append("")
    lines += queue

    snapshot = {
        "date": today.isoformat(),
        "captured_at": now.isoformat(),
        "window_start": since.isoformat(),
        "complete": not errors,
        "previous_captured_at": previous.get("captured_at"),
        "facebook": fb,
        "instagram": ig,
        "seen_comment_ids": seen,
        "errors": errors,
    }
    if args.dry_run:
        lines.append("(dry run: snapshot not written)")
    else:
        try:
            write_atomic(args.state, snapshot)
        except OSError as error:
            print("\n".join(lines))
            print(f"Snapshot could NOT be written to {args.state} ({type(error).__name__})")
            return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
