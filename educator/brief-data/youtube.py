"""Our own channels: totals, deltas, video health, new comments, Analytics and thumbnail reach."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import statistics
from collections import Counter
from zoneinfo import ZoneInfo

RECENT_UPLOAD_DAYS = 14
FIRST_RUN_COMMENT_DAYS = 7
MAX_PAGES = 100           # bound on every paged request
MAX_REPLY_THREADS = 200   # threads whose full reply list is fetched per run
TOP_MOVERS = 5
STATS = ("views", "likes", "comments")
TOTALS = ("views", "subscribers", "video_count", "likes", "comments")
ANALYTICS_SCOPES = {"yt-analytics", "yt-analytics.readonly"}
NO_SCOPE = "token has no yt-analytics scope"
ANALYTICS_METRICS = {"views": "views", "estimatedMinutesWatched": "estimated_minutes_watched",
                     "averageViewPercentage": "average_view_percentage"}
ANALYTICS_BATCH = 200     # videos per query
REACH_REPORTS = ("channel_reach_basic_a1", "channel_reach_combined_a1")  # in order of preference
MAX_REPORTS = 200         # daily reports downloaded per channel and run
MAX_REPORT_FAILURES = 3   # stop downloading after this many
CTR_UNIT = ("video_thumbnail_impressions_ctr exactly as in the CSV, not converted; "
            "whether it is a fraction or a percentage is unverified")
PACIFIC = ZoneInfo("America/Los_Angeles")  # YouTube's reporting days
REPORT_URL_RE = re.compile(r"https://(?:[a-z0-9-]+\.)*(?:googleapis|google|youtube)\.com/")
ENABLE_URL_RE = re.compile(r"""https://console\.(?:developers|cloud)\.google\.com/apis/[^\s"'\\<>]+""")


# --- small helpers ----------------------------------------------------------

def activation_url(e):
    """The page that enables a disabled Google API, if the error names one."""
    text = getattr(e, "content", b"")
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False)  # undoes \u escapes in the URL
    except ValueError:
        pass
    found = ENABLE_URL_RE.search(f"{text} {e}")
    return found[0].rstrip(".,;)") if found else None


def describe(e):
    url = activation_url(e)
    if url:  # the full message is long, and cutting it would lose the URL
        return f"{type(e).__name__}: API disabled in the Google Cloud project; enable it at {url}"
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
    """Runs API requests and counts them.

    The unit estimate is for the Data API; Analytics and Reporting have quotas of their own.
    """

    def __init__(self):
        self.calls = Counter()

    def run(self, method, request, retries=2):
        self.calls[method] += 1
        return request.execute(num_retries=retries)

    def report(self):
        return {"calls": dict(sorted(self.calls.items())),
                "estimated_units": sum(n * (100 if m == "search.list" else 1)
                                       for m, n in self.calls.items()
                                       if not m.startswith(("youtubeAnalytics.", "youtubereporting.")))}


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

def pages(quota, method, make_request, key="items"):
    """Yield the items of every page. Fails past MAX_PAGES instead of returning part of the data."""
    token = None
    for _ in range(MAX_PAGES):
        response = quota.run(method, make_request(token))
        yield from response.get(key, [])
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


def fetch_own_channel(yt, quota, channel_id):
    """The token's own channel. Raises if that is not the expected one."""
    items = quota.run("channels.list", yt.channels().list(
        part="snippet,statistics,contentDetails", mine=True)).get("items", [])
    if not items or items[0]["id"] != channel_id:
        raise RuntimeError(f"unexpected channel: {[i['id'] for i in items]}")
    return items[0]


def fetch_channel(yt, quota, own, now):
    stats = own.get("statistics", {})
    ids = fetch_uploads(yt, quota, own["contentDetails"]["relatedPlaylists"]["uploads"])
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

def has_analytics_scope(creds):
    return bool({s.rsplit("/", 1)[-1] for s in (creds.scopes or [])} & ANALYTICS_SCOPES)


def query_analytics(api, quota, ids, start, end):
    """{video id: metrics} for one window. Videos the API returns no row for are left out."""
    videos = {}
    for batch in batches(ids, ANALYTICS_BATCH):
        response = quota.run("youtubeAnalytics.reports.query", api.reports().query(
            ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
            metrics=",".join(ANALYTICS_METRICS), dimensions="video", sort="-views",
            filters="video==" + ",".join(batch), maxResults=ANALYTICS_BATCH))
        names = [h["name"] for h in response["columnHeaders"]]
        for values in response.get("rows", []):
            row = dict(zip(names, values))
            videos[row["video"]] = {key: row[metric] for metric, key in ANALYTICS_METRICS.items()}
    return videos


def fetch_analytics(creds, quota, videos, end, fail):
    """Per-video metrics for the 7 days ending `end` and since upload. Either window may fail alone."""
    if not has_analytics_scope(creds):
        return {"status": "unavailable", "error": NO_SCOPE}
    api = build_service("youtubeAnalytics", "v2", creds)
    # No views precede an upload, so one start date serves all videos. The extra day covers
    # upload times being UTC while Analytics days are Pacific.
    first = min((parse_time(v["published_at"]).date() for v in videos.values()), default=end)
    result = {"status": "unavailable"}
    for name, start in (("last_7_days", end - dt.timedelta(days=6)),
                        ("since_upload", min(first - dt.timedelta(days=1), end))):
        try:
            window = {"status": "ok", "videos": query_analytics(api, quota, list(videos), start, end)}
            result["status"] = "ok"
        except Exception as e:
            window = fail(e)
            result.setdefault("error", window["error"])
        result[name] = {"start": start.isoformat(), "end": end.isoformat(), **window}
    if result["status"] == "ok":
        result.pop("error", None)  # the failed window carries it
    return result


def pooled_view_percentage(videos, ids):
    """Average view percentage over the ids that have views: weighted by views, and the median video."""
    rows = [videos[v] for v in ids if v in videos and videos[v]["views"]]
    if not rows:
        return None
    views = sum(r["views"] for r in rows)
    return {"weighted": sum(r["views"] * r["average_view_percentage"] for r in rows) / views,
            "median": statistics.median(r["average_view_percentage"] for r in rows),
            "views": views, "videos": len(rows)}


# --- impressions and CTR (Reporting API) ------------------------------------

def reach_job(api, quota):
    """The channel's reach report job. Created only if there is none; never deleted."""
    usable = {t["id"] for t in pages(quota, "youtubereporting.reportTypes.list",
                                     lambda token: api.reportTypes().list(pageToken=token),
                                     key="reportTypes") if not t.get("deprecateTime")}
    others = sorted(t for t in usable if t.startswith("channel_reach_"))
    type_id = next((t for t in (*REACH_REPORTS, *others) if t in usable), None)
    if type_id is None:
        raise RuntimeError("no channel reach report type is available")
    jobs = list(pages(quota, "youtubereporting.jobs.list",
                      lambda token: api.jobs().list(pageToken=token), key="jobs"))
    job = next((j for j in jobs if j["reportTypeId"] == type_id), None)
    created = job is None
    if created:
        # Not retried: a retry after a lost response could create a second job.
        job = quota.run("youtubereporting.jobs.create", api.jobs().create(
            body={"reportTypeId": type_id, "name": f"brief-data {type_id}"}), retries=0)
    return {"id": job["id"], "report_type": type_id, "created_at": job.get("createTime"),
            "created_this_run": created}


def newest_reports(reports):
    """{Pacific day: report}, oldest first. A backfill replaces the earlier report for its day."""
    newest = {}
    for r in reports:
        day = parse_time(r["startTime"][:19] + "Z").astimezone(PACIFIC).date().isoformat()
        if day not in newest or r["createTime"].rstrip("Z") > newest[day]["createTime"].rstrip("Z"):
            newest[day] = r
    return dict(sorted(newest.items()))


def authorized_session(creds):
    from google.auth.transport.requests import AuthorizedSession
    return AuthorizedSession(creds)


def download_report(session, quota, url):
    if not REPORT_URL_RE.match(url):  # the request carries our token
        raise ValueError("report download URL is not a Google HTTPS address")
    quota.calls["youtubereporting.media.download"] += 1
    response = session.get(url, timeout=60, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f"report download failed: HTTP {response.status_code}")
    return response.content.decode("utf-8-sig")


def parse_reach(text):
    """[(video id, impressions, CTR as in the file)] from a reach report."""
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        impressions = int(row["video_thumbnail_impressions"] or 0)
        if impressions:  # without impressions there is no CTR
            rows.append((row["video_id"], impressions, float(row["video_thumbnail_impressions_ctr"])))
    return rows


def reach_window(daily, days):
    """Impressions and impression-weighted CTR per video over the given days."""
    totals = {}
    for day in days:
        for vid, impressions, ctr in daily[day]:
            total = totals.setdefault(vid, [0, 0.0])
            total[0] += impressions
            total[1] += impressions * ctr
    return {"start": days[0] if days else None, "end": days[-1] if days else None, "days": days,
            "videos": {vid: {"impressions": n, "ctr": weighted / n}
                       for vid, (n, weighted) in totals.items()}}


def fetch_reporting(creds, quota, fail, thumbnails_changed=None):
    """Impressions and CTR per video. Creates the report job if needed, so verify the channel first."""
    if not has_analytics_scope(creds):
        return {"status": "unavailable", "error": NO_SCOPE}
    job = None
    try:
        api = build_service("youtubereporting", "v1", creds)
        job = reach_job(api, quota)
        reports = {} if job["created_this_run"] else newest_reports(pages(
            quota, "youtubereporting.jobs.reports.list",
            lambda token: api.jobs().reports().list(jobId=job["id"], pageToken=token), key="reports"))
        if not reports:
            return {"status": "pending", "note": f"job created {(job['created_at'] or 'unknown')[:10]}",
                    "job": job}
        session = authorized_session(creds)
    except Exception as e:
        url = activation_url(e)
        return {**fail(e), **({"enable_url": url} if url else {}), "job": job}

    daily, used, failures, error = {}, [], 0, None
    wanted = list(reversed(list(reports.items())))[:MAX_REPORTS]  # newest first, in case downloads break off
    for day, report in wanted:
        try:
            daily[day] = parse_reach(download_report(session, quota, report["downloadUrl"]))
            used.append({"day": day, "id": report["id"], "created_at": report["createTime"]})
        except Exception as e:
            error = fail(f"report for {day}: {describe(e)}")["error"]
            failures += 1
            if failures == MAX_REPORT_FAILURES:
                break
    missing = sorted(day for day, _ in wanted if day not in daily)
    if not daily:
        return {"status": "unavailable", "error": error, "job": job, "missing_days": missing}
    days = sorted(daily)
    result = {"status": "ok", "job": job, "ctr_unit": CTR_UNIT, "reports": used, "missing_days": missing,
              "last_7_days": reach_window(daily, days[-7:]), "all_available": reach_window(daily, days)}
    if thumbnails_changed:
        result["since_thumbnail_change"] = reach_window(
            daily, [d for d in days if d >= thumbnails_changed.isoformat()])
    return result


def pooled_ctr(videos, ids):
    """Impression-weighted CTR over the ids, in the report's own unit; None without impressions."""
    rows = [videos[v] for v in ids if v in videos]
    impressions = sum(r["impressions"] for r in rows)
    if not impressions:
        return None
    return {"ctr": sum(r["impressions"] * r["ctr"] for r in rows) / impressions,
            "impressions": impressions, "videos": len(rows)}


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

    yt = creds = own = fetched_ids = None
    try:
        creds = get_credentials(spec["token"])
        yt = build_service("youtube", "v3", creds)
        own = fetch_own_channel(yt, quota, spec["channel_id"])
        record.update(fetch_channel(yt, quota, own, now))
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

    if "videos" not in record:  # the queries need the video ids
        record["analytics"] = {"status": "unavailable", "error": record["error"]}
    else:
        try:
            record["analytics"] = fetch_analytics(
                creds, quota, record["videos"], as_of.date() - dt.timedelta(days=1),
                lambda e: fail("analytics", e))
        except Exception as e:
            record["analytics"] = fail("analytics", e)

    if own is None:  # never create a report job on an unverified channel
        record["reporting"] = {"status": "unavailable", "error": record["error"]}
    else:
        try:
            record["reporting"] = fetch_reporting(creds, quota, lambda e: fail("reporting", e),
                                                  spec.get("thumbnails_changed"))
        except Exception as e:
            record["reporting"] = fail("reporting", e)
    return record, yt, fetched_ids
