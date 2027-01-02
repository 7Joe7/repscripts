"""One test class per finding of review 1 (.metrics-neon-1.md), numbered as in the review."""
import contextlib
import gzip
import http.client
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from datetime import timedelta

from fixtures import GRAPH, INVALID_METRIC, NOW, TOKEN, YT, YT_KEY, FakeApi, full_api, make_env, mc, meta_api

import metrics_summary as ms

LONG_TOKEN = "EAAB" + "x1Y2z3" * 35  # 214 characters, like a real page token
LONG_KEY = "AIza" + "k9" * 40


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.addCleanup(mc.SECRETS.clear)

    def run_collector(self, config, api, now=NOW):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mc.run(config, now=now, transport=api)
        with open(os.path.join(config["output_dir"], "latest.json"), encoding="utf-8") as handle:
            raw = handle.read()
        with open(os.path.join(config["output_dir"], "www", "index.html"), encoding="utf-8") as handle:
            page = handle.read()
        return json.loads(raw), raw + out.getvalue() + page, page

    def summary(self, config, now=NOW):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ms.main(["--file", os.path.join(config["output_dir"], "latest.json")], now=now)
        return out.getvalue()


class Finding1SecretsAreScrubbedBeforeShortening(Case):
    def test_graph_error_never_contains_part_of_a_long_token(self):
        mc.SECRETS.add(LONG_TOKEN)
        api = FakeApi()
        api.set("/X", {"error": {"message": f"Malformed access token {LONG_TOKEN} was rejected by the server", "code": 1}}, 400)
        with self.assertRaises(mc.ApiError) as caught:
            mc.Graph(mc.Fetcher(api), LONG_TOKEN, GRAPH).get("X")
        text = str(caught.exception)
        self.assertEqual(text, "HTTP 400 (#1) Malformed access token <redacted> was rejected by the server")
        self.assertNotIn(LONG_TOKEN[:12], text)

    def test_youtube_error_never_contains_part_of_a_long_key(self):
        mc.SECRETS.add(LONG_KEY)
        api = FakeApi()
        api.set("videos", {"error": {"code": 400, "message": f"API key not valid: {LONG_KEY} please pass a valid API key",
                                     "errors": [{"reason": "badRequest"}]}}, 400)
        with self.assertRaises(mc.ApiError) as caught:
            mc.YouTube(mc.Fetcher(api), LONG_KEY, YT).get("videos")
        text = str(caught.exception)
        self.assertEqual(text, "HTTP 400 (badRequest) API key not valid: <redacted> please pass a valid API key")
        self.assertNotIn(LONG_KEY[:12], text)

    def test_long_token_in_an_error_does_not_reach_any_output(self):
        config = make_env(self.root)
        with open(config["meta"]["secrets_file"], "w", encoding="utf-8") as handle:
            json.dump({"pages": {"sealedbox": {"page_id": "P1", "ig_id": "I1", "access_token": LONG_TOKEN}}}, handle)
        api = full_api()
        api.set("/P1/insights", {"error": {"message": f"Cannot use token {LONG_TOKEN} for this call", "code": 2}}, 500)
        latest, everything, _ = self.run_collector(config, api)
        self.assertIn("facebook page insights: HTTP 500 (#2) Cannot use token <redacted> for this call",
                      latest["sources"]["meta.sealedbox"]["errors"])
        for size in (8, 40, len(LONG_TOKEN)):
            self.assertNotIn(LONG_TOKEN[:size], everything)


class Finding2UnreadableNginxLogsGiveNoData(Case):
    def unreadable_logs(self):
        directory = os.path.join(self.root, "broken-nginx")
        os.makedirs(directory)
        path = os.path.join(directory, "access.log")
        with open(path + ".1.gz", "w", encoding="utf-8") as handle:
            handle.write("this is not gzip")
        os.utime(path + ".1.gz", (NOW.timestamp(),) * 2)
        return path

    def test_collect_nginx_returns_none_when_no_file_could_be_read(self):
        data, status = mc.collect_nginx({"key": "d", "access_log": self.unreadable_logs()}, NOW)
        self.assertIsNone(data)
        self.assertEqual(status["status"], "error")
        self.assertIn("cannot read access.log.1.gz", status["errors"][0])

    def test_no_zero_counters_or_deltas_after_an_unreadable_run(self):
        config = make_env(self.root)
        api = full_api()
        self.run_collector(config, api)
        config["websites"]["nginx_logs"][0]["access_log"] = self.unreadable_logs()
        latest, _, page = self.run_collector(config, api, NOW + timedelta(hours=1))
        self.assertNotIn("dailylethal", latest["websites"])
        self.assertEqual(latest["sources"]["web.dailylethal"]["status"], "error")
        self.assertEqual([key for key in latest["counters"] if key.startswith("web.dailylethal.")], [])
        self.assertEqual([key for key in latest["deltas"]["previous"]["values"] if key.startswith("web.dailylethal.")], [])
        self.assertIn("  dailylethal: no data (error)", self.summary(config, NOW + timedelta(hours=1)))
        self.assertIn('<p class="sub">no data</p>', page)

    def test_old_files_only_is_still_a_real_zero(self):
        directory = os.path.join(self.root, "quiet-nginx")
        os.makedirs(directory)
        path = os.path.join(directory, "access.log")
        open(path, "w").close()
        os.utime(path, ((NOW - timedelta(days=30)).timestamp(),) * 2)
        data, status = mc.collect_nginx({"key": "d", "access_log": path}, NOW)
        self.assertEqual((status["status"], data["windows"]["last_7d"]["requests"]), ("ok", 0))


class Finding3TotalFailureGivesNoData(Case):
    def test_brand_without_any_answer_is_none_and_reported_as_no_data(self):
        config = make_env(self.root)
        api = FakeApi()  # every request answers 404
        latest, _, page = self.run_collector(config, api)
        self.assertEqual(latest["meta"], {})
        self.assertEqual(latest["sources"]["meta.sealedbox"]["status"], "error")
        self.assertEqual([key for key in latest["counters"] if key.startswith("meta.")], [])
        text = self.summary(config)
        self.assertIn("\nsealedbox: no data (error)\n", text)
        self.assertNotIn("Facebook: followers –", text)
        self.assertIn("meta.sealedbox: facebook page: HTTP 404", text)
        self.assertEqual(page.count('<p class="sub">no data</p>'), 2)  # both brands; nothing else failed
        self.assertNotIn("<h3>Facebook</h3>", page)

    def test_an_empty_post_list_is_data_even_when_followers_fail(self):
        api = FakeApi()
        api.set("/P1/published_posts", {"data": []})
        comments = []
        data, status = mc.collect_brand({"key": "b"}, {"page_id": "P1", "access_token": TOKEN}, GRAPH,
                                        mc.Fetcher(api), NOW, comments)
        self.assertEqual(status["status"], "partial")  # consistent with the posts = 0 counter below
        self.assertEqual((data["facebook"]["followers"], data["facebook"]["posts"]), (None, []))
        snapshot = {"meta": {"b": data}, "youtube": None, "websites": {}}
        self.assertEqual(mc.build_counters(snapshot), {"meta.b.fb.posts": 0})

    def test_youtube_without_channel_data_is_none_and_the_summary_shows_the_error(self):
        config = make_env(self.root, youtube_key=True)
        api = meta_api()
        api.set("channels?part=id&forHandle=@dailylethal", {"items": [{"id": "UCdaily0000000000000000"}]})
        api.set("channels?part=snippet,statistics", {"error": {"code": 403, "message": "quota", "errors": [{"reason": "quotaExceeded"}]}}, 403)
        latest, everything, page = self.run_collector(config, api)
        self.assertIsNone(latest["youtube"])
        self.assertEqual(latest["sources"]["youtube"]["status"], "error")
        self.assertIn("YouTube\n  channels: HTTP 403 (quotaExceeded) quota\n", self.summary(config))
        self.assertNotIn("subscribers –", self.summary(config))
        self.assertNotIn("Built From Zero Labs", page)
        self.assertNotIn(YT_KEY, everything)

    def test_disabled_youtube_is_not_called_no_data(self):
        _, _, page = self.run_collector(make_env(self.root), full_api())
        self.assertEqual(page.count('<p class="sub">no data</p>'), 1)  # only the brand without a token


class Finding4BackfillIsDisarmedByAnEmptyScan(Case):
    def comment(self, comment_id, created):
        return {"id": comment_id, "network": "facebook", "brand": "quiet", "object_id": "P", "parent": None,
                "author": "a", "text": "t", "created_time": created}

    def first_seen(self, store):
        return {row["id"]: row["first_seen"] for row in store.recent_comments()}

    def test_first_comment_after_an_empty_scan_is_new(self):
        store = mc.Store(os.path.join(self.root, "history.sqlite"))
        self.addCleanup(store.close)
        store.record_comments([], NOW, scanned=[("quiet", "facebook")])
        self.assertTrue(store.get_state("comments_backfilled:quiet:facebook"))
        later = NOW + timedelta(hours=20)  # 07:05 Prague; the comment was written at 06:58
        store.record_comments([self.comment("C1", "2027-01-03T05:58:00+0000")], later, scanned=[("quiet", "facebook")])
        self.assertEqual(self.first_seen(store), {"C1": "2027-01-03T06:05:00Z"})

    def test_incomplete_scan_keeps_backfilling(self):
        store = mc.Store(os.path.join(self.root, "history.sqlite"))
        self.addCleanup(store.close)
        store.record_comments([self.comment("C1", "2027-01-01T09:00:00+0000")], NOW)  # not scanned completely
        self.assertIsNone(store.get_state("comments_backfilled:quiet:facebook"))
        store.record_comments([self.comment("C2", "2027-01-01T10:00:00+0000")], NOW + timedelta(hours=1),
                              scanned=[("quiet", "facebook")])
        self.assertEqual(self.first_seen(store), {"C1": "2027-01-01T09:00:00Z", "C2": "2027-01-01T10:00:00Z"})

    def test_collector_marks_a_brand_whose_posts_have_no_comments(self):
        config = make_env(self.root)
        api = full_api()
        posts = {"data": [{"id": "P1_A", "created_time": "2027-01-01T08:00:00+0000", "message": "quiet post",
                           "comments": {"data": [], "summary": {"total_count": 0}}}]}
        api.set("/P1/published_posts", posts)
        latest, _, _ = self.run_collector(config, api)
        self.assertTrue(latest["meta"]["sealedbox"]["facebook"]["comments_scanned"])
        self.assertEqual(api.urls("/P1_A/comments"), [])
        posts["data"][0]["comments"]["summary"]["total_count"] = 1
        api.set("/P1/published_posts", posts)
        api.set("/P1_A/comments", {"data": [{"id": "C1", "from": {"name": "Eva"}, "message": "first!",
                                             "created_time": "2027-01-02T10:58:00+0000"}]})
        latest, _, _ = self.run_collector(config, api, NOW + timedelta(hours=1))
        seen = {comment["id"]: comment["first_seen"] for comment in latest["comments"]}
        self.assertEqual(seen["C1"], "2027-01-02T11:05:00Z")  # the run's time, not the comment's 10:58

    def test_unreadable_comments_do_not_mark_the_scan(self):
        api = meta_api()
        api.set("/P1_A/comments", {"error": {"message": "(#10) needs pages_read_user_content", "code": 10}}, 403)
        errors, notes, comments = [], [], []
        fb = mc.collect_facebook(mc.Graph(mc.Fetcher(api), TOKEN, GRAPH), "P1", NOW - timedelta(days=30), errors, notes, comments)
        self.assertFalse(fb["comments_scanned"])


class Finding5RejectedMetricsArePerMediaType(Case):
    def test_feed_image_rejection_does_not_hide_the_metric_for_feed_video(self):
        api = FakeApi()
        api.set("/I1/media", {"data": [
            {"id": "IMG", "media_type": "IMAGE", "media_product_type": "FEED", "timestamp": "2027-01-01T10:00:00+0000"},
            {"id": "VID", "media_type": "VIDEO", "media_product_type": "FEED", "timestamp": "2027-01-01T09:00:00+0000"},
            {"id": "IMG2", "media_type": "IMAGE", "media_product_type": "FEED", "timestamp": "2027-01-01T08:00:00+0000"}]})
        api.set("/IMG/insights?metric=reach,", INVALID_METRIC, 400)
        api.set("/IMG/insights?metric=views", INVALID_METRIC, 400)
        api.set("/IMG/insights?metric=", {"data": [{"name": "reach", "values": [{"value": 5}]}]})
        api.set("/IMG2/insights", {"data": [{"name": "reach", "values": [{"value": 6}]}]})
        api.set("/VID/insights", {"data": [{"name": name, "values": [{"value": 9}]} for name in mc.IG_MEDIA_METRICS]})
        errors, notes, comments = [], [], []
        ig = mc.collect_instagram(mc.Graph(mc.Fetcher(api), TOKEN, GRAPH), "I1", NOW - timedelta(days=30), errors, notes, comments)
        image, video, image2 = ig["media"]
        self.assertIsNone(image["views"])
        self.assertEqual(video["views"], 9)  # still asked for the video
        self.assertIn("views", api.urls("/VID/insights")[0])
        self.assertNotIn("views", api.urls("/IMG2/insights")[0])  # remembered for feed images only
        self.assertEqual(notes, ["instagram feed image insights: views not available"])


class Finding6BudgetSlicesAndShortCircuit(Case):
    def test_each_source_gets_a_share_of_the_time_left(self):
        fetcher = mc.Fetcher(FakeApi(), deadline=time.monotonic() + 300)
        fetcher.share(3)
        self.assertAlmostEqual(fetcher.deadline - time.monotonic(), 100, delta=2)
        fetcher.deadline = 0  # the first source used up its share
        with self.assertRaises(mc.ApiError) as caught:
            fetcher.get("https://example.invalid/", {})
        self.assertTrue(caught.exception.fatal)
        fetcher.share(2)  # the next source can work again and gets half of the rest
        self.assertAlmostEqual(fetcher.deadline - time.monotonic(), 150, delta=2)
        self.assertEqual(fetcher.get("https://example.invalid/", {})[0], 404)
        fetcher.share(1)
        self.assertAlmostEqual(fetcher.deadline - time.monotonic(), 300, delta=2)

    def test_a_brand_that_used_its_share_does_not_starve_the_next_sources(self):
        config = make_env(self.root, youtube_key=True)
        with open(config["meta"]["secrets_file"], "w", encoding="utf-8") as handle:
            json.dump({"pages": {"sealedbox": {"page_id": "P1", "ig_id": "I1", "access_token": TOKEN},
                                 "dailylethal": {"page_id": "P2", "ig_id": "I2", "access_token": TOKEN + "-2"}}}, handle)
        api = full_api()
        api.set("/P2?fields=followers_count", {"followers_count": 7, "fan_count": 7})
        fetchers = []

        class SlowFirstBrand(mc.Fetcher):
            def __init__(self, *args):
                super().__init__(*args)
                fetchers.append(self)

            def get(self, url, headers):
                if "/P1" in url or "/I1" in url:
                    self.deadline = 0  # as if sealedbox had burnt its whole share on timeouts
                return super().get(url, headers)

        original, mc.Fetcher = mc.Fetcher, SlowFirstBrand
        self.addCleanup(setattr, mc, "Fetcher", original)
        latest, _, _ = self.run_collector(config, api)
        statuses = {name: status["status"] for name, status in latest["sources"].items()}
        self.assertEqual(statuses["meta.sealedbox"], "error")
        self.assertIn("facebook page: run time budget exhausted", latest["sources"]["meta.sealedbox"]["errors"])
        self.assertEqual(statuses["meta.dailylethal"], "partial")
        self.assertEqual(latest["meta"]["dailylethal"]["facebook"]["followers"], 7)
        self.assertEqual(statuses["youtube"], "partial")
        self.assertEqual(latest["youtube"]["channels"][0]["views"], 1000)

    def test_expired_token_stops_the_brand_after_one_request(self):
        for code, text in ((190, "access token invalid or expired"), (4, "rate limited by Meta"),
                           (17, "rate limited by Meta"), (32, "rate limited by Meta"), (613, "rate limited by Meta")):
            api = FakeApi()
            api.set("/P1?fields=followers_count", {"error": {"message": "stop", "code": code}}, 400)
            api.set("/P1/published_posts", {"data": [{"id": "P1_A", "created_time": "2027-01-01T08:00:00+0000"}]})
            data, status = mc.collect_brand({"key": "b"}, {"page_id": "P1", "ig_id": "I1", "access_token": TOKEN}, GRAPH,
                                            mc.Fetcher(api), NOW, [])
            self.assertEqual(len(api.calls), 1, code)
            self.assertIsNone(data)
            self.assertEqual(status["status"], "error")
            self.assertIn(f"facebook page: {text}", status["errors"])
            self.assertIn(f"instagram media: {text}", status["errors"])

    def test_rate_limit_in_the_middle_stops_the_post_loop(self):
        api = meta_api()
        api.set("/P1/published_posts", {"data": [
            {"id": f"P1_{index}", "created_time": "2027-01-01T08:00:00+0000"} for index in range(25)]})
        api.set("/P1_0/insights", {"error": {"message": "slow down", "code": 32}}, 400)
        graph = mc.Graph(mc.Fetcher(api), TOKEN, GRAPH)
        errors = []
        fb = mc.collect_facebook(graph, "P1", NOW - timedelta(days=30), errors, [], [])
        self.assertEqual(len(fb["posts"]), 25)
        self.assertEqual(len(api.urls("/insights")), 2)  # the page's, then the first post's; none after
        self.assertEqual(errors, ["facebook post insights: rate limited by Meta"])

    def test_an_ordinary_error_is_not_fatal(self):
        api = FakeApi()
        api.set("/X", {"error": {"message": "boom", "code": 2}}, 500)
        graph = mc.Graph(mc.Fetcher(api), TOKEN, GRAPH)
        for _ in range(2):
            with self.assertRaises(mc.ApiError) as caught:
                graph.get("X")
            self.assertFalse(caught.exception.fatal)
        self.assertEqual(len(api.calls), 2)


class FakeOpener:
    def __init__(self, outcome):
        self.outcome = outcome

    def open(self, request, timeout=None):
        raise self.outcome


class BrokenBody(io.BytesIO):
    def read(self, *args):
        raise http.client.IncompleteRead(b"half")


class Finding7TransportErrorsBecomeApiErrors(Case):
    def transport(self, outcome):
        original, mc._OPENER = mc._OPENER, FakeOpener(outcome)
        self.addCleanup(setattr, mc, "_OPENER", original)
        return mc.http_transport("https://example.invalid/x", {"Authorization": f"Bearer {TOKEN}"})

    def test_http_client_exceptions(self):
        mc.SECRETS.add(TOKEN)
        for outcome in (http.client.IncompleteRead(b"half", 10), http.client.BadStatusLine(f"garbage {TOKEN}"),
                        http.client.RemoteDisconnected("Remote end closed connection without response"),
                        TimeoutError("timed out"), urllib.error.URLError("no route")):
            with self.assertRaises(mc.ApiError) as caught:
                self.transport(outcome)
            self.assertTrue(str(caught.exception).startswith("network error: "), outcome)
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_http_error_body_is_read_and_closed(self):
        body = io.BytesIO(b'{"error": {"code": 190}}')
        status, text = self.transport(urllib.error.HTTPError("https://example.invalid/x", 400, "Bad Request", {}, body))
        self.assertEqual((status, json.loads(text)), (400, {"error": {"code": 190}}))
        self.assertTrue(body.closed)

    def test_unreadable_http_error_body_still_gives_the_status(self):
        body = BrokenBody()
        status, text = self.transport(urllib.error.HTTPError("https://example.invalid/x", 502, "Bad Gateway", {}, body))
        self.assertEqual((status, text), (502, ""))
        self.assertTrue(body.closed)

    def test_a_truncated_response_fails_only_that_source(self):
        config = make_env(self.root, youtube_key=True)
        api = full_api()

        def flaky(url, headers):
            if "googleapis" in url:
                try:
                    raise http.client.IncompleteRead(b"half")
                except http.client.HTTPException as error:  # what http_transport now does with it
                    raise mc.ApiError(f"network error: {error}") from None
            return api(url, headers)

        latest, _, _ = self.run_collector(config, flaky)
        self.assertEqual(latest["sources"]["youtube"]["status"], "error")
        self.assertIn("network error: IncompleteRead", latest["sources"]["youtube"]["errors"][0])
        self.assertEqual(latest["sources"]["meta.sealedbox"]["status"], "ok")


class Finding8DamagedGzipKeepsTheOtherFiles(Case):
    def test_zlib_error_in_one_rotated_file(self):
        directory = os.path.join(self.root, "nginx")
        os.makedirs(directory)
        with open(os.path.join(directory, "access.log"), "w", encoding="utf-8") as handle:
            handle.write('[02/Jan/2027:10:30:00 +0100] "GET / HTTP/1.1" 200 5 rt=0.0\n')
        good = gzip.compress(b'[01/Jan/2027:15:00:00 +0100] "GET /about HTTP/1.1" 200 5 rt=0.0\n')
        with open(os.path.join(directory, "access.log.2.gz"), "wb") as handle:
            handle.write(good)
        with open(os.path.join(directory, "access.log.3.gz"), "wb") as handle:
            handle.write(good[:10] + b"\xff" * 40)  # valid gzip header, invalid deflate stream
        with self.assertRaises(mc.zlib.error):
            gzip.open(os.path.join(directory, "access.log.3.gz")).read()
        for name in os.listdir(directory):
            os.utime(os.path.join(directory, name), (NOW.timestamp(),) * 2)
        data, status = mc.collect_nginx({"key": "d", "access_log": os.path.join(directory, "access.log")}, NOW)
        self.assertEqual(status["status"], "partial")
        self.assertEqual(status["errors"], ["cannot read access.log.3.gz (error)"])
        self.assertEqual((data["files_read"], data["windows"]["last_24h"]["page_loads"]), (2, 2))


class Finding9OneFailedCommentFetchDoesNotStopTheRest(Case):
    def api(self):
        api = FakeApi()
        api.set("/P1/published_posts", {"data": [
            {"id": f"P1_{name}", "created_time": "2027-01-01T08:00:00+0000",
             "comments": {"data": [], "summary": {"total_count": 1}}} for name in "ABC"]})
        for name in "ABC":
            api.set(f"/P1_{name}/comments", {"data": [{"id": f"C{name}", "message": "hi", "created_time": "2027-01-01T09:00:00+0000"}]})
        api.set("/I1/media", {"data": [
            {"id": f"M{name}", "timestamp": "2027-01-01T08:00:00+0000", "media_type": "IMAGE", "comments_count": 1}
            for name in "ABC"]})
        for name in "ABC":
            api.set(f"/M{name}/comments", {"data": [{"id": f"I{name}", "text": "hi", "timestamp": "2027-01-01T09:00:00+0000"}]})
        return api

    def collect(self, api):
        graph, errors, comments = mc.Graph(mc.Fetcher(api), TOKEN, GRAPH), [], []
        since = NOW - timedelta(days=30)
        fb = mc.collect_facebook(graph, "P1", since, errors, [], comments)
        ig = mc.collect_instagram(graph, "I1", since, errors, [], comments)
        errors = [error for error in errors if " comments: " in error]  # the fake API has no insights routes
        return fb, ig, errors, sorted(comment["id"] for comment in comments)

    def test_transient_error_skips_only_that_post(self):
        api = self.api()
        api.set("/P1_A/comments", {"error": {"message": "try later", "code": 2}}, 500)
        api.set("/MA/comments", "<html>gateway</html>", 502)
        fb, ig, errors, found = self.collect(api)
        self.assertEqual(found, ["CB", "CC", "IB", "IC"])
        self.assertEqual(errors, ["facebook comments: HTTP 500 (#2) try later", "instagram comments: HTTP 502"])
        self.assertEqual((fb["comments_scanned"], ig["comments_scanned"]), (False, False))

    def test_permission_error_stops_asking(self):
        api = self.api()
        api.set("/P1_A/comments", {"error": {"message": "(#10) requires pages_read_user_content", "code": 10}}, 403)
        fb, ig, errors, found = self.collect(api)
        self.assertEqual(found, ["IA", "IB", "IC"])
        self.assertEqual(api.urls("/P1_B/comments") + api.urls("/P1_C/comments"), [])
        self.assertEqual((fb["comments_scanned"], ig["comments_scanned"]), (False, True))

    def test_auth_and_rate_limit_errors_stop_asking(self):
        for code in (190, 4):
            api = self.api()
            api.set("/P1_A/comments", {"error": {"message": "stop", "code": code}}, 400)
            _, _, _, found = self.collect(api)
            self.assertEqual(found, [], code)
            self.assertEqual(api.urls("/P1_B/comments") + api.urls("/MA/comments"), [], code)


if __name__ == "__main__":
    unittest.main()
