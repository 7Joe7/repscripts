import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

import brief_data
import hype
import notes
import youtube

EN, ES = (c["channel_id"] for c in brief_data.CHANNELS)
UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)
TODAY = NOW.astimezone(brief_data.PRAGUE).date()
YESTERDAY = dt.date(2026, 12, 29)

IDEAS = '''# Topic Ideas
Shown in every brief.

## Scheduled
- 1 Jan: "Why Doing Nothing Can Exhaust a Robot" (motor holding current, follows the PWM video; hook). Electronics.
- 2 Jan: Quadrantids, "Why You See None, Then Three" (Poisson process). Peak 4 Jan ~04:25 CET.

## Queue
- "How Do You Catch a Falling Skyscraper?" Starship booster and ship catch, feedback control. More.
- "How Does CRISPR Know Where to Cut?" (decision on in-body CRISPR due by 10 Mar).
- Relatable Chain Rule redo (the old version was rejected).
- CPU vs GPU on the inside (Josef liked it). Catch ideas: "A CPU Is a Genius"; more.

## Parked
- Honeypots: "Would You Be Able to Resist?" (Josef, 30 Dec). Long note.
'''

CALENDAR = '''# Calendar
Format: date | event | concept | publish window

- 4 Jan 2027 (peak ~04:25 CET) | Quadrantids meteor shower | Poisson process | 1-2 Jan
- 6-9 Jan 2027 | CES 2027 | pick a concept | before
- 27 Jan 2027 | Starship launch | feedback control | 2-3 days before
- by 10 Mar 2027 | CRISPR decision | gene editing | a few days before
- sometime in spring | Mystery | unknown | unknown
'''

PLAN = '''# Plan
## Assignment
| Subject | Eligible |
## Treated videos (3)
| Subject | Video ID | Title |
|---|---|---|
| Bio | [aaaaaaaaaaa](https://www.youtube.com/watch?v=aaaaaaaaaaa) | A |
| Bio | [-MT_02WERfM](https://www.youtube.com/watch?v=-MT_02WERfM) | B |
| Bio | [_N0MzUKzGJo](https://www.youtube.com/watch?v=_N0MzUKzGJo) | C |
## Control videos (1)
| Bio | [ccccccccccc](https://www.youtube.com/watch?v=ccccccccccc) | D |
## Sample titles
Video ID: ddddddddddd
'''

LOG = '''# Log
## Treated videos (3)
- `aaaaaaaaaaa` (Bio): A
- `-MT_02WERfM` (Bio): B
- `_N0MzUKzGJo` (Bio): C
## Control videos (1 — untouched)
- `ccccccccccc` (Bio): D
## Thumbnails set (Prague time, CET)
| Video ID | Subject | Set at (CET) | Concept |
|---|---|---|---|
| `aaaaaaaaaaa` | Bio | 2026-12-30 12:54:51 CET | X |
## Skipped treated videos (1 — not set)
- `-MT_02WERfM` (Bio): Failed readability.
'''


def ago(**kwargs):
    return (NOW - dt.timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeYouTube:
    """Answers every resource().list() from one handler: handler(method, kwargs) -> response."""

    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def __getattr__(self, resource):
        def make(**kwargs):
            def execute(num_retries=0):
                self.calls.append((f"{resource}.list", kwargs))
                return self.handler(f"{resource}.list", kwargs)
            return SimpleNamespace(execute=execute)
        return lambda: SimpleNamespace(list=make)


def video(vid, views, published, **extra):
    return {"id": vid,
            "snippet": {"title": f"Title {vid}", "publishedAt": published,
                        "channelId": extra.get("channel", "ch"), "channelTitle": "Ch"},
            "statistics": {"viewCount": str(views), "likeCount": "3", "commentCount": "1"},
            "status": {"uploadStatus": "processed", "privacyStatus": "public", "madeForKids": False,
                       "selfDeclaredMadeForKids": False, **extra.get("status", {})},
            "contentDetails": extra.get("details", {})}


def comment(cid, published, text="hi"):
    return {"id": cid, "snippet": {"authorDisplayName": "@a", "textDisplay": text, "publishedAt": published}}


def thread(cid, published, vid="v1", replies=(), total=None):
    return {"snippet": {"videoId": vid, "topLevelComment": comment(cid, published),
                        "totalReplyCount": len(replies) if total is None else total},
            "replies": {"comments": list(replies)}}


def channel_handler(channel_id, videos, threads):
    def handler(method, kwargs):
        if method == "channels.list":
            return {"items": [{"id": channel_id, "snippet": {"title": "T"},
                               "statistics": {"viewCount": "1000", "subscriberCount": "50", "videoCount": "2"},
                               "contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}]}
        if method == "playlistItems.list":
            return {"items": [{"contentDetails": {"videoId": v["id"]}} for v in videos]}
        if method == "videos.list":
            return {"items": videos}
        if method == "commentThreads.list":
            if isinstance(threads, Exception):
                raise threads
            return {"items": threads}
        raise AssertionError(f"unexpected call {method}")
    return handler


def daily_views(recent, baseline, last=YESTERDAY):
    """30 days ending `last`; `recent` is oldest first."""
    views = [baseline] * 23 + list(recent)
    return {last - dt.timedelta(days=29 - i): v for i, v in enumerate(views)}


class WikipediaTests(unittest.TestCase):
    def score(self, recent, baseline=100):
        return hype.score_pageviews(daily_views(recent, baseline), YESTERDAY)

    def test_score_boundaries(self):
        for level, expected in ((129, 0), (130, 1), (299, 1), (301, 2)):
            with self.subTest(level=level):
                self.assertEqual(self.score([level] * 7)["score"], expected)

    def test_ratio_of_exactly_three_without_spike_scores_one(self):
        result = self.score([310, 310, 310, 310, 290, 285, 285])
        self.assertEqual((result["ratio"], result["spike"], result["score"]), (3.0, False, 1))

    def test_spike_in_last_three_days_scores_two(self):
        result = self.score([100, 100, 100, 100, 100, 300, 100])
        self.assertLess(result["ratio"], 1.3)
        self.assertEqual((result["spike"], result["score"]), (True, 2))

    def test_older_spike_does_not_count(self):
        result = self.score([100, 100, 100, 300, 100, 100, 100])
        self.assertEqual((result["spike"], result["score"]), (False, 0))

    def test_window_follows_lagging_data_but_not_stale_data(self):
        late = daily_views([100] * 7, 100, YESTERDAY - dt.timedelta(days=2))
        self.assertEqual(hype.score_pageviews(late, YESTERDAY)["data_through"], "2026-12-27")
        stale = daily_views([100] * 7, 100, YESTERDAY - dt.timedelta(days=4))
        with self.assertRaises(ValueError):
            hype.score_pageviews(stale, YESTERDAY)

    def test_thin_data_is_not_scored(self):
        daily = {d: v for d, v in daily_views([100] * 7, 100).items() if d > dt.date(2026, 12, 20)}
        with self.assertRaises(ValueError):
            hype.score_pageviews(daily, YESTERDAY)

    def signal(self, urlopen, wiki_map=None, query="CES 2027"):
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep"), \
                mock.patch.object(hype, "backoff_left", 120):
            return hype.wikipedia_signal({"label": query, "query": query}, wiki_map or {}, YESTERDAY)

    def test_resolves_article_and_sends_user_agent(self):
        requests = []

        def urlopen(request, timeout):
            requests.append(request)
            if "opensearch" in request.full_url:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["search"][0]
                body = [query, {"CES trade fair": ["CES Mixed"], "CES trade": ["CES A/B & C"]}.get(query, [])]
            elif "pageprops" in request.full_url:
                props = {"pageprops": {"disambiguation": ""}} if "titles=CES+Mixed" in request.full_url else {}
                body = {"query": {"pages": [props]}}
            else:
                body = {"items": [{"timestamp": f"{d:%Y%m%d}00", "views": v}
                                  for d, v in daily_views([200] * 7, 100).items()]}
            return io.BytesIO(json.dumps(body).encode())

        result = self.signal(urlopen, query="CES trade fair")
        self.assertEqual((result["article"], result["matched_on"], result["score"]), ("CES A/B & C", "CES trade", 1))
        self.assertIn("/user/CES_A%2FB_%26_C/daily/", requests[-1].full_url)
        self.assertIn("profile=strict", requests[0].full_url)
        self.assertTrue(all("brief-data" in r.get_header("User-agent") for r in requests))

    def test_rate_limit_waits_as_asked_then_gives_up_when_the_budget_is_spent(self):
        limited = urllib.error.HTTPError("u", 429, "slow down", {"Retry-After": "40"}, None)
        with mock.patch.object(hype, "backoff_left", 120), mock.patch("time.sleep") as sleep:
            with mock.patch("urllib.request.urlopen", side_effect=[limited, io.BytesIO(b"[1]")]):
                self.assertEqual(hype.http_get_json("http://x"), [1])
            self.assertIn(mock.call(40), sleep.call_args_list)
            with mock.patch("urllib.request.urlopen", side_effect=limited) as urlopen:
                with self.assertRaises(urllib.error.HTTPError):
                    hype.http_get_json("http://x")
            self.assertEqual(urlopen.call_count, 2)  # 80 s left: one 40 s wait, then no room for 80

    def test_unresolved_article_and_api_failure_give_null_score(self):
        nothing = self.signal(lambda r, timeout: io.BytesIO(b'["x", []]'), query="Unknown")
        self.assertEqual((nothing["status"], nothing["score"]), ("unavailable", None))
        self.assertIn("--wiki", nothing["error"])

        def broken(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 503, "down", {}, None)
        failed = self.signal(broken, {"ces 2027": "CES"})
        self.assertEqual((failed["status"], failed["score"], failed["article"]), ("unavailable", None, "CES"))
        self.assertIn("503", failed["error"])


class ArticleMatchTests(unittest.TestCase):
    REDIRECTS = {"Mean": "Average", "CPU": "Central processing unit", "GPU": "Graphics processing unit",
                 "Carlsen": "Carlsen", "Starship": "Starship", "Chain Rule": "Chain rule",
                 "Nature vs nurture": "Nature versus nurture", "Cats vs dogs": "Cat"}

    def signal(self, label, query=None, wiki_map=None):
        """The signal with a fake search; pageviews always answer."""
        def get(url):
            if "opensearch" in url:
                text = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["search"][0]
                return [text, [self.REDIRECTS[text]] if text in self.REDIRECTS else []]
            if "pageprops" in url:
                return {"query": {"pages": [{}]}}
            return {"items": [{"timestamp": f"{d:%Y%m%d}00", "views": v}
                              for d, v in daily_views([100] * 7, 100).items()]}
        with mock.patch.object(hype, "http_get_json", side_effect=get):
            return hype.wikipedia_signal({"label": label, "query": query or label}, wiki_map or {}, YESTERDAY)

    def test_default_map(self):
        for label, query, article in (
                ("CES 2027", None, "Consumer Electronics Show"),
                ("Honeypots", None, "Honeypot (computing)"),
                ("Mean/Median & Variance", None, "Median"),
                ("Why Doing Nothing Can Exhaust a Robot", "something else", "Electric motor"),
                ("Another title", "motor holding current", "Electric motor"),
                ("How Do You Catch a Falling Skyscraper?", "something else", "SpaceX Starship"),
                ("Another title", "Starship booster and ship catch", "SpaceX Starship"),
                ("Starship launch from Florida", None, "SpaceX Starship")):
            with self.subTest(label=label):
                result = self.signal(label, query)
                self.assertEqual((result["status"], result["article"], result["matched_on"]),
                                 ("ok", article, "default map"))

    def test_given_article_beats_the_default_map_and_the_checks(self):
        self.assertEqual(self.signal("CES 2027", wiki_map={"ces 2027": "Other"})["article"], "Other")
        given = self.signal("CPU vs GPU", wiki_map={"cpu vs gpu": "Graphics processing unit"})
        self.assertEqual((given["status"], given["matched_on"]), ("ok", "given"))

    def test_one_sided_and_loose_matches_are_unavailable(self):
        for query in ("CPU vs GPU on the inside", "Carlsen vs Kasparov vs Fischer", "Cats vs dogs",
                      "Mean", "Mean & Variance", "Starship booster and heat shield"):
            with self.subTest(query=query):
                result = self.signal(query)
                self.assertEqual((result["status"], result["score"], result["article"]),
                                 ("unavailable", None, None))
                self.assertIn("--wiki", result["error"])

    def test_good_matches_are_kept(self):
        for query, article in (("Nature vs nurture", "Nature versus nurture"), ("Chain Rule", "Chain rule"),
                               ("CPU", "Central processing unit")):
            with self.subTest(query=query):
                self.assertEqual(self.signal(query)["article"], article)


class HypeTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(hype, "http_get_json", side_effect=urllib.error.URLError("offline"))
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.dict(sys.modules, {"pytrends": None, "pytrends.request": None})
        patch.start()
        self.addCleanup(patch.stop)

    def gather(self, handler, topics, cap):
        yt, quota, errors = FakeYouTube(handler), youtube.Quota(), []
        results = hype.gather(topics, wiki_map={}, report_date=TODAY, since=NOW - dt.timedelta(days=7),
                              now=NOW, yt=yt, yt_missing=None, quota=quota, max_youtube=cap, errors=errors)
        return results, quota, errors, yt

    @staticmethod
    def topics(n, parked=()):
        return [{"label": f"t{i}", "query": f"t{i}", "source": "x", "parked": i in parked} for i in range(n)]

    def test_quota_cap_puts_parked_topics_last(self):
        results, quota, _, _ = self.gather(lambda m, k: {"items": []}, self.topics(4, parked={0}), 2)
        self.assertEqual([r["youtube_velocity"]["status"] for r in results],
                         ["skipped: quota cap", "ok", "ok", "skipped: quota cap"])
        self.assertEqual(quota.report(), {"calls": {"search.list": 2}, "estimated_units": 200})
        self.assertTrue(all("wikipedia" in r for r in results))

    def test_exhausted_quota_stops_further_searches(self):
        def handler(method, kwargs):
            raise RuntimeError("403 quotaExceeded")
        results, _, _, yt = self.gather(handler, self.topics(3), 3)
        self.assertEqual(len(yt.calls), 1)
        self.assertEqual({r["youtube_velocity"]["status"] for r in results}, {"unavailable"})

    def test_velocity_breakouts_and_hidden_subscribers(self):
        def handler(method, kwargs):
            if method == "search.list":
                return {"items": [{"id": {"videoId": v}} for v in ("big", "small", "hidden")]}
            if method == "videos.list":
                return {"items": [video("big", 48_000, ago(hours=24), channel="c1"),
                                  video("small", 12_000, ago(hours=48), channel="c2"),
                                  video("hidden", 10_000, ago(hours=100), channel="c3")]}
            return {"items": [{"id": "c1", "statistics": {"subscriberCount": "10000"}},
                              {"id": "c2", "statistics": {"subscriberCount": "9999"}},
                              {"id": "c3", "statistics": {"hiddenSubscriberCount": True, "subscriberCount": "0"}}]}
        results, quota, _, _ = self.gather(handler, self.topics(1), 1)
        velocity = results[0]["youtube_velocity"]
        self.assertEqual([v["video_id"] for v in velocity["top_videos"]], ["big", "small", "hidden"])
        self.assertAlmostEqual(velocity["top_videos"][0]["views_per_hour"], 2000, delta=2)
        self.assertEqual([v["video_id"] for v in velocity["small_channel_breakouts"]], ["small"])
        self.assertEqual(velocity["breakout_unknown_subscribers"][0]["subscribers_note"], "hidden")
        self.assertEqual(quota.report()["estimated_units"], 102)

    def test_markdown_lists_only_breakouts_in_the_top_videos(self):
        def handler(method, kwargs):
            if method == "search.list":
                return {"items": [{"id": {"videoId": f"v{i}"}} for i in range(12)]}
            if method == "videos.list":
                return {"items": [video(f"v{i}", 90_000 - i * 1000, ago(hours=24), channel=f"c{i}")
                                  for i in range(12)]}
            return {"items": [{"id": f"c{i}", "statistics": {"hiddenSubscriberCount": True} if i == 1 else
                               {"subscriberCount": "50000" if i == 0 else "10"}} for i in range(12)]}
        results, _, _, _ = self.gather(handler, self.topics(1), 1)
        self.assertEqual(len(results[0]["youtube_velocity"]["small_channel_breakouts"]), 10)
        listed = [line for line in brief_data.render_hype({"topics": results}) if line.startswith("  - ")]
        self.assertEqual(len(listed), 4)  # v0 is a big channel
        self.assertIn("subscriber count hidden: Title v1", listed[0])
        for line, vid in zip(listed[1:], ("v2", "v3", "v4")):
            self.assertIn(f"Small-channel breakout: Title {vid} ", line)

    def test_unscored_signals_stay_null(self):
        results, _, errors, _ = self.gather(lambda m, k: {"items": []}, self.topics(1), 1)
        topic = results[0]
        self.assertIsNone(topic["youtube_velocity_score"])
        self.assertEqual(topic["youtube_velocity_note"], "no numeric threshold in hype-scoring.md")
        self.assertIsNone(topic["gap_score"])
        self.assertEqual(topic["google_trends"]["status"], "unavailable")
        self.assertEqual(topic["x_volume"]["status"], "unavailable")
        self.assertIn("pytrends", topic["google_trends"]["error"])
        self.assertNotIn("hype:google_trends", [e["source"] for e in errors])

    def test_trends_failure_is_an_error_and_is_not_retried(self):
        with mock.patch.object(hype, "trends_signal", side_effect=RuntimeError("429")) as trends:
            results, _, errors, _ = self.gather(lambda m, k: {"items": []}, self.topics(3), 0)
        self.assertEqual(trends.call_count, 1)
        self.assertEqual({r["google_trends"]["error"] for r in results}, {"RuntimeError: 429"})
        self.assertIn("hype:google_trends", [e["source"] for e in errors])


class NotesTests(unittest.TestCase):
    def test_topic_labels_queries_and_parked(self):
        topics = notes.parse_topic_ideas(IDEAS)
        self.assertEqual([(t["label"], t["query"]) for t in topics], [
            ("Why Doing Nothing Can Exhaust a Robot", "motor holding current"),
            ("Quadrantids", "Quadrantids"),
            ("How Do You Catch a Falling Skyscraper?", "Starship booster and ship catch"),
            ("How Does CRISPR Know Where to Cut?", "How Does CRISPR Know Where to Cut"),
            ("Relatable Chain Rule redo", "Chain Rule"),
            ("CPU vs GPU on the inside", "CPU vs GPU on the inside"),
            ("Honeypots", "Honeypots")])
        self.assertEqual([t["parked"] for t in topics], [False] * 6 + [True])

    def upcoming(self, *day):
        today = dt.date(*day)
        events, unparsed = notes.parse_events(CALENDAR, today)
        self.assertEqual(len(unparsed), 1)
        return [(e["event"], e["days_until"]) for e in notes.events_in_window(events, today)]

    def test_event_window(self):
        self.assertEqual(self.upcoming(2026, 12, 30), [("Quadrantids meteor shower", 5), ("CES 2027", 7)])
        # Both ends are inclusive, and a range counts while any day of it is left.
        self.assertEqual(self.upcoming(2027, 1, 6), [("CES 2027", 0), ("Starship launch", 21)])
        self.assertEqual(self.upcoming(2027, 1, 9), [("CES 2027", 0), ("Starship launch", 18)])
        self.assertEqual(self.upcoming(2027, 1, 10), [("Starship launch", 17)])
        self.assertEqual(self.upcoming(2027, 2, 16), [])
        self.assertEqual(self.upcoming(2027, 2, 17), [("CRISPR decision", 21)])

    def test_event_dates(self):
        today = dt.date(2026, 12, 30)
        for text, expected in {
            "30 Dec 2026 - 2 Jan 2027": ("2026-12-30", "2027-01-02", False),
            "30 Dec – 2 Jan 2027": ("2026-12-30", "2027-01-02", False),
            "3 January": ("2027-01-03", "2027-01-03", False),
            "by 10 Mar 2027": ("2027-03-10", "2027-03-10", True),
        }.items():
            with self.subTest(text=text):
                start, end, deadline = notes.parse_event_date(text, today)
                self.assertEqual((start.isoformat(), end.isoformat(), deadline), expected)
        for text in ("31 Feb 2027", "Q1 2027", "2027"):
            self.assertIsNone(notes.parse_event_date(text, today))

    def test_thumbnail_plan_and_log(self):
        result = notes.parse_experiment(PLAN, LOG)
        self.assertEqual(result["treated"], {"count": 3, "ids": ["aaaaaaaaaaa", "-MT_02WERfM", "_N0MzUKzGJo"]})
        self.assertEqual(result["control"], {"count": 1, "ids": ["ccccccccccc"]})
        self.assertEqual(result["thumbnails_set"],
                         [{"video_id": "aaaaaaaaaaa", "set_at": "2026-12-30 12:54:51 CET"}])
        self.assertEqual([s["video_id"] for s in result["thumbnails_skipped"]], ["-MT_02WERfM"])
        self.assertIn("Failed readability", result["thumbnails_skipped"][0]["reason"])
        self.assertEqual(result["thumbnails_pending"], ["_N0MzUKzGJo"])
        self.assertEqual(result["warnings"], [])

    def test_thumbnail_plan_without_log(self):
        result = notes.parse_experiment(PLAN, None)
        self.assertEqual(result["treated"]["count"], 3)
        self.assertIsNone(result["thumbnails_set"])


class CommentTests(unittest.TestCase):
    def test_first_run_uses_cutoff_and_later_runs_use_seen_ids(self):
        fetched = [{"comment_id": "old", "published_at": ago(days=30)},
                   {"comment_id": "new", "published_at": ago(days=1)}]
        since = NOW - dt.timedelta(days=7)
        self.assertEqual([c["comment_id"] for c in youtube.select_new(fetched, None, since)], ["new"])
        self.assertEqual([c["comment_id"] for c in youtube.select_new(fetched, {"new"}, since)], ["old"])
        self.assertEqual(youtube.select_new(fetched, {"new", "old"}, since), [])

    def test_fetches_full_reply_list_when_inline_replies_are_partial(self):
        def handler(method, kwargs):
            if method == "commentThreads.list":
                return {"items": [thread("t", ago(days=9), replies=[comment("r1", ago(days=8))], total=2)]}
            self.assertEqual(kwargs["parentId"], "t")
            return {"items": [comment("r1", ago(days=8)), comment("r2", ago(hours=1))]}
        found = youtube.fetch_comments(FakeYouTube(handler), youtube.Quota(), EN, self.fail)
        self.assertEqual([(c["comment_id"], c["is_reply"], c["video_id"]) for c in found],
                         [("t", False, "v1"), ("r1", True, "v1"), ("r2", True, "v1")])


SCOPED = SimpleNamespace(scopes=["https://www.googleapis.com/auth/yt-analytics.readonly"])
ENABLE_URL = "https://console.developers.google.com/apis/api/youtubereporting.googleapis.com/overview?project=288639268373"


class FakeAnalytics:
    """reports().query() answering from handler(kwargs) -> rows."""

    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def reports(self):
        return self

    def query(self, **kwargs):
        def execute(num_retries=0):
            self.calls.append(kwargs)
            return {"columnHeaders": [{"name": n} for n in ("video", *kwargs["metrics"].split(","))],
                    "rows": self.handler(kwargs)}
        return SimpleNamespace(execute=execute)


class DisabledError(Exception):
    """Like googleapiclient's HttpError: long text, JSON body in .content."""
    content = json.dumps({"error": {"code": 403, "details": [
        {"reason": "SERVICE_DISABLED", "metadata": {"activationUrl": ENABLE_URL}}]}}).replace("=", "\\u003d").encode()

    def __str__(self):
        return "<HttpError 403 " + "x" * 400


class FakeReporting:
    """The Reporting API and its downloads. Every list has two pages; `calls` names each request."""

    def __init__(self, types=("other_a1", "channel_reach_basic_a1"), jobs=(), reports=(), error=None):
        self.types = [t if isinstance(t, dict) else {"id": t} for t in types]
        self.job_list, self.report_list, self.error = list(jobs), list(reports), error
        self.calls, self.downloads = [], []

    def _list(self, name, key, items):
        def make(pageToken=None, **kwargs):
            def execute(num_retries=0):
                self.calls.append(name)
                if self.error:
                    raise self.error
                return {key: items[1:]} if pageToken else {key: items[:1], "nextPageToken": "2"}
            return SimpleNamespace(execute=execute)
        return make

    def reportTypes(self):
        return SimpleNamespace(list=self._list("types", "reportTypes", self.types))

    def jobs(self):
        def create(body):
            def execute(num_retries=0):
                self.calls.append("create")
                self.job_list.append({"id": f"job{len(self.job_list)}", "createTime": "2026-12-30T10:00:00Z", **body})
                return self.job_list[-1]
            return SimpleNamespace(execute=execute)
        # No delete(): calling it would fail the test.
        return SimpleNamespace(
            list=self._list("jobs", "jobs", self.job_list), create=create,
            reports=lambda: SimpleNamespace(list=self._list("reports", "reports", self.report_list)))

    def get(self, url, timeout, allow_redirects):
        self.downloads.append(url)
        body = next(r["body"] for r in self.report_list if r["downloadUrl"] == url)
        return SimpleNamespace(status_code=200 if body is not None else 500, content=(body or "").encode())


REACH_JOB = {"id": "j", "reportTypeId": "channel_reach_basic_a1", "createTime": "2026-12-30T10:00:00Z"}


def reach_report(day, rows, created="2027-01-20T00:00:00Z", url=None):
    """A report for one Pacific day; rows are (video, impressions, ctr), or None for a failing download."""
    header = "date,channel_id,video_id,video_thumbnail_impressions,video_thumbnail_impressions_ctr\n"
    body = None if rows is None else header + "".join(
        f"{day.replace('-', '')},ch,{v},{n},{ctr}\n" for v, n, ctr in rows)
    rid = f"{day}/{created}"
    return {"id": rid, "startTime": f"{day}T08:00:00Z", "createTime": created, "body": body,
            "downloadUrl": url or f"https://youtubereporting.googleapis.com/v1/media/{rid}?alt=media"}


class AnalyticsTests(unittest.TestCase):
    VIDEOS = {"a": {"published_at": "2026-11-05T02:00:00Z"}, "b": {"published_at": "2026-12-01T00:00:00Z"}}

    def fetch(self, handler, videos=None):
        api, quota, errors = FakeAnalytics(handler), youtube.Quota(), []

        def fail(e):
            errors.append(str(e))
            return {"status": "unavailable", "error": str(e)}
        with mock.patch.object(youtube, "build_service", return_value=api):
            result = youtube.fetch_analytics(SCOPED, quota, videos or self.VIDEOS, YESTERDAY, fail)
        return result, api, quota, errors

    def test_no_api_call_without_analytics_scope(self):
        base = "https://www.googleapis.com/auth/"
        creds = SimpleNamespace(scopes=[base + s for s in ("youtube", "youtube.upload", "youtube.readonly")])
        with mock.patch.object(youtube, "build_service") as build:
            self.assertEqual(youtube.fetch_analytics(creds, youtube.Quota(), self.VIDEOS, YESTERDAY,
                                                     self.fail)["status"], "unavailable")
            self.assertEqual(youtube.fetch_reporting(creds, youtube.Quota(), self.fail)["status"], "unavailable")
            build.assert_not_called()

    def test_two_windows_with_supported_metrics_only(self):
        result, api, quota, errors = self.fetch(lambda k: [["a", 10, 20, 45.5]])
        self.assertEqual([(c["startDate"], c["endDate"]) for c in api.calls],
                         [("2026-12-23", "2026-12-29"), ("2026-11-04", "2026-12-29")])
        self.assertEqual({c["metrics"] for c in api.calls}, {"views,estimatedMinutesWatched,averageViewPercentage"})
        for window in ("last_7_days", "since_upload"):  # b has no row, so it is absent
            self.assertEqual(result[window]["videos"], {"a": {
                "views": 10, "estimated_minutes_watched": 20, "average_view_percentage": 45.5}})
        self.assertEqual(quota.report(), {"calls": {"youtubeAnalytics.reports.query": 2}, "estimated_units": 0})
        self.assertEqual(errors, [])

    def test_either_window_may_fail_alone(self):
        for start, failed, good in (("2026-12-23", "last_7_days", "since_upload"),
                                    ("2026-11-04", "since_upload", "last_7_days")):
            def handler(kwargs):
                if kwargs["startDate"] == start:
                    raise RuntimeError("boom")
                return [["a", 10, 20, 45.5]]
            with self.subTest(failed=failed):
                result, _, _, errors = self.fetch(handler)
                self.assertEqual((result["status"], result[failed]["status"], result[good]["status"]),
                                 ("ok", "unavailable", "ok"))
                self.assertEqual(errors, ["boom"])
                self.assertIn("unavailable", brief_data.render_analytics(result))

    def test_more_than_200_videos_are_split(self):
        videos = {f"v{i}": {"published_at": "2026-12-01T00:00:00Z"} for i in range(450)}
        result, api, _, _ = self.fetch(
            lambda k: [[v, 1, 1, 50] for v in k["filters"][len("video=="):].split(",")], videos)
        self.assertEqual([len(c["filters"].split(",")) for c in api.calls], [200, 200, 50] * 2)
        self.assertEqual(set(result["since_upload"]["videos"]), set(videos))

    def test_view_percentage_is_weighted_by_views_with_a_plain_median(self):
        rows = {v: {"views": n, "average_view_percentage": p}
                for v, n, p in (("a", 90, 10), ("b", 5, 50), ("c", 5, 90), ("d", 0, 0))}
        self.assertEqual(youtube.pooled_view_percentage(rows, ["a", "b", "c", "d", "missing"]),
                         {"weighted": 16, "median": 50, "views": 100, "videos": 3})
        self.assertIsNone(youtube.pooled_view_percentage(rows, ["d", "missing"]))


class ReportingTests(unittest.TestCase):
    def fetch(self, api, changed=None):
        self.errors, self.quota = [], youtube.Quota()

        def fail(e):
            self.errors.append(e if isinstance(e, str) else youtube.describe(e))
            return {"status": "unavailable", "error": self.errors[-1]}
        with mock.patch.object(youtube, "build_service", return_value=api), \
                mock.patch.object(youtube, "authorized_session", return_value=api):
            return youtube.fetch_reporting(SCOPED, self.quota, fail, changed)

    def test_job_is_created_once_and_pending_is_not_an_error(self):
        api = FakeReporting()
        first, second = self.fetch(api), self.fetch(api)
        self.assertEqual(api.calls.count("create"), 1)
        for result, created in ((first, True), (second, False)):
            self.assertEqual((result["status"], result["note"]), ("pending", "job created 2026-12-30"))
            self.assertEqual(result["job"], {"id": "job0", "report_type": "channel_reach_basic_a1",
                                             "created_at": "2026-12-30T10:00:00Z", "created_this_run": created})
        self.assertEqual(self.errors, [])
        self.assertEqual(brief_data.render_reporting(second),
                         "- Impressions and CTR: pending (job created 2026-12-30)")

    def test_existing_job_on_the_second_page_is_reused(self):
        api = FakeReporting(jobs=[{"id": "x", "reportTypeId": "other_a1"}, REACH_JOB])
        self.assertEqual(self.fetch(api)["job"]["id"], "j")
        self.assertNotIn("create", api.calls)

    def test_report_type_fallback(self):
        old = {"id": "channel_reach_basic_a1", "deprecateTime": "2026-01-01T00:00:00Z"}
        for types, expected in (((old, "channel_reach_combined_a1"), "channel_reach_combined_a1"),
                                ((old, "channel_reach_basic_a2"), "channel_reach_basic_a2")):
            self.assertEqual(self.fetch(FakeReporting(types=types))["job"]["report_type"], expected)
        api = FakeReporting(types=(old, "channel_basic_a2"))
        self.assertEqual(self.fetch(api)["status"], "unavailable")
        self.assertNotIn("create", api.calls)

    def test_aggregation_windows_and_backfill(self):
        reports = [reach_report(f"2026-12-{d}", [("a", 100, 0.02)]) for d in range(22, 30)]
        reports += [reach_report("2026-12-30", [("a", 999, 0.9)], created="2027-01-01T00:00:00Z"),
                    reach_report("2026-12-30", [("a", 300, 0.06), ("b", 10, 0.5), ("c", 0, "")],
                                 created="2027-01-01T00:00:00.5Z"),
                    reach_report("2026-12-30", [("a", 888, 0.8)], created="2026-12-31T00:00:00Z")]
        api = FakeReporting(jobs=[REACH_JOB], reports=reports)
        result = self.fetch(api, dt.date(2026, 12, 30))
        self.assertEqual(self.errors, [])
        self.assertEqual(len(api.downloads), 9)  # one per day, both pages, no superseded report
        week, everything, since = (result[k] for k in ("last_7_days", "all_available", "since_thumbnail_change"))
        self.assertEqual((week["start"], week["end"], len(week["days"])), ("2026-12-24", "2026-12-30", 7))
        self.assertEqual(week["videos"]["a"]["impressions"], 900)
        self.assertAlmostEqual(week["videos"]["a"]["ctr"], (600 * 0.02 + 300 * 0.06) / 900)
        self.assertEqual((everything["start"], everything["videos"]["a"]["impressions"]), ("2026-12-22", 1100))
        self.assertEqual((since["days"], set(since["videos"])), (["2026-12-30"], {"a", "b"}))
        self.assertEqual(result["reports"][0]["id"], "2026-12-30/2027-01-01T00:00:00.5Z")
        self.assertIn("1,110", brief_data.render_reporting(result))
        self.assertEqual(self.quota.report()["estimated_units"], 0)

    def test_combined_report_rows_add_up_per_video(self):
        api = FakeReporting(jobs=[REACH_JOB], reports=[reach_report("2026-12-30", [("a", 100, 4), ("a", 300, 8)])])
        self.assertEqual(self.fetch(api)["all_available"]["videos"], {"a": {"impressions": 400, "ctr": 7}})

    def test_failed_download_loses_only_its_day(self):
        api = FakeReporting(jobs=[REACH_JOB], reports=[
            reach_report("2026-12-29", [("a", 1, 1)]), reach_report("2026-12-30", None)])
        result = self.fetch(api)
        self.assertEqual((result["status"], result["missing_days"]), ("ok", ["2026-12-30"]))
        self.assertEqual(len(self.errors), 1)

    def test_downloads_stop_after_repeated_failures(self):
        api = FakeReporting(jobs=[REACH_JOB], reports=[reach_report(f"2026-12-{d}", None) for d in range(10, 20)])
        result = self.fetch(api)
        self.assertEqual((result["status"], result["job"]["id"], len(result["missing_days"])), ("unavailable", "j", 10))
        self.assertEqual(len(api.downloads), 3)

    def test_only_google_https_urls_are_downloaded(self):
        for url in ("http://youtubereporting.googleapis.com/x", "https://evil.com/x", "https://evilgoogle.com/x",
                    "https://google.com.evil.com/x", "https://google.com@evil.com/x"):
            with self.subTest(url=url):
                api = FakeReporting(jobs=[REACH_JOB], reports=[reach_report("2026-12-30", [("a", 1, 1)], url=url)])
                self.assertEqual(self.fetch(api)["status"], "unavailable")
                self.assertEqual(api.downloads, [])

    def test_disabled_api_gives_the_whole_enable_url(self):
        result = self.fetch(FakeReporting(error=DisabledError()))
        self.assertEqual((result["status"], result["enable_url"]), ("unavailable", ENABLE_URL))
        self.assertTrue(result["error"].endswith(ENABLE_URL))
        self.assertEqual(self.errors, [result["error"]])
        # The same URL when it is only in the message text.
        text = RuntimeError(f"{'x' * 400} Enable it by visiting {ENABLE_URL} then retry.")
        self.assertEqual(youtube.activation_url(text), ENABLE_URL)
        self.assertIsNone(youtube.activation_url(RuntimeError("quotaExceeded")))


class ExperimentTests(unittest.TestCase):
    """PLAN and LOG with made-up channel data."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, text in (("PLAN_PATH", PLAN), ("LOG_PATH", LOG)):
            path = Path(tmp.name, name)
            path.write_text(text)
            patch = mock.patch.object(brief_data, name, str(path))
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def gather(reporting, analytics):
        return brief_data.gather_experiment(
            [{"channel_id": EN, "reporting": reporting, "analytics": analytics}], [])

    @staticmethod
    def analytics(start, end):
        return {"status": "ok", "last_7_days": {"status": "ok", "start": start, "end": end, "videos": {
            v: {"views": n, "average_view_percentage": p}
            for v, n, p in (("aaaaaaaaaaa", 30, 40), ("-MT_02WERfM", 10, 80), ("ccccccccccc", 5, 30))}},
            "since_upload": {"status": "unavailable", "error": "boom"}}

    def test_view_percentage_stands_in_while_reports_are_pending(self):
        result = self.gather({"status": "pending", "note": "job created 2026-12-30"},
                             self.analytics("2026-12-28", "2027-01-03"))
        self.assertEqual((result["measure"], result["ctr"]["status"]), ("average_view_percentage", "pending"))
        found = result["average_view_percentage"]
        self.assertEqual(found["treated"], {"weighted": 50, "median": 60, "views": 40, "videos": 2})
        self.assertEqual(found["period"], "partly before the thumbnail change")
        text = "\n".join(brief_data.render_experiment(result))
        self.assertIn("CTR: pending (job created 2026-12-30)", text)
        self.assertIn("treated 50.0 (median 60.0, 2 videos), control 30.0", text)

    def test_ctr_prefers_days_since_the_change(self):
        def window(start, end, *videos):
            return {"start": start, "end": end, "videos": {v: {"impressions": 100, "ctr": c} for v, c in videos}}
        both = (("aaaaaaaaaaa", 5), ("ccccccccccc", 4))
        old = window("2026-12-01", "2027-01-02", *both)
        failed = {"status": "unavailable", "error": "down"}
        for since, name, period in (
                (window("2026-12-30", "2027-01-02", *both), "since_thumbnail_change", "since the thumbnail change"),
                (window("2026-12-30", "2027-01-02", both[0]), "all_available", "partly before the thumbnail change")):
            result = self.gather({"status": "ok", "since_thumbnail_change": since, "all_available": old}, failed)
            self.assertEqual((result["measure"], result["ctr"]["window"], result["ctr"]["period"]), ("ctr", name, period))
            self.assertEqual(result["ctr"]["treated"]["ctr"], 5)
            self.assertEqual(result["average_view_percentage"], failed)  # independent of CTR
            self.assertIn("CTR: treated 5 (100 impressions)", "\n".join(brief_data.render_experiment(result)))

    def test_no_measure_without_data(self):
        result = brief_data.gather_experiment([], [])
        self.assertIsNone(result["measure"])
        self.assertEqual(result["ctr"]["error"], "no YouTube data")


class RunTests(unittest.TestCase):
    """The whole command with a fake YouTube client."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "out"
        for name, text in (("ideas.md", IDEAS), ("calendar.md", CALENDAR), ("PLAN.md", PLAN), ("LOG.md", LOG)):
            (self.dir / name).write_text(text)
        self.videos = [video("v1", 100, ago(days=3)), video("v2", 40, ago(days=40))]
        self.threads = [thread("c1", ago(days=1)), thread("c0", ago(days=20))]
        self.es_error = None
        self.scopes = ["https://www.googleapis.com/auth/youtube"]
        self.en_id = EN
        self.analytics = FakeAnalytics(lambda kwargs: [["v1", 10, 20, 45.5]])
        self.reporting = {EN: FakeReporting(), ES: FakeReporting()}
        # pytrends may really be installed; tests must not reach Google Trends.
        patch = mock.patch.dict(sys.modules, {"pytrends": None, "pytrends.request": None})
        patch.start()
        self.addCleanup(patch.stop)

        def get_credentials(path):
            if self.es_error and path.endswith("token_es.json"):
                raise self.es_error
            return SimpleNamespace(scopes=self.scopes, channel=ES if path.endswith("token_es.json") else EN)

        def build_service(name, version, creds):
            if name != "youtube":
                self.assertIn("yt-analytics.readonly", " ".join(creds.scopes))
                return self.analytics if name == "youtubeAnalytics" else self.reporting[creds.channel]
            if creds.channel == EN:
                return FakeYouTube(channel_handler(self.en_id, self.videos, self.threads))
            return FakeYouTube(channel_handler(ES, [], []))

        for target, name, value in (
                (youtube, "get_credentials", get_credentials), (youtube, "build_service", build_service),
                (brief_data, "PLAN_PATH", str(self.dir / "PLAN.md")),
                (brief_data, "LOG_PATH", str(self.dir / "LOG.md")),
                (hype, "http_get_json", mock.Mock(side_effect=urllib.error.URLError("offline")))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_main(self, *extra, code=0):
        argv = ["--out-dir", str(self.out), "--topic-ideas", str(self.dir / "ideas.md"),
                "--events-calendar", str(self.dir / "calendar.md"), *extra]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(brief_data.main(argv), code)
        if code:
            return None
        self.assertTrue((self.out / f"{TODAY}.md").read_text().startswith("# Brief data"))
        return json.loads((self.out / f"{TODAY}.json").read_text())

    def write_previous(self, days_ago, videos, **totals):
        """An earlier output file, with a check time that many days back."""
        date = TODAY - dt.timedelta(days=days_ago)
        self.out.mkdir(exist_ok=True)
        (self.out / f"{date}.json").write_text(json.dumps({"date": str(date), "youtube": {"channels": [
            {"channel_id": EN, "status": "ok", "checked_at": ago(days=days_ago),
             "totals": totals, "videos": videos}]}}))
        return str(date)

    def test_first_run_has_null_deltas_and_no_movers(self):
        report = self.run_main("--skip-hype")
        en = report["youtube"]["channels"][0]
        self.assertEqual(en["totals"], {"views": 1000, "subscribers": 50, "video_count": 2,
                                        "likes": 6, "comments": 2})
        self.assertEqual(set(en["deltas"].values()), {None})
        self.assertEqual([v["video_id"] for v in en["recent_uploads"]], ["v1"])
        self.assertEqual(en["recent_uploads"][0]["deltas"], {"views": None, "likes": None, "comments": None})
        self.assertEqual(report["youtube"]["top_movers"]["status"], "unavailable")
        self.assertTrue(en["health"]["clean"])
        self.assertEqual(en["analytics"]["status"], "unavailable")
        self.assertEqual(report["thumbnail_experiment"]["ctr"]["status"], "unavailable")
        self.assertEqual(report["errors"], [])

    def test_analytics_and_pending_reports_in_a_full_run(self):
        self.scopes = SCOPED.scopes
        report = self.run_main("--skip-hype")
        en, es = report["youtube"]["channels"]
        self.assertEqual(en["analytics"]["last_7_days"]["videos"]["v1"]["views"], 10)
        self.assertEqual(es["analytics"]["last_7_days"]["videos"], {})
        self.assertEqual((en["reporting"]["status"], es["reporting"]["status"]), ("pending", "pending"))
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["quota"]["calls"]["youtubereporting.jobs.create"], 2)
        text = (self.out / f"{TODAY}.md").read_text()
        self.assertIn("10 views, 20 min, 45.5% viewed", text)
        self.assertIn("Impressions and CTR: pending (job created 2026-12-30)", text)

    def test_disabled_reporting_api_leaves_analytics_alone(self):
        self.scopes = SCOPED.scopes
        self.reporting[EN].error = DisabledError()
        report = self.run_main("--skip-hype")
        en = report["youtube"]["channels"][0]
        self.assertEqual((en["analytics"]["status"], en["reporting"]["status"]), ("ok", "unavailable"))
        self.assertEqual([e["source"] for e in report["errors"]], ["youtube:Built From Zero Labs:reporting"])
        self.assertIn(ENABLE_URL, (self.out / f"{TODAY}.md").read_text())

    def test_no_job_is_created_on_an_unexpected_channel(self):
        self.scopes, self.en_id = SCOPED.scopes, "someone-else"
        en = self.run_main("--skip-hype")["youtube"]["channels"][0]
        self.assertEqual((en["status"], en["reporting"]["status"]), ("unavailable", "unavailable"))
        self.assertEqual(self.reporting[EN].calls, [])

    def test_deltas_use_latest_earlier_file(self):
        old = {"views": 1, "likes": 1, "comments": 1}
        self.write_previous(5, {"v2": old}, views=1)
        date = self.write_previous(2, {"v2": {"views": 30, "likes": 3, "comments": None}},
                                   views=900, subscribers=51, video_count=1, likes=6, comments=2)
        self.videos.append(video("v3", 70, ago(hours=5)))   # published since that file
        self.videos.append(video("v4", 500, ago(days=60)))  # older, but absent from that file
        report = self.run_main("--skip-hype")
        en = report["youtube"]["channels"][0]
        self.assertEqual((en["compared_to"]["date"], en["compared_to"]["hours"]), (date, 48.0))
        self.assertEqual((en["deltas"]["views"], en["deltas"]["subscribers"]), (100, -1))
        self.assertEqual(en["videos"]["v2"]["deltas"], {"views": 10, "likes": 0, "comments": None})
        self.assertIsNone(en["videos"]["v4"]["deltas"]["views"])
        movers = report["youtube"]["top_movers"]
        self.assertEqual([(v["video_id"], v["views_delta"]) for v in movers["videos"]], [("v3", 70), ("v2", 10)])
        self.assertEqual(movers["not_compared"], ["Hecho Desde Cero Labs"])

    def test_failed_previous_file_is_passed_over(self):
        good = self.write_previous(2, {}, views=900)
        bad = TODAY - dt.timedelta(days=1)
        (self.out / f"{bad}.json").write_text("{broken")
        report = self.run_main("--skip-hype")
        self.assertEqual(report["youtube"]["channels"][0]["compared_to"]["date"], good)
        self.assertEqual([e["source"] for e in report["errors"]], ["previous_file"])

    def test_health_issues(self):
        self.videos = [
            video("kids", 1, ago(days=1), status={"madeForKids": True}),
            video("rejected", 1, ago(days=1), status={"uploadStatus": "rejected", "rejectionReason": "claim"}),
            video("limited", 1, ago(days=1), details={"regionRestriction": {"blocked": ["DE"]},
                                                      "contentRating": {"ytRating": "ytAgeRestricted"}}),
            video("private", 1, ago(days=1), status={"privacyStatus": "private"}),
            video("later", 1, ago(days=1), status={"privacyStatus": "private", "publishAt": ago(days=-1)})]
        health = self.run_main("--skip-hype")["youtube"]["channels"][0]["health"]
        self.assertEqual({i["video_id"]: len(i["problems"]) for i in health["issues"]},
                         {"kids": 1, "rejected": 2, "limited": 2, "private": 1})
        self.assertEqual([s["video_id"] for s in health["scheduled"]], ["later"])

    def test_new_comments_across_runs(self):
        def new_ids():
            comments = self.run_main("--skip-hype")["youtube"]["channels"][0]["comments"]
            return [c["comment_id"] for c in comments["new"]]

        self.assertEqual(new_ids(), ["c1"])  # c0 is older than 7 days, but still recorded as seen
        seen = json.loads((self.out / "comments_seen.json").read_text())["channels"]
        self.assertEqual(seen, {EN: ["c0", "c1"], ES: []})

        self.threads.append(thread("c2", ago(minutes=5)))
        self.assertEqual(new_ids(), ["c1", "c2"])  # same day: the earlier report is kept
        (self.out / f"{TODAY}.json").unlink()
        self.assertEqual(new_ids(), [])            # next day: everything has been seen

    def test_comments_without_scope_leave_stats_and_seen_ids_alone(self):
        self.out.mkdir()
        state = {"channels": {EN: ["c0"]}}
        (self.out / "comments_seen.json").write_text(json.dumps(state))
        self.threads = RuntimeError("403 insufficientPermissions")
        report = self.run_main("--skip-hype")
        en = report["youtube"]["channels"][0]
        self.assertEqual((en["status"], en["comments"]["status"]), ("ok", "unavailable"))
        self.assertIn("insufficientPermissions", en["comments"]["error"])
        self.assertEqual(json.loads((self.out / "comments_seen.json").read_text())["channels"][EN], ["c0"])

    def test_failing_sources_are_recorded_and_exit_zero(self):
        self.es_error = RuntimeError("invalid_grant")
        with mock.patch.object(brief_data, "PLAN_PATH", "/nonexistent"), \
                mock.patch.object(brief_data, "LOG_PATH", "/nonexistent"):
            report = self.run_main("--topic", "CES", "--max-youtube-topics", "0",
                                   "--events-calendar", str(self.dir / "missing.md"))
        self.assertEqual([c["status"] for c in report["youtube"]["channels"]], ["ok", "unavailable"])
        self.assertEqual(report["events"]["status"], "unavailable")
        self.assertEqual(report["thumbnail_experiment"]["status"], "unavailable")
        self.assertIsNone(report["hype"]["topics"][0]["wikipedia"]["score"])
        sources = " ".join(e["source"] for e in report["errors"])
        for part in ("Hecho Desde Cero Labs:stats", "events_calendar", "thumbnail_experiment", "CES:wikipedia"):
            self.assertIn(part, sources)

    def test_default_topics_come_from_both_files(self):
        report = self.run_main("--skip-youtube")
        topics = report["hype"]["topics"]
        self.assertEqual({t["source"] for t in topics}, {"topic-ideas", "events-calendar"})
        self.assertEqual({t["youtube_velocity"]["status"] for t in topics}, {"skipped: --skip-youtube"})
        self.assertEqual(report["quota"], {"calls": {}, "estimated_units": 0})
        self.assertFalse((self.out / "comments_seen.json").exists())

    def test_generated_at_is_prague_time_with_offset(self):
        args = brief_data.parse_args(["--skip-youtube", "--skip-hype", "--out-dir", str(self.out)])
        for now, expected in ((dt.datetime(2026, 12, 30, 23, 30, tzinfo=UTC), "2026-12-31T00:30:00+01:00"),
                              (dt.datetime(2026, 7, 1, 10, 0, tzinfo=UTC), "2026-07-01T12:00:00+02:00")):
            report, _ = brief_data.gather(args, now.astimezone(brief_data.PRAGUE).date(), now)
            self.assertEqual(report["generated_at"], expected)

    def test_exit_one_when_output_cannot_be_written(self):
        self.out.write_text("a file, not a folder")
        self.run_main("--skip-hype", code=1)


if __name__ == "__main__":
    unittest.main()
