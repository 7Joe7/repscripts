"""Our own channels: totals, deltas, video health, new comments and Analytics."""
from __future__ import annotations

import datetime as dt
import os
from collections import Counter

RECENT_UPLOAD_DAYS = 14
FIRST_RUN_COMMENT_DAYS = 7
MAX_PAGES = 100           # bound on every paged request
MAX_REPLY_THREADS = 200   # threads whose full reply list is fetched per run
TOP_MOVERS = 5
STATS = ("views", "likes", "comments")
TOTALS = ("views", "subscribers", "video_count", "likes", "comments")
ANALYTICS_SCOPES = {"yt-analytics", "yt-analytics.readonly"}
IMPRESSIONS, CTR = "videoThumbnailImpressions", "videoThumbnailImpressionsClickRate"


# --- small helpers ----------------------------------------------------------

def describe(e):
    return f"{type(e).__name__}: {' '.join(str(e).split())}"[:300]


def parse_time(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def to_int(value):
    """API counts are strings; a missing one is hidden or disabled, not zero."""
    return None if value is None else int(value)


def minus(new, old):
    return None if new is None or old is None else new - old


def batches(items, size=50):
    return [items[i:i + size] for i in range(0, len(items), size)]


class Quota:
    """Runs Data API requests and counts them."""

    def __init__(self):
        self.calls = Counter()

    def run(self, method, request):
        self.calls[method] += 1
        return request.execute(num_retries=2)

    def report(self):
        return {"calls": dict(sorted(self.calls.items())),
                "estimated_units": sum(n * (100 if m == "search.list" else 1)
                                       for m, n in self.calls.items())}


# --- auth (same pattern as check_stats.py) ----------------------------------

def get_credentials(token_path):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    creds = Credentials.from_authorized_user_file(token_path)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        refreshed = creds.to_json()
        with open(token_path, "w") as f:
            f.write(refreshed)
        os.chmod(token_path, 0o600)
    return creds


def build_service(name, version, creds):
    from googleapiclient.discovery import build
    return build(name, version, credentials=creds, cache_discovery=False)


# --- channel and videos -----------------------------------------------------

def pages(quota, method, make_request):
    """Yield the items of every page. Fails past MAX_PAGES instead of returning part of the data."""
    token = None
    for _ in range(MAX_PAGES):
        response = quota.run(method, make_request(token))
        yield from response.get("items", [])
        token = response.get("nextPageToken")
        if not token:
            return
    raise RuntimeError(f"{method}: more than {MAX_PAGES} pages")


def fetch_uploads(yt, quota, playlist_id):
    try:
        return [i["contentDetails"]["videoId"] for i in pages(
            quota, "playlistItems.list", lambda token: yt.playlistItems().list(
                part="contentDetails", playlistId=playlist_id, maxResults=50, pageToken=token))]
    except Exception as e:
        if "playlistNotFound" in str(e):  # a channel with no uploads
            return []
        raise


def video_row(v):
    stats, status = v.get("statistics", {}), v.get("status", {})
    details = v.get("contentDetails", {})
    return {"title": v["snippet"]["title"], "published_at": v["snippet"]["publishedAt"],
            "views": to_int(stats.get("viewCount")), "likes": to_int(stats.get("likeCount")),
            "comments": to_int(stats.get("commentCount")),
            "upload_status": status.get("uploadStatus"),
            "rejection_reason": status.get("rejectionReason"),
            "failure_reason": status.get("failureReason"),
            "privacy_status": status.get("privacyStatus"), "publish_at": status.get("publishAt"),
            "made_for_kids": status.get("madeForKids"),
            "self_declared_made_for_kids": status.get("selfDeclaredMadeForKids"),
            "region_restriction": details.get("regionRestriction"),
            "yt_rating": details.get("contentRating", {}).get("ytRating")}


def is_scheduled(row, now):
    return (row["privacy_status"] == "private" and row["publish_at"] is not None
            and parse_time(row["publish_at"]) > now)


def video_problems(row, now):
    problems = []
    if row["upload_status"] != "processed":
        problems.append(f"uploadStatus={row['upload_status']}")
    if row["privacy_status"] != "public" and not is_scheduled(row, now):
        problems.append(f"privacyStatus={row['privacy_status']}")
    for key, name in (("rejection_reason", "rejectionReason"), ("failure_reason", "failureReason"),
                      ("made_for_kids", "madeForKids"),
                      ("self_declared_made_for_kids", "selfDeclaredMadeForKids"),
                      ("region_restriction", "regionRestriction"), ("yt_rating", "ytRating")):
        if row[key]:
            problems.append(f"{name}={row[key]}")
    return problems


def fetch_channel(yt, quota, channel_id, now):
    items = quota.run("channels.list", yt.channels().list(
        part="snippet,statistics,contentDetails", mine=True)).get("items", [])
    if not items or items[0]["id"] != channel_id:
        raise RuntimeError(f"unexpected channel: {[i['id'] for i in items]}")
    stats = items[0].get("statistics", {})
    ids = fetch_uploads(yt, quota, items[0]["contentDetails"]["relatedPlaylists"]["uploads"])
    videos = {}
    for batch in batches(ids):
        for v in quota.run("videos.list", yt.videos().list(
                part="snippet,statistics,status,contentDetails", id=",".join(batch))).get("items", []):
            videos[v["id"]] = video_row(v)

    issues = [{"video_id": vid, "title": row["title"], "problems": problems}
              for vid, row in videos.items() if (problems := video_problems(row, now))]
    issues += [{"video_id": vid, "title": None, "problems": ["in uploads but not returned by videos.list"]}
               for vid in ids if vid not in videos]
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "totals": {"views": to_int(stats.get("viewCount")),
                   "subscribers": to_int(stats.get("subscriberCount")),
                   "video_count": to_int(stats.get("videoCount")),
                   "likes": sum(v["likes"] or 0 for v in videos.values()),
                   "comments": sum(v["comments"] or 0 for v in videos.values())},
        "health": {"checked": len(ids), "clean": not issues, "issues": issues,
                   "scheduled": [{"video_id": vid, "title": row["title"], "publish_at": row["publish_at"]}
                                 for vid, row in videos.items() if is_scheduled(row, now)]},
        "videos": videos,
    }


def add_deltas(channel, previous, since):
    """Compare with the same channel in an earlier output file (None: all deltas are null)."""
    prev_totals = previous["totals"] if previous else {}
    prev_videos = previous["videos"] if previous else {}
    channel["deltas"] = {k: minus(channel["totals"][k], prev_totals.get(k)) for k in TOTALS}
    channel["compared_to"] = None
    if previous:
        hours = parse_time(channel["checked_at"]) - parse_time(previous["checked_at"])
        channel["compared_to"] = {"date": previous["date"], "checked_at": previous["checked_at"],
                                  "hours": round(hours.total_seconds() / 3600, 1)}
    for vid, row in channel["videos"].items():
        old = prev_videos.get(vid)
        # Published after the previous check, so its counts then really were zero.
        row["new_since_previous"] = bool(
            previous and not old
            and parse_time(row["published_at"]) > parse_time(previous["checked_at"]))
        if row["new_since_previous"]:
            old = dict.fromkeys(STATS, 0)
        row["deltas"] = {k: minus(row[k], old.get(k)) if old else None for k in STATS}
    recent = [{"video_id": vid, **{k: row[k] for k in ("title", "published_at", *STATS, "deltas")}}
              for vid, row in channel["videos"].items() if parse_time(row["published_at"]) >= since]
    channel["recent_uploads"] = sorted(recent, key=lambda r: r["published_at"], reverse=True)


def top_movers(channels):
    compared = [c for c in channels if c["status"] == "ok" and c["compared_to"]]
    if not compared:
        return {"status": "unavailable", "error": "no previous file to compare with", "videos": []}
    rows = [{"video_id": vid, "title": row["title"], "channel": c["name"], "views": row["views"],
             "views_delta": row["deltas"]["views"], "hours": c["compared_to"]["hours"],
             "new_since_previous": row["new_since_previous"]}
            for c in compared for vid, row in c["videos"].items() if (row["deltas"]["views"] or 0) > 0]
    rows.sort(key=lambda r: r["views_delta"], reverse=True)
    return {"status": "ok", "not_compared": [c["name"] for c in channels if c not in compared],
            "videos": rows[:TOP_MOVERS]}


# --- comments ---------------------------------------------------------------

def fetch_comments(yt, quota, channel_id, warn):
    """All published comments and replies on the channel's videos."""
    comments, reply_threads = [], 0

    def add(comment, video_id, is_reply):
        s = comment["snippet"]
        comments.append({"comment_id": comment["id"], "video_id": video_id,
                         "author": s.get("authorDisplayName"), "text": s.get("textDisplay"),
                         "published_at": s["publishedAt"], "is_reply": is_reply})

    # Every page is read each time: a new reply can sit under an old comment.
    threads = pages(quota, "commentThreads.list", lambda token: yt.commentThreads().list(
        part="snippet,replies", allThreadsRelatedToChannelId=channel_id, order="time",
        textFormat="plainText", maxResults=100, pageToken=token))
    for thread in threads:
        top = thread["snippet"]["topLevelComment"]
        video_id = thread["snippet"].get("videoId")
        add(top, video_id, False)
        replies = thread.get("replies", {}).get("comments", [])
        if thread["snippet"].get("totalReplyCount", 0) > len(replies):  # only a few come inline
            reply_threads += 1
            if reply_threads <= MAX_REPLY_THREADS:
                try:
                    replies = list(pages(quota, "comments.list", lambda token: yt.comments().list(
                        part="snippet", parentId=top["id"], textFormat="plainText",
                        maxResults=100, pageToken=token)))
                except Exception as e:
                    warn(f"replies to {top['id']} incomplete: {describe(e)}")
        for reply in replies:
            add(reply, video_id, True)
    if reply_threads > MAX_REPLY_THREADS:
        warn(f"full replies fetched for {MAX_REPLY_THREADS} of {reply_threads} threads")
    return comments


def select_new(comments, seen, first_run_since):
    """Unseen comments, oldest first. With no history (seen is None), those since the cut-off."""
    if seen is None:
        new = [c for c in comments if parse_time(c["published_at"]) >= first_run_since]
    else:
        new = [c for c in comments if c["comment_id"] not in seen]
    return sorted(new, key=lambda c: c["published_at"])


# --- analytics --------------------------------------------------------------

def fetch_analytics(creds, end):
    """Impressions and CTR per video for the 7 days ending `end`, only if the token allows it."""
    granted = {s.rsplit("/", 1)[-1] for s in (creds.scopes or [])}
    if not granted & ANALYTICS_SCOPES:
        return {"status": "unavailable", "error": "token has no yt-analytics scope"}
    start = end - dt.timedelta(days=6)
    response = build_service("youtubeAnalytics", "v2", creds).reports().query(
        ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
        metrics=f"views,{IMPRESSIONS},{CTR}", dimensions="video", sort="-views",
        maxResults=200).execute(num_retries=2)
    names = [h["name"] for h in response["columnHeaders"]]
    rows = [dict(zip(names, row)) for row in response.get("rows", [])]
    return {"status": "ok", "start": start.isoformat(), "end": end.isoformat(),
            "videos": {r["video"]: {"impressions": r[IMPRESSIONS], "ctr": r[CTR]} for r in rows}}


def pooled_ctr(analytics, ids):
    """Total clicks / total impressions, in the API's own CTR unit; None without impressions."""
    rows = [analytics["videos"][v] for v in ids if v in analytics["videos"]]
    impressions = sum(r["impressions"] for r in rows)
    return sum(r["impressions"] * r["ctr"] for r in rows) / impressions if impressions else None


# --- one channel, end to end ------------------------------------------------

def gather_channel(spec, *, quota, previous, seen, carried, now, as_of, errors):
    """Return (channel record, client or None, fetched comment ids or None).

    `previous` is a callable giving the last good record for a channel id, `seen` the known
    comment ids (None on the first run), `carried` the comments reported earlier the same day.
    """
    source = f"youtube:{spec['name']}"
    record = {"name": spec["name"], "channel_id": spec["channel_id"], "status": "ok"}

    def fail(part, e):
        message = e if isinstance(e, str) else describe(e)
        errors.append({"source": f"{source}:{part}", "error": message})
        return {"status": "unavailable", "error": message}

    yt = creds = fetched_ids = None
    try:
        creds = get_credentials(spec["token"])
        yt = build_service("youtube", "v3", creds)
        record.update(fetch_channel(yt, quota, spec["channel_id"], now))
        add_deltas(record, previous(spec["channel_id"]),
                   as_of - dt.timedelta(days=RECENT_UPLOAD_DAYS))
    except Exception as e:
        record.update(fail("stats", e))

    comments = {"status": "ok", "first_run": seen is None}
    new = []
    if yt is None:
        comments = {"status": "unavailable", "error": record["error"]}
    else:
        try:
            fetched = fetch_comments(yt, quota, spec["channel_id"], lambda m: fail("comments", m))
            new = select_new(fetched, seen, as_of - dt.timedelta(days=FIRST_RUN_COMMENT_DAYS))
            fetched_ids = {c["comment_id"] for c in fetched}
        except Exception as e:
            comments = fail("comments", e)
    titles = record.get("videos", {})
    for c in new:
        c.update(video_title=titles.get(c["video_id"], {}).get("title"), channel=spec["name"])
    known = {c["comment_id"] for c in carried}
    comments["new"] = carried + [c for c in new if c["comment_id"] not in known]
    record["comments"] = comments

    if creds is None:
        record["analytics"] = {"status": "unavailable", "error": record["error"]}
    else:
        try:
            record["analytics"] = fetch_analytics(creds, as_of.date() - dt.timedelta(days=1))
        except Exception as e:
            record["analytics"] = fail("analytics", e)
    return record, yt, fetched_ids
