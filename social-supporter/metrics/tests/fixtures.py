"""Shared test fixtures: a fake HTTP transport and a temp "smurf" with config, secrets, stats DB and logs."""
import copy
import gzip
import json
import os
import sqlite3
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import metrics_collect as mc  # noqa: E402

NOW = datetime(2027, 1, 2, 10, 5, tzinfo=timezone.utc)  # 11:05 in Prague
TOKEN = "EAAB-sealedbox-page-token-SECRET"
YT_KEY = "AIza-youtube-key-SECRET"
GRAPH = "https://graph.facebook.com/v27.0"
YT = "https://www.googleapis.com/youtube/v3"
INVALID_METRIC = {"error": {"message": "(#100) The value must be a valid insights metric", "code": 100}}


class FakeApi:
    """Transport stand-in. The first route whose needle occurs in the (unquoted) URL answers."""

    def __init__(self):
        self.routes, self.calls = [], []

    def set(self, needle, body, status=200):
        for route in self.routes:
            if route[0] == needle:
                route[1:] = [status, body]
                return
        self.routes.append([needle, status, body])

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        plain = urllib.parse.unquote(url)
        for needle, status, body in self.routes:
            if needle in plain:
                return status, body if isinstance(body, str) else json.dumps(body)
        return 404, json.dumps({"error": {"message": "Unsupported get request", "code": 803}})

    def urls(self, needle=""):
        return [url for url, _ in self.calls if needle in urllib.parse.unquote(url)]


def insight(name, value, total=False):
    return {"name": name, "total_value": {"value": value}} if total else \
        {"name": name, "period": "day", "values": [{"value": value - 1}, {"value": value}]}


def meta_api(api=None):
    """Routes for the sealedbox brand: page P1 with one recent post, IG account I1 with one media."""
    api = api or FakeApi()
    api.set("/P1?fields=followers_count", {"followers_count": 120, "fan_count": 118})
    api.set("/P1/insights", {"data": [insight(name, 10 + index) for index, name in enumerate(mc.FB_PAGE_METRICS)]})
    api.set("/P1/published_posts", {"data": [
        {"id": "P1_A", "created_time": "2027-01-01T08:00:00+0000", "message": "New <b>boxes</b> in stock",
         "permalink_url": "https://www.facebook.com/P1/posts/A",
         "reactions": {"data": [], "summary": {"total_count": 4}}, "comments": {"data": [], "summary": {"total_count": 1}}},
        {"id": "P1_OLD", "created_time": "2026-11-01T08:00:00+0000", "message": "too old", "shares": {"count": 9}},
    ]})
    # The three post metrics together are rejected; one by one, post_clicks stays invalid.
    api.set("/P1_A/insights?metric=post_media_view,", INVALID_METRIC, 400)
    api.set("/P1_A/insights?metric=post_media_view", {"data": [{"name": "post_media_view", "values": [{"value": 50}]}]})
    api.set("/P1_A/insights?metric=post_total_media_view_unique",
            {"data": [{"name": "post_total_media_view_unique", "values": [{"value": 40}]}]})
    api.set("/P1_A/insights?metric=post_clicks", INVALID_METRIC, 400)
    api.set("/P1_A/comments", {"data": [
        {"id": "C1", "from": {"name": "Eva <i>N</i>"}, "message": "<script>alert(1)</script> nice",
         "created_time": "2027-01-01T09:00:00+0000"}]})
    api.set("/P1/conversations", {"error": {"message": "(#200) Requires pages_messaging permission", "code": 200}}, 403)
    api.set("/I1?fields=username", {"username": "sealedbox.cz", "followers_count": 300, "media_count": 42})
    api.set("/I1/insights", {"data": [insight(name, 20 + index, total=True) for index, name in enumerate(mc.IG_ACCOUNT_METRICS)]})
    api.set("/I1/media", {"data": [
        {"id": "M1", "caption": "Unboxing", "media_type": "VIDEO", "media_product_type": "REELS",
         "permalink": "https://www.instagram.com/reel/M1/", "timestamp": "2027-01-01T10:00:00+0000",
         "like_count": 7, "comments_count": 2}]})
    api.set("/M1/insights", {"data": [{"name": name, "values": [{"value": 100 + index}]}
                                      for index, name in enumerate(mc.IG_MEDIA_METRICS)]})
    api.set("/M1/comments", {"data": [
        {"id": "IC1", "text": "love it", "username": "anna", "timestamp": "2027-01-01T11:00:00+0000",
         "replies": {"data": [{"id": "IC2", "text": "thanks!", "username": "sealedbox.cz",
                               "timestamp": "2027-01-01T12:00:00+0000"}]}}]})
    return api


def youtube_api(api=None):
    api = api or FakeApi()
    api.set("channels?part=id&forHandle=@dailylethal", {"items": [{"id": "UCdaily0000000000000000"}]})
    api.set("channels?part=snippet,statistics", {"items": [
        {"id": "UCUXWgseUFjJD3auuf9TGrIw", "snippet": {"title": "Built From Zero Labs"},
         "statistics": {"subscriberCount": "10", "viewCount": "1000", "videoCount": "2"}},
        {"id": "UCG5WkoLUH0ev1TVOPsoJJaQ", "snippet": {"title": "Hecho"},
         "statistics": {"hiddenSubscriberCount": True, "viewCount": "500", "videoCount": "1"}},
        {"id": "UCdaily0000000000000000", "snippet": {"title": "DailyLethal"},
         "statistics": {"subscriberCount": "0", "viewCount": "0", "videoCount": "0"}},
    ]})
    api.set("playlistItems?part=contentDetails&playlistId=UUUXWgseUFjJD3auuf9TGrIw",
            {"items": [{"contentDetails": {"videoId": "vid1"}}, {"contentDetails": {"videoId": "vid2"}}]})
    api.set("playlistItems?part=contentDetails&playlistId=UUG5WkoLUH0ev1TVOPsoJJaQ",
            {"error": {"code": 403, "message": f"quota exceeded for key={YT_KEY}", "errors": [{"reason": "quotaExceeded"}]}}, 403)
    api.set("playlistItems?part=contentDetails&playlistId=UUdaily0000000000000000",
            {"error": {"code": 404, "message": "not found", "errors": [{"reason": "playlistNotFound"}]}}, 404)
    api.set("videos?part=snippet,statistics", {"items": [
        {"id": "vid1", "snippet": {"title": "Older video", "publishedAt": "2026-12-20T10:00:00Z"},
         "statistics": {"viewCount": "70", "likeCount": "5", "commentCount": "1"}},
        {"id": "vid2", "snippet": {"title": "Newer <video>", "publishedAt": "2026-12-30T10:00:00Z"},
         "statistics": {"viewCount": "30", "likeCount": "2"}},
    ]})
    return api


def make_stats_db(path, exported_at="2027-01-02T10:04:00Z"):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE analytics_events (id INTEGER PRIMARY KEY, site, ts, day, visitor_hash, event, path, product_id,
                                       referrer, lang, device, target, duration_ms, qty, meta);
        CREATE TABLE stock_alerts (id INTEGER PRIMARY KEY, product_id, locale, created_at);
        CREATE TABLE export_meta (exported_at, tables);
    """)
    events = [  # site, ts, visitor, event, path, product, referrer, qty
        ("sealedbox", "2027-01-02T09:30:00.000Z", "v1", "pageview", "/", None, "", None),
        ("sealedbox", "2027-01-02T09:40:00.000Z", "v1", "pageview", "/p/<x>", None, "https://google.com", None),
        ("sealedbox", "2027-01-02T00:30:00.000Z", "v2", "pageview", "/", None, None, None),       # today, not last hour
        ("sealedbox", "2027-01-01T20:00:00.000Z", "v3", "pageview", "/", None, None, None),       # 24 h, not today
        ("sealedbox", "2026-12-28T12:00:00.000Z", "v4", "pageview", "/", None, None, None),       # 7 d only
        ("sealedbox", "2026-12-20T12:00:00.000Z", "v5", "pageview", "/", None, None, None),       # outside
        ("sealedbox", "2027-01-02T09:31:00.000Z", "v1", "product_view", "/p/a", "a", None, None),
        ("sealedbox", "2027-01-02T09:32:00.000Z", "v1", "add_to_cart", "/p/a", "a", None, 3),
        ("sealedbox", "2027-01-02T09:33:00.000Z", "v1", "add_to_cart", "/p/b", "b", None, None),
        ("sealedbox", "2027-01-02T09:34:00.000Z", "v1", "checkout_start", "/checkout", None, None, None),
        ("sealedbox", "2027-01-02T09:35:00.000Z", "v1", "order_placed", "/checkout", "a", None, 3),   # one order,
        ("sealedbox", "2027-01-02T09:35:00.000Z", "v1", "order_placed", "/checkout", "b", None, 1),   # two products
        ("sealedbox", "2027-01-02T09:36:00.000Z", "v2", "restock_alert", "/p/a", "a", None, None),
        ("sealedbox", "2027-01-02T09:39:00.000Z", "v2", "not_found", "/missing", None, None, None),
        ("sealedbox", "2027-01-02T09:39:30.000Z", "v2", "js_error", "/", None, None, None),
        ("zerooverhead", "2027-01-02T09:10:00.000Z", "z1", "pageview", "/", None, "https://news.ycombinator.com", None),
    ]
    db.executemany(
        "INSERT INTO analytics_events (site, ts, visitor_hash, event, path, product_id, referrer, qty) VALUES (?,?,?,?,?,?,?,?)", events)
    db.executemany("INSERT INTO stock_alerts (product_id, locale, created_at) VALUES (?, 'cs', ?)", [
        ("a", "2027-01-02 09:36:00"), ("a", "2027-01-02 09:37:00"), ("b", "2027-01-02 09:38:00"), ("b", "2026-11-01 09:00:00")])
    db.execute("INSERT INTO export_meta VALUES (?, 'analytics_events,stock_alerts')", (exported_at,))
    db.commit()
    db.close()


def make_nginx_logs(directory):
    """access.log, access.log.1, access.log.2.gz with in-window lines and an old access.log.3.gz."""
    os.makedirs(directory)
    line = lambda when, request, status: f'[{when} +0100] "{request}" {status} 512 rt=0.001\n'
    files = {
        "access.log": [
            line("02/Jan/2027:10:30:00", "GET / HTTP/1.1", 200),
            line("02/Jan/2027:10:31:00", "GET /app.js HTTP/1.1", 200),
            line("02/Jan/2027:10:32:00", "GET /secret HTTP/1.1", 401),
            line("02/Jan/2027:10:33:00", "GET /nope?x=1 HTTP/1.1", 404),
            line("02/Jan/2027:10:34:00", "GET /api/ping HTTP/1.1", 200),
            "garbage line\n",
        ],
        "access.log.1": [line("01/Jan/2027:15:00:00", "GET /about HTTP/1.1", 200)],
        "access.log.2.gz": [line("30/Dec/2026:10:00:00", "POST /login HTTP/1.1", 401)],
        "access.log.3.gz": [line("02/Jan/2027:10:00:00", "GET /should-be-skipped HTTP/1.1", 200)],
    }
    for name, lines in files.items():
        path = os.path.join(directory, name)
        with (gzip.open if name.endswith(".gz") else open)(path, "wt", encoding="utf-8") as handle:
            handle.writelines(lines)
        age = timedelta(days=30) if name == "access.log.3.gz" else timedelta(minutes=1)
        os.utime(path, ((NOW - age).timestamp(),) * 2)
    return os.path.join(directory, "access.log")


def make_env(root, youtube_key=False):
    """A config whose every path lives under `root`; only the sealedbox brand has a page token."""
    secrets = os.path.join(root, "meta.json")
    with open(secrets, "w", encoding="utf-8") as handle:
        json.dump({"pages": {"sealedbox": {"page_id": "P1", "ig_id": "I1", "access_token": TOKEN}}}, handle)
    os.chmod(secrets, 0o600)
    key_file = os.path.join(root, "youtube_api_key")
    if youtube_key:
        with open(key_file, "w", encoding="utf-8") as handle:
            handle.write(YT_KEY + "\n")
    stats_db = os.path.join(root, "stats.sqlite")
    make_stats_db(stats_db)
    config = copy.deepcopy(mc.DEFAULT_CONFIG)
    config["output_dir"] = os.path.join(root, "metrics")
    config["meta"]["secrets_file"] = secrets
    config["youtube"]["api_key_file"] = key_file
    config["websites"].update(stats_db=stats_db, export_command=[])
    config["websites"]["nginx_logs"][0]["access_log"] = make_nginx_logs(os.path.join(root, "nginx"))
    return config


def full_api():
    return youtube_api(meta_api())
