#!/usr/bin/env python3
"""Hourly metrics collector for smurf: Meta (Facebook + Instagram), YouTube and websites.

Writes latest.json, history.sqlite, www/index.html (the dashboard page) and www/latest.json
(what the open page polls) under the output directory (default ~/metrics). Every source is isolated: a failing source or brand is recorded
with its error and the others still run. Never prints tokens or keys.

  metrics-collect [--config ~/.config/metrics/config.json]

Exit code 0 when the outputs were written (even if some sources failed), 1 when the
outputs could not be written, 2 when the config file is unreadable.
"""
import argparse
import copy
import fcntl
import gzip
import html
import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PRAGUE = ZoneInfo("Europe/Prague")
UTC = timezone.utc
DEFAULT_CONFIG_PATH = "~/.config/metrics/config.json"
TIMEOUT = 20                # seconds per HTTP request
RUN_BUDGET = 8 * 60         # seconds; no new HTTP request is started after this (unit timeout is 10 min).
                            # Each brand and YouTube gets an equal share of what is left (Fetcher.share).
WINDOW_DAYS = 30            # posts/media look-back
MAX_PAGES = 10              # pagination cap per list
HISTORY_DAYS = 90
STALE_EXPORT = timedelta(hours=2)
COMMENTS_IN_LATEST = 300
TOP_N = 10
WINDOWS = ("last_hour", "today", "last_24h", "last_7d")
FUNNEL_SITE = "sealedbox"
NO_VISITORS = "visitors and referrers are unavailable: the access log records no IP, referrer or user agent"

DEFAULT_CONFIG = {
    "output_dir": "~/metrics",
    "meta": {
        "secrets_file": "~/.config/metrics/meta.json",
        "api_base": "https://graph.facebook.com/v27.0",
        "brands": [
            {"key": "sealedbox", "label": "sealedbox.cz"},
            {"key": "dailylethal", "label": "DailyLethal"},
        ],
    },
    "youtube": {
        "api_key_file": "~/.config/metrics/youtube_api_key",
        "api_base": "https://www.googleapis.com/youtube/v3",
        "recent_videos": 15,
        "channels": [
            {"name": "Built From Zero Labs", "id": "UCUXWgseUFjJD3auuf9TGrIw"},
            {"name": "Hecho Desde Cero Labs", "handle": "@hechodesdecerolabs", "id": "UCG5WkoLUH0ev1TVOPsoJJaQ"},
            {"name": "DailyLethal", "handle": "@dailylethal"},
        ],
    },
    "websites": {
        "stats_db": "/var/lib/sealedbox-stats/stats.sqlite",
        "export_command": ["sudo", "-n", "/usr/local/sbin/sealedbox-stats-export"],
        "sites": [
            {"key": "sealedbox", "label": "sealedbox.cz"},
            {"key": "zerooverhead", "label": "zerooverhead.dev"},
        ],
        "nginx_logs": [
            {"key": "dailylethal", "label": "dailylethal.com",
             "access_log": "/var/log/nginx/dailylethal/access.log", "page_exclude_prefixes": ["/api/"]},
        ],
    },
}

FB_POST_FIELDS = ("id,created_time,message,story,permalink_url,shares,reactions.summary(total_count).limit(0),"
                  "comments.summary(total_count).limit(0).filter(stream)")
FB_POST_METRICS = {"post_media_view": "views", "post_total_media_view_unique": "reach", "post_clicks": "clicks"}
FB_PAGE_METRICS = ("page_media_view", "page_post_engagements", "page_follows", "page_views_total", "page_video_views")
IG_MEDIA_FIELDS = "id,caption,media_type,media_product_type,permalink,timestamp,like_count,comments_count"
IG_MEDIA_METRICS = ("reach", "views", "likes", "comments", "shares", "saved", "total_interactions")
IG_ACCOUNT_METRICS = ("reach", "views", "profile_views", "accounts_engaged", "total_interactions")
INSIGHT_PERIODS = ("lifetime", "total_over_range", "days_28", "month", "week", "day")  # longest first
RATE_LIMIT_CODES = (4, 17, 32, 613)
FATAL_CODES = RATE_LIMIT_CODES + (190,)  # 190 = token invalid or expired; a brand stops asking after one of these

# ---------------------------------------------------------------- helpers

SECRETS = set()  # every token/key read in this run; scrub() removes them from any text
_SECRET_PARAM = re.compile(r"(?i)\b(access_token|key|appsecret_proof|client_secret)=[^&\s\"']+")


def scrub(text):
    text = str(text)
    for secret in sorted(SECRETS, key=len, reverse=True):
        text = text.replace(secret, "<redacted>")
    return _SECRET_PARAM.sub(r"\1=<redacted>", text)


class ApiError(Exception):
    """Carries a short, secret-free reason."""

    def __init__(self, message, status=None, code=None, permission=False, fatal=False):
        super().__init__(message)
        # fatal: asking again in this run is pointless (bad token, rate limit, time budget used up)
        self.status, self.code, self.permission, self.fatal = status, code, permission, fatal


def parse_time(text):
    """ISO time (Z, +00:00 or Meta's +0000; no zone means UTC) as an aware UTC datetime, else None."""
    if not text:
        return None
    text = str(text).strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def iso_z(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def prague_text(moment):
    return moment.astimezone(PRAGUE).strftime("%Y-%m-%d %H:%M %Z")


def short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def expand(path):
    return os.path.expanduser(str(path))


def add(items, text):
    if text not in items:
        items.append(text)


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def sum_known(items, key):
    """Sum of the readable values, or None when none was readable."""
    values = [item[key] for item in items if number(item.get(key)) is not None]
    return sum(values) if values else None


def top(counter, limit=TOP_N):
    return dict(sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit])


def source(errors, notes, has_data=True, disabled=False):
    status = "disabled" if disabled else "ok" if not errors else "partial" if has_data else "error"
    return {"status": status, "errors": errors, "notes": notes}


def write_atomic(path, text):
    """Temp file + rename. Keeps the mode of an existing file, otherwise owner-only."""
    handle, temp = tempfile.mkstemp(prefix=".tmp.", dir=os.path.dirname(os.path.abspath(path)))
    try:
        os.chmod(temp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def load_config(path):
    """Built-in defaults, with each top-level section overridden key by key from the file (if any)."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(expand(path), encoding="utf-8") as handle:
            loaded = json.load(handle)
    except FileNotFoundError:
        return config
    if not isinstance(loaded, dict):
        raise ValueError("config must be a JSON object")
    for key, value in loaded.items():
        if isinstance(config.get(key), dict) and isinstance(value, dict):
            config[key].update(value)
        else:
            config[key] = value
    return config

# ---------------------------------------------------------------- HTTP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never forward auth headers to another URL
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_transport(url, headers):
    """(status, body text) for any HTTP answer; ApiError for network failures."""
    request = urllib.request.Request(url, headers={"User-Agent": "metrics-collect", **headers})
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        try:
            body = error.read()
        except (http.client.HTTPException, OSError):
            body = b""  # the status alone still tells the caller what happened
        finally:
            error.close()
        return error.code, body.decode("utf-8", "replace")
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", None) or str(error) or type(error).__name__
        raise ApiError(scrub(f"network error: {reason}")) from None


class Fetcher:
    """JSON GETs through `transport`, refusing new requests once the current deadline has passed."""

    def __init__(self, transport=http_transport, deadline=None):
        self.transport, self.run_deadline, self.deadline, self.requests = transport, deadline, deadline, 0

    def share(self, sources_left):
        """Give the next source an equal share of the time left in the run, so that a slow
        source cannot starve the ones after it. Time a source does not use stays available."""
        if self.run_deadline is not None:
            now = time.monotonic()
            self.deadline = now + max(0.0, self.run_deadline - now) / max(1, sources_left)

    def get(self, url, headers):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise ApiError("run time budget exhausted", fatal=True)
        self.requests += 1
        status, body = self.transport(url, headers)
        try:
            return status, json.loads(body)
        except ValueError:
            return status, None

# ---------------------------------------------------------------- Meta Graph API


class Graph:
    def __init__(self, fetcher, token, base):
        self.fetcher, self.token, self.base = fetcher, token, base.rstrip("/")
        self.rejected = set()  # (kind, metric) pairs Meta called invalid; not asked again this run
        self.fatal = None      # first bad-token or rate-limit error; every later call fails with it at once

    def _error(self, status, data):
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            return ApiError(f"HTTP {status}", status)
        message, code = str(error.get("message", "")), error.get("code")
        names = list(dict.fromkeys(re.findall(r"\b((?:pages|instagram|business|ads)_[a-z_]+|read_insights)\b", message)))
        permission = bool(names) or status == 403 or code == 10 or (isinstance(code, int) and 200 <= code < 300)
        if names:
            text = "needs " + " or ".join(names) + " permission"
        elif code == 190:
            text = "access token invalid or expired"
        elif code in RATE_LIMIT_CODES:
            text = "rate limited by Meta"
        else:  # scrub before shortening: a cut-off token would no longer match
            text = f"HTTP {status} (#{code}) {' '.join(scrub(message).split())[:90]}"
        return ApiError(text, status, code, permission, fatal=code in FATAL_CODES)

    def get_url(self, url):
        if self.fatal:
            raise ApiError(str(self.fatal), self.fatal.status, self.fatal.code, self.fatal.permission, fatal=True)
        status, data = self.fetcher.get(url, {"Authorization": f"Bearer {self.token}"})
        if status != 200:
            error = self._error(status, data)
            if error.fatal:
                self.fatal = error
            raise error
        if not isinstance(data, dict):
            raise ApiError("unreadable response", status)
        return data

    def get(self, path, **params):
        return self.get_url(f"{self.base}/{path.lstrip('/')}?{urllib.parse.urlencode(params)}")

    def _next_url(self, url):
        """A paging URL on our own API host with any access_token parameter removed, else None."""
        parts, own = urllib.parse.urlsplit(url), urllib.parse.urlsplit(self.base)
        if (parts.scheme, parts.netloc) != (own.scheme, own.netloc):
            return None
        query = [(key, value) for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                 if key != "access_token"]
        return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))

    def get_list(self, path, keep=None, max_pages=MAX_PAGES, **params):
        """Items of a paged edge, stopping at the first item `keep` rejects or after max_pages."""
        items = []
        page = self.get(path, **params)
        for index in range(max_pages):
            for item in page.get("data") or []:
                if keep and not keep(item):
                    return items
                items.append(item)
            next_url = self._next_url((page.get("paging") or {}).get("next") or "")
            if not next_url or index == max_pages - 1:
                break
            page = self.get_url(next_url)
        return items


def insight_values(payload, period="lifetime"):
    """{metric: number or None} from an insights answer (total_value, or the latest of values).

    Meta can return one metric several times, once per period (a post's reach comes as "lifetime" and
    as "day"). The entry whose period is `period` is used; without one, the longest known period
    (INSIGHT_PERIODS order), and among equals the first entry returned.
    """
    def rank(item):
        name = item.get("period")
        return 0 if name == period else 1 + (INSIGHT_PERIODS.index(name) if name in INSIGHT_PERIODS
                                             else len(INSIGHT_PERIODS))

    chosen = {}
    for item in payload.get("data") or []:
        name = item.get("name")
        if name not in chosen or rank(item) < rank(chosen[name]):
            chosen[name] = item
    out = {}
    for name, item in chosen.items():
        value = (item.get("total_value") or {}).get("value")
        if value is None and item.get("values"):
            value = item["values"][-1].get("value")
        out[name] = number(value)
    return out


def fetch_insights(graph, object_id, metrics, kind, errors, notes, **params):
    """{metric: number or None}. One call for all metrics; when Meta rejects the set (#100),
    each metric is asked on its own and the invalid ones are noted and skipped for this `kind`.
    Of several periods in the answer the requested `period` counts, lifetime when none is requested."""
    result = dict.fromkeys(metrics)
    wanted = [metric for metric in metrics if (kind, metric) not in graph.rejected]

    def ask(names):
        values = insight_values(graph.get(f"{object_id}/insights", metric=",".join(names), **params),
                                params.get("period", "lifetime"))
        result.update({name: value for name, value in values.items() if name in result})

    if not wanted:
        return result
    try:
        ask(wanted)
        return result
    except ApiError as error:
        if error.code != 100:
            add(errors, f"{kind} insights: {error}")
            return result
    for metric in wanted:
        try:
            ask([metric])
        except ApiError as error:
            if error.code == 100:
                graph.rejected.add((kind, metric))
                add(notes, f"{kind} insights: {metric} not available")
            else:
                add(errors, f"{kind} insights: {error}")
    return result


def summary_count(node, key):
    try:
        return int(node[key]["summary"]["total_count"])
    except (KeyError, TypeError, ValueError):
        return None


def collect_facebook(graph, page_id, since, errors, notes, comments):
    fb = {"page_id": page_id, "followers": None, "fans": None, "insights_day": {}, "posts": None, "totals": {},
          "comments_scanned": False}
    try:
        page = graph.get(page_id, fields="followers_count,fan_count")
        fb["followers"], fb["fans"] = number(page.get("followers_count")), number(page.get("fan_count"))
    except ApiError as error:
        add(errors, f"facebook page: {error}")
    fb["insights_day"] = fetch_insights(graph, page_id, FB_PAGE_METRICS, "facebook page", errors, notes, period="day")
    try:
        raw = graph.get_list(f"{page_id}/published_posts", fields=FB_POST_FIELDS, limit=50,
                             keep=lambda item: (parse_time(item.get("created_time")) or since) >= since)
    except ApiError as error:
        add(errors, f"facebook posts: {error}")
        return fb
    fb["posts"] = []
    comments_readable = scan_complete = True
    for item in raw:
        post = {
            "id": item.get("id"), "created_time": item.get("created_time"),
            "text": short(item.get("message") or item.get("story"), 300), "permalink": item.get("permalink_url"),
            "reactions": summary_count(item, "reactions"), "comments": summary_count(item, "comments"),
            # Meta often leaves `shares` out; that is "unknown", not 0.
            "shares": to_int((item["shares"] or {}).get("count", 0)) if "shares" in item else None,
        }
        insights = fetch_insights(graph, post["id"], tuple(FB_POST_METRICS), "facebook post", errors, notes,
                                  period="lifetime")
        post.update({FB_POST_METRICS[name]: value for name, value in insights.items()})
        fb["posts"].append(post)
        if post["comments"] and comments_readable:
            try:
                for entry in graph.get_list(f"{post['id']}/comments", fields="id,from,message,created_time,parent",
                                            filter="stream", limit=100):
                    comments.append({
                        "id": entry.get("id"), "network": "facebook", "object_id": post["id"],
                        "parent": (entry.get("parent") or {}).get("id"), "author": (entry.get("from") or {}).get("name"),
                        "text": short(entry.get("message"), 500), "created_time": entry.get("created_time"),
                    })
            except ApiError as error:
                scan_complete = False
                comments_readable = not (error.permission or error.fatal)  # otherwise only this post is skipped
                add(errors, f"facebook comments: {error}")
    # True when the comments of every listed post were readable, even if there are none yet.
    fb["comments_scanned"] = scan_complete
    fb["totals"] = {"posts": len(fb["posts"]), **{key: sum_known(fb["posts"], key)
                                                  for key in ("reactions", "comments", "shares", "views", "reach", "clicks")}}
    return fb


def collect_instagram(graph, ig_id, since, errors, notes, comments):
    ig = {"ig_id": ig_id, "username": None, "followers": None, "media_count": None, "insights_day": {},
          "media": None, "totals": {}, "comments_scanned": False}
    try:
        account = graph.get(ig_id, fields="username,followers_count,media_count")
        ig.update(username=account.get("username"), followers=number(account.get("followers_count")),
                  media_count=number(account.get("media_count")))
    except ApiError as error:
        add(errors, f"instagram account: {error}")
    ig["insights_day"] = fetch_insights(graph, ig_id, IG_ACCOUNT_METRICS, "instagram account", errors, notes,
                                        period="day", metric_type="total_value")
    try:
        raw = graph.get_list(f"{ig_id}/media", fields=IG_MEDIA_FIELDS, limit=50,
                             keep=lambda item: (parse_time(item.get("timestamp")) or since) >= since)
    except ApiError as error:
        add(errors, f"instagram media: {error}")
        return ig
    ig["media"] = []
    comments_readable = scan_complete = True
    for item in raw:
        media = {
            "id": item.get("id"), "timestamp": item.get("timestamp"), "text": short(item.get("caption"), 300),
            "media_type": item.get("media_type"), "media_product_type": item.get("media_product_type"),
            "permalink": item.get("permalink"), "likes": number(item.get("like_count")),
            "comments": number(item.get("comments_count")),
        }
        # Metrics differ by product type and by media type, so a rejection is remembered for the pair.
        kind = " ".join(["instagram"] + ([str(part).lower() for part in (media["media_product_type"], media["media_type"])
                                          if part] or ["media"]))
        insights = fetch_insights(graph, media["id"], IG_MEDIA_METRICS, kind, errors, notes)
        media.update({name: insights[name] for name in ("reach", "views", "shares", "saved", "total_interactions")})
        ig["media"].append(media)
        if media["comments"] and comments_readable:
            try:
                for entry in graph.get_list(f"{media['id']}/comments", limit=100,
                                            fields="id,text,username,timestamp,replies{id,text,username,timestamp}"):
                    for reply, parent in [(entry, None)] + [(reply, entry.get("id"))
                                                           for reply in (entry.get("replies") or {}).get("data") or []]:
                        comments.append({
                            "id": reply.get("id"), "network": "instagram", "object_id": media["id"], "parent": parent,
                            "author": reply.get("username"), "text": short(reply.get("text"), 500),
                            "created_time": reply.get("timestamp"),
                        })
            except ApiError as error:
                scan_complete = False
                comments_readable = not (error.permission or error.fatal)  # otherwise only this media is skipped
                add(errors, f"instagram comments: {error}")
    ig["comments_scanned"] = scan_complete
    ig["totals"] = {"media": len(ig["media"]), **{key: sum_known(ig["media"], key)
                                                  for key in ("likes", "comments", "views", "reach", "shares", "saved")}}
    return ig


def collect_messages(graph, page_id, platform, errors, notes):
    """Conversation counts. A missing permission is "unavailable" (a note), not an error."""
    label = platform or "facebook"
    params = {"fields": "id,updated_time,unread_count,message_count", "limit": 100}
    if platform:
        params["platform"] = platform
    try:
        items = graph.get_list(f"{page_id}/conversations", max_pages=3, **params)
    except ApiError as error:
        add(notes if error.permission else errors, f"{label} messages unavailable: {error}")
        return {"available": False, "reason": str(error)}
    return {
        "available": True, "conversations": len(items),
        "unread": sum(to_int(item.get("unread_count")) or 0 for item in items),
        "messages": sum(to_int(item.get("message_count")) or 0 for item in items),
        "updated_time": max((item.get("updated_time") or "" for item in items), default="") or None,
    }


def collect_brand(brand, secrets, api_base, fetcher, now, comments):
    """(data, source status) for one brand; data is None when nothing could be read.
    Found comments are appended to `comments`."""
    errors, notes = [], []
    token = str((secrets or {}).get("access_token") or "")
    if not token:
        return None, source(["no page token for this brand in the secrets file"], notes, has_data=False)
    SECRETS.add(token)
    graph = Graph(fetcher, token, api_base)
    since = now - timedelta(days=WINDOW_DAYS)
    page_id, ig_id = str(secrets.get("page_id") or ""), str(secrets.get("ig_id") or "")
    data = {"label": brand.get("label") or brand["key"], "facebook": None, "instagram": None, "messages": {}}
    found = []
    try:
        if page_id:
            data["facebook"] = collect_facebook(graph, page_id, since, errors, notes, found)
            data["messages"]["facebook"] = collect_messages(graph, page_id, None, errors, notes)
            if ig_id:
                data["messages"]["instagram"] = collect_messages(graph, page_id, "instagram", errors, notes)
        else:
            add(errors, "no page_id for this brand in the secrets file")
        if ig_id:
            data["instagram"] = collect_instagram(graph, ig_id, since, errors, notes, found)
        else:
            add(errors, "no ig_id for this brand in the secrets file")
    finally:
        for comment in found:
            comment["brand"] = brand["key"]
        comments.extend(comment for comment in found if comment["id"])
    sections = [section for section in (data["facebook"], data["instagram"]) if section]
    # A list that was read counts as data even when it is empty (its totals go into the counters).
    has_data = any(section["followers"] is not None or section.get("posts") is not None or section.get("media") is not None
                   for section in sections)
    return (data if has_data else None), source(errors, notes, has_data)


def load_meta_secrets(path):
    """({brand: {...}}, problem text or None, notes)."""
    path = expand(path)
    try:
        with open(path, encoding="utf-8") as handle:
            pages = json.load(handle)["pages"]
        if not isinstance(pages, dict):
            raise ValueError
    except FileNotFoundError:
        return {}, f"secrets file not found: {path}", []
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {}, f"cannot read secrets file {path} ({type(error).__name__})", []
    notes = []
    if os.stat(path).st_mode & 0o077:
        notes.append(f"{path} is readable by other users; run chmod 600 on it")
    return pages, None, notes

# ---------------------------------------------------------------- YouTube


class YouTube:
    def __init__(self, fetcher, key, base):
        self.fetcher, self.key, self.base = fetcher, key, base.rstrip("/")

    def get(self, resource, **params):
        url = f"{self.base}/{resource}?{urllib.parse.urlencode(params)}"
        status, data = self.fetcher.get(url, {"X-Goog-Api-Key": self.key})
        if status != 200:
            error = data.get("error") if isinstance(data, dict) else None
            if not isinstance(error, dict):
                raise ApiError(f"HTTP {status}", status)
            details = error.get("errors")
            reason = details[0].get("reason") if isinstance(details, list) and details and isinstance(details[0], dict) else None
            message = " ".join(scrub(error.get("message", "")).split())[:90]  # scrub before shortening
            raise ApiError(f"HTTP {status} ({scrub(reason)}) {message}", status, reason)
        if not isinstance(data, dict):
            raise ApiError("unreadable response", status)
        return data


def fetch_videos(youtube, channel_id, limit):
    listing = youtube.get("playlistItems", part="contentDetails", playlistId="UU" + channel_id[2:],
                          maxResults=max(1, min(int(limit), 50)))
    ids = [item["contentDetails"]["videoId"] for item in listing.get("items") or []
           if (item.get("contentDetails") or {}).get("videoId")]
    if not ids:
        return []
    videos = []
    for item in youtube.get("videos", part="snippet,statistics", id=",".join(ids), maxResults=50).get("items") or []:
        snippet, stats = item.get("snippet") or {}, item.get("statistics") or {}
        videos.append({
            "id": item.get("id"), "title": short(snippet.get("title"), 200), "published_at": snippet.get("publishedAt"),
            "views": to_int(stats.get("viewCount")), "likes": to_int(stats.get("likeCount")),
            "comments": to_int(stats.get("commentCount")),
        })
    return sorted(videos, key=lambda video: video["published_at"] or "", reverse=True)


def collect_youtube(config, fetcher, store):
    errors, notes = [], []
    try:
        with open(expand(config["api_key_file"]), encoding="utf-8") as handle:
            key = handle.read().strip()
    except FileNotFoundError:
        return None, source(errors, ["disabled (no API key)"], disabled=True)
    except OSError as error:
        return None, source([f"cannot read the API key file ({type(error).__name__})"], notes, has_data=False)
    if not key:
        return None, source(["the API key file is empty"], notes, has_data=False)
    SECRETS.add(key)
    youtube = YouTube(fetcher, key, config["api_base"])

    channels = []
    for entry in config["channels"]:
        handle = entry.get("handle")
        channel = {"name": entry.get("name") or handle or entry.get("id"), "handle": handle, "id": entry.get("id"),
                   "subscribers": None, "subscribers_hidden": False, "views": None, "video_count": None, "videos": []}
        channels.append(channel)
        if channel["id"] or not handle:
            continue
        state_key = f"youtube_channel_id:{handle}"
        channel["id"] = store.get_state(state_key)
        if channel["id"]:
            continue
        try:
            items = youtube.get("channels", part="id", forHandle=handle).get("items") or []
        except ApiError as error:
            add(errors, f"{channel['name']}: {error}")
            continue
        if not items or not items[0].get("id"):
            add(errors, f"{channel['name']}: no channel found for {handle}")
            continue
        channel["id"] = items[0]["id"]
        store.set_state(state_key, channel["id"])

    found = {}
    ids = [channel["id"] for channel in channels if channel["id"]]
    if ids:
        try:
            listing = youtube.get("channels", part="snippet,statistics", id=",".join(ids), maxResults=50)
            found = {item.get("id"): item for item in listing.get("items") or []}
        except ApiError as error:
            add(errors, f"channels: {error}")
            ids = []
    for channel in channels:
        item = found.get(channel["id"])
        if not item:
            if channel["id"] in ids:
                add(errors, f"{channel['name']}: channel {channel['id']} was not returned")
            continue
        stats = item.get("statistics") or {}
        hidden = bool(stats.get("hiddenSubscriberCount"))
        channel.update(subscribers=None if hidden else to_int(stats.get("subscriberCount")), subscribers_hidden=hidden,
                       views=to_int(stats.get("viewCount")), video_count=to_int(stats.get("videoCount")))
        try:
            channel["videos"] = fetch_videos(youtube, channel["id"], config.get("recent_videos", 15))
        except ApiError as error:
            if not (error.status == 404 and not channel["video_count"]):  # no uploads playlist yet
                add(errors, f"{channel['name']} videos: {error}")
    return ({"channels": channels} if found else None), source(errors, notes, has_data=bool(found))

# ---------------------------------------------------------------- websites


def window_starts(now):
    midnight = now.astimezone(PRAGUE).replace(hour=0, minute=0, second=0, microsecond=0)
    return {"last_hour": now - timedelta(hours=1), "today": midnight.astimezone(UTC),
            "last_24h": now - timedelta(hours=24), "last_7d": now - timedelta(days=7)}


def summarize_site(events, site, alerts):
    """Numbers for one site over event rows already limited to the window (same definitions
    as sealedbox-stats-report)."""
    rows = [event for event in events if event["site"] == site]
    by_event = lambda name: [event for event in rows if event["event"] == name]
    pageviews = by_event("pageview")
    out = {
        "visitors": len({event["visitor_hash"] for event in pageviews}),
        "pageviews": len(pageviews),
        "not_found": len(by_event("not_found")),
        "js_errors": len(by_event("js_error")),
        "referrers": top(Counter((event["referrer"] or "").strip() or "direct" for event in pageviews)),
        "top_pages": top(Counter(event["path"] or "?" for event in pageviews)),
    }
    if site == FUNNEL_SITE:
        qty = lambda event: event["qty"] if isinstance(event["qty"], int) and event["qty"] > 0 else 1
        carts = by_event("add_to_cart")
        # stock_alerts rows are the record and restock_alert events their analytics echo:
        # take the larger of the two per product.
        alert_events = Counter(event["product_id"] or "?" for event in by_event("restock_alert"))
        alert_rows = Counter(alert["product_id"] or "?" for alert in alerts)
        out.update(
            product_views=len(by_event("product_view")),
            add_to_cart_actions=len(carts),
            add_to_cart_units=sum(qty(event) for event in carts),
            checkout_starts=len(by_event("checkout_start")),
            orders=len({(event["ts"], event["visitor_hash"]) for event in by_event("order_placed")}),
            restock_signups=sum(max(alert_events[pid], alert_rows[pid]) for pid in set(alert_events) | set(alert_rows)),
        )
    return out


def refresh_export(command):
    """None on success (or when disabled), else a short reason."""
    if not command:
        return None
    try:
        result = subprocess.run(command, capture_output=True, timeout=60)
        return None if result.returncode == 0 else f"exit {result.returncode}"
    except (OSError, subprocess.SubprocessError) as error:
        return type(error).__name__


def collect_sites(config, now):
    """{site key: (data, source status)} from the exported analytics copy, opened read-only."""
    sites = config["sites"]
    fail = lambda reason: {site["key"]: (None, source([reason], [], has_data=False)) for site in sites}
    db_path = expand(config["stats_db"])
    if any((resolve(db_path) + "/").startswith("/var/lib/sealedbox/") for resolve in (os.path.abspath, os.path.realpath)):
        return fail("refusing to open the live shop database; use the exported copy")
    refresh_error = refresh_export(config.get("export_command"))
    if not os.path.exists(db_path):
        return fail(f"stats database not found: {db_path}")
    starts = window_starts(now)
    oldest = min(starts.values())
    try:
        connection = sqlite3.connect("file:" + urllib.parse.quote(db_path) + "?mode=ro", uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            events = [dict(row) for row in connection.execute(
                "SELECT site, ts, visitor_hash, event, path, product_id, referrer, qty FROM analytics_events"
                " WHERE ts >= ? ORDER BY ts, id", (oldest.strftime("%Y-%m-%dT%H:%M:%S"),))]
            alerts = [dict(row) for row in connection.execute("SELECT product_id, created_at FROM stock_alerts")]
            meta = connection.execute("SELECT exported_at FROM export_meta ORDER BY exported_at DESC LIMIT 1").fetchone()
        finally:
            connection.close()
    except sqlite3.Error as error:
        return fail(f"cannot read the stats database ({type(error).__name__}: {error})")

    for row in events:
        row["when"] = parse_time(row["ts"])
    for row in alerts:
        row["when"] = parse_time(row["created_at"])
    exported_at = parse_time(meta["exported_at"]) if meta else None
    age = now - exported_at if exported_at else None
    export = {"exported_at": iso_z(exported_at) if exported_at else None,
              "age_minutes": round(age.total_seconds() / 60) if age is not None else None,
              "stale": age is None or age > STALE_EXPORT, "refresh_error": refresh_error}
    notes = []
    if refresh_error:
        notes.append(f"export refresh failed ({refresh_error}); using the existing copy")
    if export["stale"]:
        notes.append(f"export is {export['age_minutes']} min old; numbers may be out of date" if exported_at
                     else "no export timestamp found; numbers may be out of date")

    out = {}
    for site in sites:
        windows = {}
        for name in WINDOWS:
            in_window = lambda row: row["when"] is not None and starts[name] <= row["when"] <= now
            windows[name] = summarize_site([row for row in events if in_window(row)], site["key"],
                                           [row for row in alerts if in_window(row)])
        data = {"kind": "analytics", "label": site.get("label") or site["key"], "export": export, "windows": windows}
        out[site["key"]] = (data, source([], list(notes)))
    return out


LOG_LINE = re.compile(r'^\[([^\]]+)\] "([^"]*)" (\d{3}) ')


def collect_nginx(entry, now):
    """(data, source status) from a privacy-limited nginx access log and its rotated files."""
    errors, notes = [], [NO_VISITORS]
    log_path = expand(entry["access_log"])
    directory, base = os.path.split(log_path)
    starts = window_starts(now)
    oldest = min(starts.values())
    try:
        names = sorted(name for name in os.listdir(directory) if name == base or name.startswith(base + "."))
    except OSError as error:
        return None, source([f"cannot read {directory} ({type(error).__name__})"], notes, has_data=False)
    if not names:
        return None, source([f"access log not found: {log_path}"], notes, has_data=False)

    exclude = tuple(entry.get("page_exclude_prefixes") or ())
    tallies = {name: {"requests": 0, "page_loads": 0, "status": Counter(), "paths": Counter(), "missing": Counter()}
               for name in WINDOWS}
    files_read = unparsed = 0
    for name in names:
        path = os.path.join(directory, name)
        try:
            if os.stat(path).st_mtime < oldest.timestamp():
                continue  # last written before the oldest window
            with (gzip.open if name.endswith(".gz") else open)(path, "rt", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    match = LOG_LINE.match(line)
                    try:
                        when = datetime.strptime(match.group(1), "%d/%b/%Y:%H:%M:%S %z")
                    except (AttributeError, ValueError):
                        unparsed += 1
                        continue
                    if not oldest <= when <= now:
                        continue
                    method, _, rest = match.group(2).partition(" ")
                    path_only = rest.split(" ")[0].split("?")[0] or "?"
                    status = match.group(3)
                    page = (method == "GET" and status == "200" and not path_only.startswith(exclude)
                            and os.path.splitext(path_only)[1].lower() in ("", ".html", ".htm"))
                    for window, tally in tallies.items():
                        if when < starts[window]:
                            continue
                        tally["requests"] += 1
                        tally["page_loads"] += page
                        tally["status"][status] += 1
                        tally["paths"][path_only] += 1
                        if status == "404":
                            tally["missing"][path_only] += 1
            files_read += 1
        except (OSError, EOFError, zlib.error) as error:  # zlib.error: damaged data inside a .gz
            add(errors, f"cannot read {name} ({type(error).__name__})")
    if errors and not files_read:  # nothing was readable: no numbers, rather than zeros in history and deltas
        return None, source(errors, notes, has_data=False)
    windows = {
        window: {"requests": tally["requests"], "page_loads": tally["page_loads"],
                 "blocked_401": tally["status"]["401"], "not_found": tally["status"]["404"],
                 "status": dict(sorted(tally["status"].items())), "top_paths": top(tally["paths"]),
                 "top_404": top(tally["missing"])}
        for window, tally in tallies.items()
    }
    if unparsed:
        notes.append(f"{unparsed} log line(s) could not be parsed")
    data = {"kind": "nginx", "label": entry.get("label") or entry["key"], "windows": windows,
            "visitors": None, "referrers": None, "files_read": files_read, "unparsed_lines": unparsed}
    return data, source(errors, notes, has_data=files_read > 0)

# ---------------------------------------------------------------- history store

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (ts TEXT PRIMARY KEY, counters TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS comments (
    network TEXT NOT NULL, id TEXT NOT NULL, brand TEXT, object_id TEXT, parent TEXT, author TEXT, text TEXT,
    created_time TEXT, first_seen TEXT NOT NULL, PRIMARY KEY (network, id));
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
COMMENT_COLUMNS = ("network", "id", "brand", "object_id", "parent", "author", "text", "created_time", "first_seen")


class Store:
    """history.sqlite: one row of counters per run, every comment seen, and small cached state."""

    def __init__(self, path):
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, timeout=30)
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.commit()
        self.db.close()

    def get_state(self, key):
        row = self.db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_state(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)", (key, value))

    def record_comments(self, comments, now, scanned=()):
        """Store unseen comments with first_seen = now. Until a brand+network has had its first
        complete comment scan, its comments are backfilled with their own creation time, so old
        ones are not "new". `scanned` lists the (brand, network) pairs scanned completely in this
        run; they are marked even when no comment was found, so the first real one counts as new."""
        pending = {}  # state key -> not backfilled yet

        def backfill(brand, network):
            group = f"comments_backfilled:{brand}:{network}"
            if group not in pending:
                pending[group] = not self.get_state(group)
            return group if pending[group] else None

        for comment in comments:
            created = parse_time(comment["created_time"])
            first_seen = min(created, now) if backfill(comment["brand"], comment["network"]) and created else now
            self.db.execute(
                f"INSERT OR IGNORE INTO comments ({', '.join(COMMENT_COLUMNS)}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [comment[column] for column in COMMENT_COLUMNS[:-1]] + [iso_z(first_seen)])
        for brand, network in scanned:
            group = backfill(brand, network)
            if group:
                self.set_state(group, iso_z(now))

    def recent_comments(self, limit=COMMENTS_IN_LATEST):
        rows = self.db.execute(f"SELECT {', '.join(COMMENT_COLUMNS)} FROM comments"
                               " ORDER BY first_seen DESC, created_time DESC LIMIT ?", (limit,))
        return [dict(zip(COMMENT_COLUMNS, row)) for row in rows]

    def baselines(self, now):
        """{"previous": latest earlier run, "day": run nearest to 24 h ago (within 2 h)}; None when missing."""
        previous = self.db.execute("SELECT ts, counters FROM runs WHERE ts < ? ORDER BY ts DESC LIMIT 1",
                                   (iso_z(now),)).fetchone()
        target = now - timedelta(hours=24)
        near = self.db.execute("SELECT ts, counters FROM runs WHERE ts BETWEEN ? AND ?",
                               (iso_z(target - timedelta(hours=2)), iso_z(target + timedelta(hours=2)))).fetchall()
        day = min(near, key=lambda row: abs(parse_time(row[0]) - target), default=None)
        return {name: {"at": row[0], "counters": json.loads(row[1])} if row else None
                for name, row in (("previous", previous), ("day", day))}

    def add_run(self, now, counters):
        self.db.execute("INSERT OR REPLACE INTO runs (ts, counters) VALUES (?, ?)",
                        (iso_z(now), json.dumps(counters, sort_keys=True)))

    def prune(self, now):
        cutoff = iso_z(now - timedelta(days=HISTORY_DAYS))
        self.db.execute("DELETE FROM runs WHERE ts < ?", (cutoff,))
        self.db.execute("DELETE FROM comments WHERE first_seen < ?", (cutoff,))


def build_counters(snapshot):
    """Flat {name: number} of the key numbers; this is what history keeps and deltas compare."""
    counters = {}

    def put(key, value):
        if number(value) is not None:
            counters[key] = value

    for key, brand in snapshot["meta"].items():
        for prefix, section, fields in (("fb", brand.get("facebook"), ("followers", "fans")),
                                        ("ig", brand.get("instagram"), ("followers", "media_count"))):
            for name in fields if section else ():
                put(f"meta.{key}.{prefix}.{name}", section[name])
            for name, value in ((section or {}).get("totals") or {}).items():
                put(f"meta.{key}.{prefix}.{name}", value)
    for channel in (snapshot["youtube"] or {}).get("channels") or []:
        for name in ("subscribers", "views", "video_count") if channel["id"] else ():
            put(f"youtube.{channel['id']}.{name}", channel[name])
    for key, site in snapshot["websites"].items():
        for window, data in site["windows"].items():
            for name, value in data.items():
                put(f"web.{key}.{window}.{name}", value)
    return counters


def build_deltas(counters, baselines):
    out = {}
    for name, baseline in baselines.items():
        out[name] = baseline and {"at": baseline["at"], "values": {
            key: value - baseline["counters"][key] for key, value in counters.items()
            if number(baseline["counters"].get(key)) is not None}}
    return out

# ---------------------------------------------------------------- collection


def crashed(error):
    reason = short(scrub(f"internal error: {type(error).__name__}: {error}"), 200)
    return None, source([reason], [], has_data=False)


def guarded(func, *args):
    """A bug or surprise in one source must not take the others down."""
    try:
        return func(*args)
    except Exception as error:  # noqa: BLE001 - deliberate isolation boundary
        return crashed(error)


def collect(config, now, fetcher, store):
    snapshot = {"schema": 1, "generated_at": {"utc": iso_z(now), "prague": prague_text(now)},
                "sources": {}, "meta": {}, "youtube": None, "websites": {}}
    sources = snapshot["sources"]

    meta_config = config["meta"]
    pages, problem, secret_notes = load_meta_secrets(meta_config["secrets_file"])
    comments = []
    http_sources = len(meta_config["brands"]) + 1  # the brands, then YouTube
    for index, brand in enumerate(meta_config["brands"]):
        if problem:
            data, status = None, source([problem], [], has_data=False)
        else:
            fetcher.share(http_sources - index)
            data, status = guarded(collect_brand, brand, pages.get(brand["key"]), meta_config["api_base"],
                                   fetcher, now, comments)
            status["notes"] = secret_notes + status["notes"]
        sources[f"meta.{brand['key']}"] = status
        if data:
            snapshot["meta"][brand["key"]] = data

    fetcher.share(1)
    snapshot["youtube"], sources["youtube"] = guarded(collect_youtube, config["youtube"], fetcher, store)

    web_config = config["websites"]
    try:
        site_results = collect_sites(web_config, now)
    except Exception as error:  # noqa: BLE001 - same isolation as guarded(), for every analytics site
        site_results = {site["key"]: crashed(error) for site in web_config["sites"]}
    for entry in web_config.get("nginx_logs") or []:
        site_results[entry["key"]] = guarded(collect_nginx, entry, now)
    for key, (data, status) in site_results.items():
        sources[f"web.{key}"] = status
        if data:
            snapshot["websites"][key] = data

    scanned = [(key, network) for key, brand in snapshot["meta"].items() for network in ("facebook", "instagram")
               if (brand.get(network) or {}).get("comments_scanned")]
    store.record_comments(comments, now, scanned)
    snapshot["comments"] = store.recent_comments()
    snapshot["counters"] = build_counters(snapshot)
    snapshot["deltas"] = build_deltas(snapshot["counters"], store.baselines(now))
    store.add_run(now, snapshot["counters"])
    store.prune(now)
    return snapshot

# ---------------------------------------------------------------- dashboard

esc = html.escape
WINDOW_LABELS = {"last_hour": "Last 60 min", "today": "Today", "last_24h": "24 h", "last_7d": "7 d"}
BADGES = {"ok": "✓ ok", "partial": "⚠ partial", "error": "✕ error", "disabled": "– disabled"}
CSS = """
:root{--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--line:#e7e7e7;--good:#006c10;--warn:#8a5a00;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;--line:#303030;
--good:#53c556;--warn:#fbb315;--bad:#ff8a80}}
*{box-sizing:border-box}
body{margin:0;padding:16px;background:var(--page);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:18px;margin:0 0 10px}h3{font-size:14px;margin:18px 0 8px;color:var(--ink2);
font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.sub,.delta,small{color:var(--ink2);font-size:12.5px}
section{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:16px;margin:16px 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(132px,1fr));gap:10px}
.tile{border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.tile .label{color:var(--ink2);font-size:12.5px}.tile .value{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--ink2);font-weight:600;white-space:nowrap}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.t{min-width:180px;overflow-wrap:anywhere}
a{color:inherit}.badge{font-size:12px;font-weight:600;padding:2px 8px;border-radius:10px;border:1px solid var(--line);
white-space:nowrap;vertical-align:middle}
.badge.ok{color:var(--good)}.badge.partial{color:var(--warn)}.badge.error{color:var(--bad)}.badge.disabled{color:var(--ink2)}
ul.status{list-style:none;margin:0 0 12px;padding:0;font-size:13.5px}ul.status .err{color:var(--bad)}ul.status .note{color:var(--ink2)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 0}ul.plain,ol.plain{margin:0;padding-left:18px;font-size:13.5px}
[hidden]{display:none!important}.warn{color:var(--warn)}
nav{display:flex;gap:6px;margin:14px 0 0}
nav a{padding:6px 14px;border:1px solid var(--line);border-radius:8px;text-decoration:none;font-weight:600;color:var(--ink2)}
nav a.on{background:var(--surface);color:var(--ink);border-color:var(--ink2)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}
.card{border:1px solid var(--line);border-radius:8px;padding:10px 12px;overflow-wrap:anywhere}
.card.stale{border-color:var(--warn)}.card h4{margin:0 0 4px;font-size:15px}.card p{margin:4px 0;font-size:13.5px}
pre{overflow-x:auto;padding:10px;border:1px solid var(--line);border-radius:8px}
code{font:13px ui-monospace,SFMono-Regular,Menlo,monospace}
"""

# The live part of the dashboard. It re-reads latest.json, board.json and board-readme.md from
# the page's own directory and rebuilds both views. Every piece of data goes into the page as
# a text node (never as markup), and only https:// links become links.
JS = r"""
(() => {
"use strict";
const POLL_MS = 60000, TICK_MS = 5000, STALE_MS = 2 * 3600000, TOP_N = 10, FETCH_TIMEOUT_MS = 20000;
const WINDOWS = [["last_hour", "Last 60 min"], ["today", "Today"], ["last_24h", "24 h"], ["last_7d", "7 d"]];
const BADGES = {ok: "✓ ok", partial: "⚠ partial", error: "✕ error", disabled: "– disabled"};
const BASELINES = [["previous", "prev"], ["day", "24 h"]];
const PRAGUE = {day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Europe/Prague"};
const state = {generated: null, problems: {}, timer: null, busy: false};
const $ = id => document.getElementById(id);

// ---- small helpers
function el(tag, cls, kids) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  for (const kid of [].concat(kids == null ? [] : kids)) {
    if (kid == null || kid === "") continue;
    node.appendChild(typeof kid === "object" ? kid : document.createTextNode(String(kid)));
  }
  return node;
}
const obj = value => (value && typeof value === "object" && !Array.isArray(value) ? value : {});
const arr = value => (Array.isArray(value) ? value : []);
const isNum = value => typeof value === "number" && isFinite(value);
const fmt = value => (isNum(value) ? value.toLocaleString("en-US", {maximumFractionDigits: 1}) : "–");
const signed = value => (value === 0 ? "±0" : (value > 0 ? "+" : "−") + fmt(Math.abs(value)));
function text(value) {
  if (value == null || value === false) return "";
  if (Array.isArray(value)) return value.map(text).filter(Boolean).join(", ");
  if (typeof value === "object") return text(value.name || value.title || value.login || value.text);
  return String(value).trim();
}
function short(value, limit) {
  const clean = text(value).split(/\s+/).join(" ");
  return clean.length <= limit ? clean : clean.slice(0, limit - 1) + "…";
}
function parseTime(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  let iso = value.trim().replace(" ", "T").replace(/([+-]\d{2})(\d{2})$/, "$1:$2");
  if (iso.includes("T") && !/(Z|[+-]\d{2}:\d{2})$/.test(iso)) iso += "Z";
  const date = new Date(iso);
  return isNaN(date.getTime()) ? null : date;
}
function when(value, options) {
  const date = parseTime(value);
  if (!date) return "?";
  try {
    return new Intl.DateTimeFormat("en-GB", options || PRAGUE).format(date);
  } catch (error) {
    return date.toISOString().slice(0, 16).replace("T", " ") + " UTC";
  }
}
function ago(date) {
  const minutes = Math.max(0, Math.round((Date.now() - date.getTime()) / 60000));
  if (minutes < 1) return "less than a minute ago";
  return minutes < 120 ? minutes + " min ago" : Math.round(minutes / 60) + " h ago";
}
function link(label, url) {
  if (typeof url !== "string" || !/^https:\/\//i.test(url)) return label;
  const anchor = el("a", "", label);
  anchor.href = url;
  anchor.rel = "noopener noreferrer";
  return anchor;
}
// headers: [label, css class]; rows: arrays of cell contents (text or nodes)
function table(headers, rows, empty) {
  if (!rows.length) return el("p", "sub", empty || "nothing in this period");
  const css = index => (headers[index] || ["", ""])[1];
  return el("div", "scroll", el("table", "", [
    el("thead", "", el("tr", "", headers.map(([label, cls]) => el("th", cls, label)))),
    el("tbody", "", rows.map(row => el("tr", "", row.map((cell, index) => el("td", css(index), cell)))))]));
}

// ---- Metrics view
function drawMetrics(latest) {
  const sources = obj(latest.sources), deltas = obj(latest.deltas), comments = arr(latest.comments);
  const delta = (key, names) => BASELINES.map(([name, label]) => {
    const value = !names || names.includes(name) ? obj(obj(deltas[name]).values)[key] : null;
    return isNum(value) ? signed(value) + " " + label : "";
  }).filter(Boolean).join(" · ");
  const tiles = list => el("div", "tiles", list.map(([label, value, key]) => el("div", "tile", [
    el("div", "label", label), el("div", "value", fmt(value)), el("div", "delta", key ? delta(key) : "")])));
  const badge = name => {
    const status = text(obj(sources[name]).status) || "error";
    return el("span", "badge" + (BADGES[status] ? " " + status : ""), BADGES[status] || status);
  };
  const section = (title, name, kids) => {
    const status = obj(sources[name]);
    const lines = arr(status.errors).map(item => el("li", "err", "✕ " + text(item)))
      .concat(arr(status.notes).map(item => el("li", "note", "ℹ " + text(item))));
    return el("section", "", [el("h2", "", [text(title) + " ", badge(name)]),
                              lines.length ? el("ul", "status", lines) : null].concat(kids));
  };
  const noData = name => (obj(sources[name]).status === "disabled" ? [] : [el("p", "sub", "no data")]);
  const insights = values => table([["Metric (latest day)", ""], ["Value", "n"]],
    Object.entries(obj(values)).filter(([, value]) => value != null).map(([name, value]) => [name, fmt(value)]),
    "no daily insights available");
  const totalsRow = (totals, base, fields) => fields.map(([label, field]) => [label + " (30 d)", totals[field], base + field]);

  const out = [el("div", "chips sub", Object.keys(sources).map(name => el("span", "", [name + " ", badge(name)])))];

  for (const name of Object.keys(sources).filter(name => name.startsWith("meta.")).sort()) {
    const key = name.slice(5), brand = obj(latest.meta)[key];
    if (!brand) {
      out.push(section(key, name, noData(name)));
      continue;
    }
    const kids = [];
    const fb = brand.facebook;
    if (fb) {
      const base = "meta." + key + ".fb.";
      kids.push(el("h3", "", "Facebook"), tiles(
        [["Followers", fb.followers, base + "followers"], ["Page likes", fb.fans, base + "fans"]].concat(
          totalsRow(obj(fb.totals), base, [["Posts", "posts"], ["Reactions", "reactions"], ["Comments", "comments"],
                                           ["Shares", "shares"], ["Views", "views"], ["Reach", "reach"]]))));
      kids.push(insights(fb.insights_day));
      kids.push(table(
        [["Posted", ""], ["Post", "t"], ["Reactions", "n"], ["Comments", "n"], ["Shares", "n"], ["Views", "n"],
         ["Reach", "n"], ["Clicks", "n"]],
        arr(fb.posts).map(post => [when(post.created_time), link(short(post.text, 90) || "(no text)", post.permalink)]
          .concat(["reactions", "comments", "shares", "views", "reach", "clicks"].map(field => fmt(post[field])))),
        fb.posts == null ? "post list unavailable" : "no posts in the last 30 days"));
    }
    const ig = brand.instagram;
    if (ig) {
      const base = "meta." + key + ".ig.";
      kids.push(el("h3", "", "Instagram" + (ig.username ? " @" + text(ig.username) : "")), tiles(
        [["Followers", ig.followers, base + "followers"], ["Media (all time)", ig.media_count, base + "media_count"]].concat(
          totalsRow(obj(ig.totals), base, [["Media", "media"], ["Likes", "likes"], ["Comments", "comments"],
                                           ["Views", "views"], ["Reach", "reach"], ["Saved", "saved"]]))));
      kids.push(insights(ig.insights_day));
      kids.push(table(
        [["Posted", ""], ["Media", "t"], ["Type", ""], ["Likes", "n"], ["Comments", "n"], ["Views", "n"], ["Reach", "n"],
         ["Shares", "n"], ["Saved", "n"]],
        arr(ig.media).map(media => [when(media.timestamp), link(short(media.text, 90) || "(no text)", media.permalink),
                                    text(media.media_product_type || media.media_type).toLowerCase()]
          .concat(["likes", "comments", "views", "reach", "shares", "saved"].map(field => fmt(media[field])))),
        ig.media == null ? "media list unavailable" : "no media in the last 30 days"));
    }
    const messages = Object.entries(obj(brand.messages)).map(([network, info]) => el("li", "", obj(info).available
      ? network + ": " + fmt(info.conversations) + " conversations, " + fmt(info.unread) + " unread, "
        + fmt(info.messages) + " messages, last activity " + when(info.updated_time)
      : network + ": unavailable (" + (text(obj(info).reason) || "unknown") + ")"));
    if (messages.length) kids.push(el("h3", "", "Messages"), el("ul", "plain", messages));
    kids.push(el("h3", "", "Latest comments"), table(
      [["First seen", ""], ["On", ""], ["Author", ""], ["Comment", "t"]],
      comments.filter(comment => obj(comment).brand === key).slice(0, TOP_N).map(comment => [
        when(comment.first_seen), comment.network === "facebook" ? "FB" : "IG", text(comment.author) || "someone",
        text(comment.text)]),
      "no comments recorded"));
    out.push(section(brand.label || key, name, kids));
  }

  const channels = arr(obj(latest.youtube).channels), videos = [];
  for (const channel of channels) {
    const base = "youtube." + channel.id + ".";
    videos.push(el("h3", "", text(channel.name) + (channel.subscribers_hidden ? " (subscribers hidden)" : "")), tiles([
      ["Subscribers", channel.subscribers, base + "subscribers"], ["Total views", channel.views, base + "views"],
      ["Videos", channel.video_count, base + "video_count"]]));
    videos.push(table(
      [["Published", ""], ["Video", "t"], ["Views", "n"], ["Likes", "n"], ["Comments", "n"]],
      arr(channel.videos).map(video => [
        when(video.published_at, {day: "2-digit", month: "short", year: "numeric", timeZone: "Europe/Prague"}),
        link(short(video.title, 90) || "(no text)", "https://www.youtube.com/watch?v=" + encodeURIComponent(text(video.id))),
        fmt(video.views), fmt(video.likes), fmt(video.comments)]),
      "no recent videos"));
  }
  out.push(section("YouTube", "youtube", channels.length ? videos : noData("youtube")));

  const analyticsRows = [["Visitors", "visitors"], ["Pageviews", "pageviews"], ["Product views", "product_views"],
    ["Add-to-cart actions", "add_to_cart_actions"], ["Add-to-cart units", "add_to_cart_units"],
    ["Checkout starts", "checkout_starts"], ["Orders", "orders"], ["Restock signups", "restock_signups"],
    ["404s", "not_found"], ["JS errors", "js_errors"]];
  const nginxRows = [["Requests", "requests"], ["Page loads (GET 200, HTML)", "page_loads"],
    ["Blocked by basic auth (401)", "blocked_401"], ["404s", "not_found"]];
  for (const name of Object.keys(sources).filter(name => name.startsWith("web.")).sort()) {
    const key = name.slice(4), site = obj(latest.websites)[key];
    if (!site) {
      out.push(section(key, name, noData(name)));
      continue;
    }
    const windows = obj(site.windows), day = obj(windows.last_24h), analytics = site.kind === "analytics";
    const rows = (analytics ? analyticsRows : nginxRows).filter(([, field]) => field in day).map(([label, field]) =>
      [label].concat(WINDOWS.map(([window]) => {
        const change = window === "last_24h" ? delta("web." + key + "." + window + "." + field, ["day"]) : "";
        return [fmt(obj(windows[window])[field]), change ? el("small", "", " " + change) : null];
      })));
    const kids = [table([["Metric", ""]].concat(WINDOWS.map(([, label]) => [label, "n"])), rows)];
    let lists;
    if (analytics) {
      const info = obj(site.export);
      kids.unshift(el("p", "sub", "Export: " + when(info.exported_at) + " (" + fmt(info.age_minutes) + " min old)"));
      lists = [["Top pages (24 h)", "top_pages"], ["Referrers (24 h)", "referrers"]];
    } else {
      const codes = Object.entries(obj(day.status)).map(([code, count]) => code + " × " + count).join(", ");
      kids.push(el("p", "sub", "Visitors and referrers: unavailable. Status codes (24 h): " + (codes || "none")));
      lists = [["Top paths (24 h)", "top_paths"], ["Top 404 paths (24 h)", "top_404"]];
    }
    for (const [title, field] of lists) {
      kids.push(el("h3", "", title), table([["", "t"], ["Count", "n"]],
        Object.entries(obj(day[field])).map(([item, count]) => [item, fmt(count)])));
    }
    out.push(section(site.label || key, name, kids));
  }

  const baseline = BASELINES.filter(([name]) => deltas[name])
    .map(([name, label]) => label + " = vs " + when(obj(deltas[name]).at)).join(" · ");
  $("metrics").replaceChildren(...out);
  $("updated").textContent = "Last updated: " + (text(obj(latest.generated_at).prague) || "?") + " (Europe/Prague)"
    + (baseline ? " · deltas: " + baseline : " · no earlier run to compare with yet");
  state.generated = parseTime(obj(latest.generated_at).utc);
}

// ---- Projects view
function projectsOf(board) {
  const list = Array.isArray(board) ? board : Array.isArray(obj(board).projects) ? board.projects : null;
  return list && list.filter(project => project && typeof project === "object" && !Array.isArray(project));
}
function pick(project, names) {
  for (const name of names) {
    const value = project[name];
    if (value != null && value !== "" && value !== false) return value;
  }
  return null;
}
// a string (possibly several lines or a markdown list) or a list, as separate entries
function entries(value) {
  const parts = Array.isArray(value) ? value.map(text) : text(value).split("\n");
  return parts.map(part => part.replace(/^\s*(?:[-*+]|\d+[.)])\s+/, "").trim()).filter(Boolean);
}
function waitingOn(project) {
  const value = pick(project, ["waiting_on", "waiting", "waitingOn", "blocked_on", "blocked_by"]);
  const names = value === true ? ["someone"] : Array.isArray(value) ? value.map(text) : [text(value)];
  return names.filter(name => name && !/^(none|nobody|no|false|n\/a|-|–)$/i.test(name));
}
function stamp(value) {
  const raw = text(typeof value === "object" && value ? value.utc || value.prague : value);
  return raw.includes("T") && parseTime(raw) ? when(raw) + " (Europe/Prague)" : raw;
}
function drawProjects(board, readme) {
  const list = projectsOf(board), out = [];
  if (list) {
    const generated = stamp(pick(obj(board), ["generated_at", "generated", "updated_at", "updated"]));
    out.push(el("p", "sub", list.length + " project" + (list.length === 1 ? "" : "s")
      + (generated ? " · board generated " + generated : "")));
    const waiting = new Map(), groups = new Map();
    const cards = list.map(project => {
      const name = text(pick(project, ["title", "name", "project", "id", "slug", "file"])) || "(unnamed)";
      const status = text(pick(project, ["status", "state"])) || "No status";
      const owner = text(pick(project, ["owner", "owners"]));
      const updated = stamp(pick(project, ["updated", "updated_at", "last_updated", "date"]));
      const flag = pick(project, ["stale", "is_stale"]);
      const stale = flag != null && !/^(false|no|0)$/i.test(text(flag));
      const blockers = waitingOn(project);
      const steps = entries(pick(project, ["next_steps", "next", "next_step", "nextSteps"]));
      for (const who of blockers) waiting.set(who, (waiting.get(who) || []).concat(name));
      const card = el("div", "card" + (stale ? " stale" : ""), [
        el("h4", "", [link(name, pick(project, ["url", "link"])), stale ? " " : null,
                      stale ? el("span", "badge partial", "stale") : null]),
        owner || updated ? el("p", "sub", [owner ? "owner: " + owner : "", owner && updated ? " · " : "",
                                           updated ? "updated " + updated : ""]) : null,
        blockers.length ? el("p", "warn", "Waiting on: " + blockers.join(", ")) : null,
        steps.length ? el("p", "sub", "Next steps") : null,
        steps.length ? el("ul", "plain", steps.map(step => el("li", "", step))) : null]);
      groups.set(status, (groups.get(status) || []).concat(card));
      return card;
    });
    if (waiting.size) {
      out.push(el("section", "", [el("h2", "", "Waiting on"), el("ul", "plain", Array.from(waiting, ([who, names]) =>
        el("li", "", [el("strong", "", who), ": " + names.join(", ")])))]));
    }
    for (const [status, members] of groups) {
      out.push(el("section", "", [el("h2", "", status + " (" + members.length + ")"), el("div", "cards", members)]));
    }
    if (!cards.length) out.push(el("p", "sub", "the board has no projects"));
  } else if (typeof readme === "string") {
    out.push(el("p", "sub", "board.json is not available; showing the board README"),
             el("section", "", markdown(readme)));
  } else {
    out.push(el("p", "sub", "board not synced yet"));
  }
  $("projects").replaceChildren(...out);
}

// ---- a small markdown renderer: headings, lists, tables, code, bold, links (as nodes, never markup)
function inline(source) {
  const out = [], pattern = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)/g;
  let last = 0, match;
  while ((match = pattern.exec(source))) {
    if (match.index > last) out.push(source.slice(last, match.index));
    if (match[1] != null) out.push(el("code", "", match[1]));
    else if (match[2] != null) out.push(el("strong", "", inline(match[2])));
    else out.push(link(match[3], match[4]));
    last = pattern.lastIndex;
  }
  if (last < source.length) out.push(source.slice(last));
  return out;
}
function markdown(source) {
  const lines = String(source).replace(/\r/g, "").split("\n"), out = [];
  const item = /^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$/, fence = /^\s*```/;
  const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(cell => cell.trim());
  let index = 0, match;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim() || /^\s*<!-{2}.*-{2}>\s*$/.test(line)) {
      index++;
    } else if (fence.test(line)) {
      const code = [];
      for (index++; index < lines.length && !fence.test(lines[index]); index++) code.push(lines[index]);
      index++;
      out.push(el("pre", "", el("code", "", code.join("\n"))));
    } else if ((match = /^(#{1,6})\s+(.*)$/.exec(line))) {
      out.push(el("h" + Math.min(6, match[1].length + 1), "", inline(match[2].replace(/\s+#+\s*$/, ""))));
      index++;
    } else if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      out.push(el("hr"));
      index++;
    } else if (/^\s*\|/.test(line) && /^\s*\|?\s*:?-{2,}/.test(lines[index + 1] || "")) {
      const rows = [];
      for (index += 2; index < lines.length && /^\s*\|/.test(lines[index]); index++) rows.push(cells(lines[index]).map(inline));
      out.push(table(cells(line).map(label => [label, "t"]), rows, "(empty table)"));
    } else if ((match = item.exec(line))) {
      const ordered = match[1] != null, list = el(ordered ? "ol" : "ul", "plain");
      for (; index < lines.length && (match = item.exec(lines[index])) && (match[1] != null) === ordered; index++) {
        list.appendChild(el("li", "", inline(match[2])));
      }
      out.push(list);
    } else {
      const words = [line.trim()];
      for (index++; index < lines.length && lines[index].trim()
           && !/^\s*(#{1,6}\s|\||```|[-*+]\s|\d+[.)]\s)/.test(lines[index]); index++) words.push(lines[index].trim());
      out.push(el("p", "", inline(words.join(" "))));
    }
  }
  return out;
}

// ---- live updates
function getFile(name, json) {
  // A stalled request (phone asleep, Wi-Fi gone, server restarting) must fail, or refresh() stays busy for good.
  const control = new AbortController();
  const timer = setTimeout(() => control.abort(), FETCH_TIMEOUT_MS);  // covers reading the body too
  return fetch(name, {cache: "no-store", signal: control.signal}).then(response => {
    if (response.status === 404) return null;
    if (!response.ok) throw new Error("HTTP " + response.status);
    return json ? response.json() : response.text();
  }).catch(error => {
    throw control.signal.aborted ? new Error("timed out after " + FETCH_TIMEOUT_MS / 1000 + " s") : error;
  }).finally(() => clearTimeout(timer));
}
function job(name, promise, draw) {
  return promise.then(draw).then(
    () => { delete state.problems[name]; },
    error => { state.problems[name] = name + ": " + short(error && error.message, 120); });
}
function refresh() {
  if (state.busy) return;
  state.busy = true;
  const done = () => { state.busy = false; tick(); };
  Promise.all([
    job("metrics", getFile("latest.json", true), latest => {
      if (latest === null) throw new Error("latest.json has not been written yet");
      if (typeof latest !== "object" || Array.isArray(latest)) throw new Error("latest.json has an unexpected format");
      drawMetrics(latest);
    }),
    job("projects", getFile("board.json", true).then(board =>
      (projectsOf(board) ? [board, null] : getFile("board-readme.md", false).then(readme => [null, readme]))),
      ([board, readme]) => drawProjects(board, readme)),
  ]).then(done, done);
}
function tick() {
  const age = $("age"), problems = Object.values(state.problems);
  age.textContent = state.generated ? "· updated " + ago(state.generated) : "";
  age.className = state.generated && Date.now() - state.generated.getTime() > STALE_MS ? "warn" : "";
  $("note").textContent = problems.length
    ? "could not refresh (" + problems.join("; ") + "); showing the last good data" : "";
}
function poll(on) {
  if (state.timer) clearInterval(state.timer);
  state.timer = on ? setInterval(refresh, POLL_MS) : null;
}
function show() {
  const current = location.hash === "#projects" ? "projects" : "metrics";
  for (const name of ["metrics", "projects"]) {
    $(name).hidden = name !== current;
    $("tab-" + name).className = name === current ? "on" : "";
  }
}
window.addEventListener("hashchange", show);
document.addEventListener("visibilitychange", () => {  // no polling in a hidden tab; catch up when it is shown
  poll(!document.hidden);
  if (!document.hidden) refresh();
});
state.generated = parseTime($("updated").getAttribute("data-utc"));
$("tabs").hidden = false;
show();
tick();
refresh();
poll(!document.hidden);
setInterval(tick, TICK_MS);
})();
"""


def fmt(value):
    if number(value) is None:
        return "–"
    return f"{value:,}" if isinstance(value, int) else f"{value:,.1f}"


def signed(value):
    return "±0" if value == 0 else ("+" if value > 0 else "−") + fmt(abs(value))


def when_text(text, pattern="%d %b %H:%M"):
    moment = parse_time(text)
    return moment.astimezone(PRAGUE).strftime(pattern) if moment else "?"


def table(headers, rows, empty="nothing in this period"):
    """headers: (label, css class); rows: lists of ready-made (already escaped) cell HTML."""
    if not rows:
        return f'<p class="sub">{esc(empty)}</p>'
    head = "".join(f'<th class="{css}">{esc(label)}</th>' for label, css in headers)
    body = "".join("<tr>" + "".join(f'<td class="{css}">{cell}</td>' for cell, (_, css) in zip(row, headers)) + "</tr>"
                   for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def title_cell(text, url):
    text = esc(short(text, 90) or "(no text)")
    return f'<a href="{esc(url)}" rel="noopener noreferrer">{text}</a>' if str(url or "").startswith("https://") else text


def render_dashboard(snapshot):
    deltas = snapshot.get("deltas") or {}
    sources = snapshot.get("sources") or {}

    def delta(key, names=("previous", "day")):
        parts = []
        for name, label in (("previous", "prev"), ("day", "24 h")):
            value = ((deltas.get(name) or {}).get("values") or {}).get(key) if name in names else None
            if value is not None:
                parts.append(f"{signed(value)} {label}")
        return " · ".join(parts)

    def tile(label, value, key=None):
        change = delta(key) if key else ""
        return (f'<div class="tile"><div class="label">{esc(label)}</div><div class="value">{fmt(value)}</div>'
                f'<div class="delta">{esc(change)}</div></div>')

    def tiles(items):
        return '<div class="tiles">' + "".join(tile(*item) for item in items) + "</div>"

    def badge(name):
        status = (sources.get(name) or {}).get("status", "error")
        return f'<span class="badge {esc(status)}">{esc(BADGES.get(status, status))}</span>'

    def problems(name):
        status = sources.get(name) or {}
        items = [f'<li class="err">✕ {esc(text)}</li>' for text in status.get("errors") or []]
        items += [f'<li class="note">ℹ {esc(text)}</li>' for text in status.get("notes") or []]
        return f'<ul class="status">{"".join(items)}</ul>' if items else ""

    def section(title, name, body):
        return f"<section><h2>{esc(title)} {badge(name)}</h2>{problems(name)}{body}</section>"

    def no_data(name):
        return "" if (sources.get(name) or {}).get("status") == "disabled" else '<p class="sub">no data</p>'

    def insights(values):
        rows = [[esc(name), fmt(value)] for name, value in (values or {}).items() if value is not None]
        return table([("Metric (latest day)", ""), ("Value", "n")], rows, "no daily insights available")

    parts = []
    comments = snapshot.get("comments") or []
    for name in sorted(name for name in sources if name.startswith("meta.")):
        key = name.split(".", 1)[1]
        brand = (snapshot.get("meta") or {}).get(key)
        if not brand:
            parts.append(section(key, name, no_data(name)))
            continue
        body = []
        fb = brand.get("facebook")
        if fb:
            totals, base = fb.get("totals") or {}, f"meta.{key}.fb."
            body.append("<h3>Facebook</h3>" + tiles(
                [("Followers", fb["followers"], base + "followers"), ("Page likes", fb["fans"], base + "fans")]
                + [(f"{label} (30 d)", totals.get(field), base + field) for label, field in (
                    ("Posts", "posts"), ("Reactions", "reactions"), ("Comments", "comments"), ("Shares", "shares"),
                    ("Views", "views"), ("Reach", "reach"))]))
            body.append(insights(fb.get("insights_day")))
            rows = [[esc(when_text(post["created_time"])), title_cell(post["text"], post["permalink"])]
                    + [fmt(post[field]) for field in ("reactions", "comments", "shares", "views", "reach", "clicks")]
                    for post in fb["posts"] or []]
            body.append(table([("Posted", ""), ("Post", "t"), ("Reactions", "n"), ("Comments", "n"), ("Shares", "n"),
                               ("Views", "n"), ("Reach", "n"), ("Clicks", "n")], rows,
                              "post list unavailable" if fb["posts"] is None else "no posts in the last 30 days"))
        ig = brand.get("instagram")
        if ig:
            totals, base = ig.get("totals") or {}, f"meta.{key}.ig."
            handle = f" @{ig['username']}" if ig.get("username") else ""
            body.append(f"<h3>Instagram{esc(handle)}</h3>" + tiles(
                [("Followers", ig["followers"], base + "followers"), ("Media (all time)", ig["media_count"], base + "media_count")]
                + [(f"{label} (30 d)", totals.get(field), base + field) for label, field in (
                    ("Media", "media"), ("Likes", "likes"), ("Comments", "comments"), ("Views", "views"),
                    ("Reach", "reach"), ("Saved", "saved"))]))
            body.append(insights(ig.get("insights_day")))
            rows = [[esc(when_text(media["timestamp"])), title_cell(media["text"], media["permalink"]),
                     esc(str(media["media_product_type"] or media["media_type"] or "").lower())]
                    + [fmt(media[field]) for field in ("likes", "comments", "views", "reach", "shares", "saved")]
                    for media in ig["media"] or []]
            body.append(table([("Posted", ""), ("Media", "t"), ("Type", ""), ("Likes", "n"), ("Comments", "n"),
                               ("Views", "n"), ("Reach", "n"), ("Shares", "n"), ("Saved", "n")], rows,
                              "media list unavailable" if ig["media"] is None else "no media in the last 30 days"))
        lines = []
        for network, info in (brand.get("messages") or {}).items():
            if info.get("available"):
                lines.append(f"<li>{esc(network)}: {fmt(info['conversations'])} conversations, {fmt(info['unread'])} unread, "
                             f"{fmt(info['messages'])} messages, last activity {esc(when_text(info['updated_time']))}</li>")
            else:
                lines.append(f"<li>{esc(network)}: unavailable ({esc(info.get('reason') or 'unknown')})</li>")
        if lines:
            body.append(f'<h3>Messages</h3><ul class="plain">{"".join(lines)}</ul>')
        rows = [[esc(when_text(comment["first_seen"])), esc("FB" if comment["network"] == "facebook" else "IG"),
                 esc(comment["author"] or "someone"), esc(comment["text"] or "")]
                for comment in comments if comment["brand"] == key][:TOP_N]
        body.append("<h3>Latest comments</h3>" + table([("First seen", ""), ("On", ""), ("Author", ""), ("Comment", "t")],
                                                       rows, "no comments recorded"))
        parts.append(section(brand["label"], name, "".join(body)))

    body = []
    for channel in (snapshot.get("youtube") or {}).get("channels") or []:
        base = f"youtube.{channel['id']}."
        hidden = " (subscribers hidden)" if channel["subscribers_hidden"] else ""
        body.append(f"<h3>{esc(channel['name'])}{esc(hidden)}</h3>" + tiles([
            ("Subscribers", channel["subscribers"], base + "subscribers"), ("Total views", channel["views"], base + "views"),
            ("Videos", channel["video_count"], base + "video_count")]))
        rows = [[esc(when_text(video["published_at"], "%d %b %Y")),
                 title_cell(video["title"], f"https://www.youtube.com/watch?v={urllib.parse.quote(str(video['id']))}"),
                 fmt(video["views"]), fmt(video["likes"]), fmt(video["comments"])] for video in channel["videos"]]
        body.append(table([("Published", ""), ("Video", "t"), ("Views", "n"), ("Likes", "n"), ("Comments", "n")],
                          rows, "no recent videos"))
    parts.append(section("YouTube", "youtube", "".join(body) or no_data("youtube")))

    analytics_rows = [("Visitors", "visitors"), ("Pageviews", "pageviews"), ("Product views", "product_views"),
                      ("Add-to-cart actions", "add_to_cart_actions"), ("Add-to-cart units", "add_to_cart_units"),
                      ("Checkout starts", "checkout_starts"), ("Orders", "orders"), ("Restock signups", "restock_signups"),
                      ("404s", "not_found"), ("JS errors", "js_errors")]
    nginx_rows = [("Requests", "requests"), ("Page loads (GET 200, HTML)", "page_loads"),
                  ("Blocked by basic auth (401)", "blocked_401"), ("404s", "not_found")]
    for name in sorted(name for name in sources if name.startswith("web.")):
        key = name.split(".", 1)[1]
        site = (snapshot.get("websites") or {}).get(key)
        if not site:
            parts.append(section(key, name, no_data(name)))
            continue
        windows = site["windows"]
        rows = []
        for label, field in analytics_rows if site["kind"] == "analytics" else nginx_rows:
            if field not in windows["last_24h"]:
                continue
            cells = [esc(label)]
            for window in WINDOWS:
                change = delta(f"web.{key}.{window}.{field}", ("day",)) if window == "last_24h" else ""
                cells.append(fmt(windows[window].get(field)) + (f" <small>{esc(change)}</small>" if change else ""))
            rows.append(cells)
        body = [table([("Metric", "")] + [(WINDOW_LABELS[window], "n") for window in WINDOWS], rows)]
        if site["kind"] == "analytics":
            export = site["export"]
            body.insert(0, f'<p class="sub">Export: {esc(when_text(export["exported_at"]))}'
                           f' ({fmt(export["age_minutes"])} min old)</p>')
            lists = (("Top pages (24 h)", "top_pages"), ("Referrers (24 h)", "referrers"))
        else:
            body.append(f'<p class="sub">Visitors and referrers: unavailable. Status codes (24 h): '
                        + esc(", ".join(f"{code} × {count}" for code, count in windows["last_24h"]["status"].items()) or "none")
                        + "</p>")
            lists = (("Top paths (24 h)", "top_paths"), ("Top 404 paths (24 h)", "top_404"))
        for title, field in lists:
            rows = [[esc(item), fmt(count)] for item, count in windows["last_24h"][field].items()]
            body.append(f"<h3>{esc(title)}</h3>" + table([("", "t"), ("Count", "n")], rows))
        parts.append(section(site["label"], name, "".join(body)))

    generated = snapshot["generated_at"]
    baseline = " · ".join(f"{label} = vs {esc(when_text((deltas.get(name) or {}).get('at')))}"
                          for name, label in (("previous", "prev"), ("day", "24 h")) if deltas.get(name))
    chips = "".join(f"<span>{esc(name)} {badge(name)}</span>" for name in sources)
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">'
        f"<title>Dashboard</title><style>{CSS}</style></head><body><main>"
        f'<h1>Dashboard</h1><div class="sub"><span id="updated" data-utc="{esc(generated["utc"])}">'
        f'Last updated: {esc(generated["prague"])} (Europe/Prague)'
        f'{" · deltas: " + baseline if baseline else " · no earlier run to compare with yet"}</span>'
        ' <span id="age"></span></div><div class="sub warn" id="note"></div>'
        '<noscript><p class="sub">JavaScript is off: this is the last collector run as it was when the page loaded, '
        "without live updates and without the Projects view.</p></noscript>"
        '<nav id="tabs" hidden><a id="tab-metrics" href="#metrics">Metrics</a>'
        '<a id="tab-projects" href="#projects">Projects</a></nav>'
        # Server-rendered Metrics view: shown as is without JavaScript and until the first refresh succeeds.
        f'<div id="metrics"><div class="chips sub">{chips}</div>{"".join(parts)}</div>'
        '<div id="projects" hidden><p class="sub">loading the board…</p></div>'
        f"</main><script>{JS}</script></body></html>\n"
    )

# ---------------------------------------------------------------- entry point


def run(config, now=None, transport=http_transport):
    """Collect everything and write the outputs. Raises OSError/sqlite3.Error when they cannot be written."""
    out_dir = expand(config["output_dir"])
    www_dir = os.path.join(out_dir, "www")
    for directory in (out_dir, www_dir):
        os.makedirs(directory, mode=0o700, exist_ok=True)  # existing directories keep their modes
    started = time.monotonic()
    with open(os.path.join(out_dir, ".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("metrics-collect: another run holds the lock; nothing done")
            return 0
        now = now or datetime.now(UTC)
        fetcher = Fetcher(transport, started + RUN_BUDGET)
        store = Store(os.path.join(out_dir, "history.sqlite"))
        try:
            snapshot = collect(config, now, fetcher, store)
        finally:
            store.close()
        snapshot["run"] = {"seconds": round(time.monotonic() - started, 1), "http_requests": fetcher.requests}
        text = json.dumps(snapshot, ensure_ascii=False, indent=1) + "\n"
        write_atomic(os.path.join(out_dir, "latest.json"), text)
        write_atomic(os.path.join(www_dir, "latest.json"), text)  # what the open dashboard page polls
        write_atomic(os.path.join(www_dir, "index.html"), render_dashboard(snapshot))
    states = ", ".join(f"{name} {status['status']}" for name, status in snapshot["sources"].items())
    print(f"metrics-collect: wrote outputs in {snapshot['run']['seconds']} s, {fetcher.requests} HTTP requests; {states}")
    for name, status in snapshot["sources"].items():
        for error in status["errors"]:
            print(f"  {name}: {scrub(error)}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get("METRICS_CONFIG", DEFAULT_CONFIG_PATH))
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except (OSError, ValueError) as error:
        print(f"metrics-collect: cannot read config {args.config} ({type(error).__name__})", file=sys.stderr)
        return 2
    try:
        return run(config)
    except (OSError, sqlite3.Error) as error:
        print(scrub(f"metrics-collect: outputs could not be written ({type(error).__name__}: {error})"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
