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


class AnalyticsTests(unittest.TestCase):
    def test_no_api_call_without_analytics_scope(self):
        base = "https://www.googleapis.com/auth/"
        creds = SimpleNamespace(scopes=[base + s for s in ("youtube", "youtube.upload", "youtube.readonly")])
        with mock.patch.object(youtube, "build_service") as build:
            self.assertEqual(youtube.fetch_analytics(creds, YESTERDAY)["status"], "unavailable")
            build.assert_not_called()

    def test_scope_enables_the_call(self):
        creds = SimpleNamespace(scopes=["https://www.googleapis.com/auth/yt-analytics.readonly"])
        with mock.patch.object(youtube, "build_service") as build:
            build.return_value.reports().query().execute.return_value = {
                "columnHeaders": [{"name": n} for n in ("video", "views", youtube.IMPRESSIONS, youtube.CTR)],
                "rows": [["a", 5, 100, 4.0], ["b", 5, 300, 8.0]]}
            result = youtube.fetch_analytics(creds, YESTERDAY)
        self.assertEqual(result["videos"]["a"], {"impressions": 100, "ctr": 4.0})
        self.assertEqual(youtube.pooled_ctr(result, ["a", "b", "missing"]), 7.0)
        self.assertIsNone(youtube.pooled_ctr(result, ["missing"]))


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
        creds = SimpleNamespace(scopes=["https://www.googleapis.com/auth/youtube"])

        def get_credentials(path):
            if self.es_error and path.endswith("token_es.json"):
                raise self.es_error
            creds.channel = ES if path.endswith("token_es.json") else EN
            return creds

        def build_service(name, version, creds):
            self.assertEqual(name, "youtube")  # never youtubeAnalytics
            if creds.channel == EN:
                return FakeYouTube(channel_handler(EN, self.videos, self.threads))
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
