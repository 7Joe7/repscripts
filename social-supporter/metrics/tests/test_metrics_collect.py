import contextlib
import fcntl
import io
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from datetime import timedelta

from fixtures import GRAPH, INVALID_METRIC, NOW, TOKEN, YT, YT_KEY, FakeApi, full_api, make_env, make_stats_db, mc, meta_api, youtube_api

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TempDirCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.addCleanup(mc.SECRETS.clear)

    def run_collector(self, config, api, now=NOW):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mc.run(config, now=now, transport=api)
        return code, out.getvalue()

    def read_latest(self, config):
        with open(os.path.join(config["output_dir"], "latest.json"), encoding="utf-8") as handle:
            return handle.read()


class EndToEnd(TempDirCase):
    def setUp(self):
        super().setUp()
        self.config = make_env(self.root)
        self.api = full_api()
        self.code, self.stdout = self.run_collector(self.config, self.api)
        self.raw = self.read_latest(self.config)
        self.latest = json.loads(self.raw)
        with open(os.path.join(self.config["output_dir"], "www", "index.html"), encoding="utf-8") as handle:
            self.page = handle.read()

    def test_sources_are_isolated_and_statuses_recorded(self):
        self.assertEqual(self.code, 0)
        sources = self.latest["sources"]
        self.assertEqual({name: status["status"] for name, status in sources.items()}, {
            "meta.sealedbox": "ok", "meta.dailylethal": "error", "youtube": "disabled",
            "web.sealedbox": "ok", "web.zerooverhead": "ok", "web.dailylethal": "ok"})
        self.assertIn("no page token", sources["meta.dailylethal"]["errors"][0])
        self.assertEqual(sources["youtube"]["notes"], ["disabled (no API key)"])
        self.assertEqual(sources["youtube"]["errors"], [])
        self.assertEqual(self.latest["generated_at"], {"utc": "2027-01-02T10:05:00Z", "prague": "2027-01-02 11:05 CET"})

    def test_facebook_numbers(self):
        fb = self.latest["meta"]["sealedbox"]["facebook"]
        self.assertEqual((fb["followers"], fb["fans"]), (120, 118))
        self.assertEqual(fb["insights_day"]["page_media_view"], 10)  # the latest of the daily values
        self.assertEqual([post["id"] for post in fb["posts"]], ["P1_A"])  # the 2-month-old post is outside 30 days
        post = fb["posts"][0]
        self.assertEqual((post["reactions"], post["comments"], post["views"], post["reach"]), (4, 1, 50, 40))
        self.assertIsNone(post["shares"])  # absent in the answer: unknown, not 0
        self.assertIsNone(post["clicks"])
        self.assertIsNone(fb["totals"]["shares"])
        self.assertEqual(fb["totals"]["posts"], 1)
        notes = self.latest["sources"]["meta.sealedbox"]["notes"]
        self.assertIn("facebook post insights: post_clicks not available", notes)
        self.assertEqual(self.api.urls("visitor_posts"), [])

    def test_messages_permission_is_a_note_not_an_error(self):
        messages = self.latest["meta"]["sealedbox"]["messages"]
        self.assertEqual(messages["facebook"], {"available": False, "reason": "needs pages_messaging permission"})
        self.assertFalse(messages["instagram"]["available"])
        self.assertEqual(len(self.api.urls("platform=instagram")), 1)
        self.assertIn("facebook messages unavailable: needs pages_messaging permission",
                      self.latest["sources"]["meta.sealedbox"]["notes"])

    def test_instagram_numbers(self):
        ig = self.latest["meta"]["sealedbox"]["instagram"]
        self.assertEqual((ig["username"], ig["followers"], ig["media_count"]), ("sealedbox.cz", 300, 42))
        self.assertEqual(ig["insights_day"]["reach"], 20)
        media = ig["media"][0]
        self.assertEqual((media["likes"], media["comments"], media["reach"], media["views"], media["saved"]), (7, 2, 100, 101, 105))
        self.assertEqual(ig["totals"]["media"], 1)

    def test_comments_are_tracked_with_first_seen(self):
        comments = {comment["id"]: comment for comment in self.latest["comments"]}
        self.assertEqual(set(comments), {"C1", "IC1", "IC2"})
        self.assertEqual(comments["IC2"]["parent"], "IC1")
        self.assertEqual(comments["IC1"]["author"], "anna")
        self.assertEqual(comments["C1"]["brand"], "sealedbox")
        # First sight of a brand+network: backfilled with the comment's own time, not "now".
        self.assertEqual(comments["C1"]["first_seen"], "2027-01-01T09:00:00Z")

    def test_no_secret_reaches_urls_outputs_or_stdout(self):
        for url, headers in self.api.calls:
            self.assertNotIn(TOKEN, url)
            self.assertNotIn("access_token", url)
            self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        for text in (self.raw, self.page, self.stdout):
            self.assertNotIn(TOKEN, text)

    def test_website_windows_match_the_report_definitions(self):
        windows = self.latest["websites"]["sealedbox"]["windows"]
        self.assertEqual([(windows[name]["visitors"], windows[name]["pageviews"]) for name in mc.WINDOWS],
                         [(1, 2), (2, 3), (3, 4), (4, 5)])
        hour = windows["last_hour"]
        self.assertEqual(hour["referrers"], {"direct": 1, "https://google.com": 1})
        self.assertEqual(hour["top_pages"], {"/": 1, "/p/<x>": 1})
        self.assertEqual({key: hour[key] for key in ("product_views", "add_to_cart_actions", "add_to_cart_units",
                                                     "checkout_starts", "orders", "restock_signups", "not_found", "js_errors")},
                         {"product_views": 1, "add_to_cart_actions": 2, "add_to_cart_units": 4, "checkout_starts": 1,
                          "orders": 1, "restock_signups": 3, "not_found": 1, "js_errors": 1})
        zero = self.latest["websites"]["zerooverhead"]["windows"]["last_hour"]
        self.assertEqual((zero["visitors"], zero["pageviews"]), (1, 1))
        self.assertNotIn("orders", zero)
        export = self.latest["websites"]["sealedbox"]["export"]
        self.assertEqual((export["age_minutes"], export["stale"]), (1, False))

    def test_nginx_log_windows(self):
        site = self.latest["websites"]["dailylethal"]
        windows = site["windows"]
        self.assertEqual([windows[name]["requests"] for name in mc.WINDOWS], [5, 5, 6, 7])
        self.assertEqual([windows[name]["page_loads"] for name in mc.WINDOWS], [1, 1, 2, 2])  # not .js, not /api/
        self.assertEqual(windows["last_7d"]["blocked_401"], 2)
        self.assertEqual(windows["last_hour"]["status"], {"200": 3, "401": 1, "404": 1})
        self.assertEqual(windows["last_hour"]["top_404"], {"/nope": 1})  # query string dropped
        self.assertNotIn("/should-be-skipped", windows["last_7d"]["top_paths"])  # file older than the windows
        self.assertEqual((site["files_read"], site["unparsed_lines"], site["visitors"]), (3, 1, None))
        notes = self.latest["sources"]["web.dailylethal"]["notes"]
        self.assertIn(mc.NO_VISITORS, notes)
        self.assertIn("1 log line(s) could not be parsed", notes)

    def test_dashboard_is_self_contained_and_escaped(self):
        page = self.page
        self.assertIn("Last updated: 2027-01-02 11:05 CET (Europe/Prague)", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; nice", page)
        self.assertIn("Eva &lt;i&gt;N&lt;/i&gt;", page)
        self.assertIn("New &lt;b&gt;boxes&lt;/b&gt; in stock", page)
        self.assertIn("/p/&lt;x&gt;", page)
        for forbidden in ("<link", "<img", "src=", "@import", "url(", "<b>boxes", "<i>N"):
            self.assertNotIn(forbidden, page)
        self.assertEqual(page.count("<script"), 1)  # the inline live-update script, nothing external
        self.assertIn("<script>\n", page)
        for expected in ("sealedbox.cz", "Facebook", "Instagram @sealedbox.cz", "YouTube", "zerooverhead.dev",
                         "dailylethal.com", "disabled (no API key)", "no page token", "✕ error", "– disabled"):
            self.assertIn(expected, page)

    def test_outputs_are_owner_only(self):
        out = self.config["output_dir"]
        for name in ("latest.json", "history.sqlite", os.path.join("www", "index.html"), os.path.join("www", "latest.json")):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(out, name)).st_mode), 0o600, name)
        for name in ("", "www"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(out, name)).st_mode), 0o700, name)
        self.assertEqual([name for name in os.listdir(out) if name.startswith(".tmp.")], [])

    def test_first_run_has_no_baseline(self):
        self.assertEqual(self.latest["deltas"], {"previous": None, "day": None})
        self.assertIn("no earlier run to compare with yet", self.page)
        self.assertEqual(self.latest["counters"]["meta.sealedbox.fb.followers"], 120)
        self.assertEqual(self.latest["counters"]["web.sealedbox.last_24h.visitors"], 3)

    def test_next_runs_report_deltas_and_new_comments(self):
        self.api.set("/P1?fields=followers_count", {"followers_count": 123, "fan_count": 117})
        self.api.set("/P1_A/comments", {"data": [
            {"id": "C1", "from": {"name": "Eva"}, "message": "nice", "created_time": "2027-01-01T09:00:00+0000"},
            {"id": "C2", "from": {"name": "Jan"}, "message": "when?", "created_time": "2027-01-02T10:20:00+0000"}]})
        later = NOW + timedelta(hours=1)
        self.run_collector(self.config, self.api, later)
        latest = json.loads(self.read_latest(self.config))
        previous = latest["deltas"]["previous"]
        self.assertEqual(previous["at"], "2027-01-02T10:05:00Z")
        self.assertEqual(previous["values"]["meta.sealedbox.fb.followers"], 3)
        self.assertEqual(previous["values"]["meta.sealedbox.fb.fans"], -1)
        self.assertIsNone(latest["deltas"]["day"])
        comments = {comment["id"]: comment["first_seen"] for comment in latest["comments"]}
        self.assertEqual(comments["C2"], "2027-01-02T11:05:00Z")       # new: first seen now
        self.assertEqual(comments["C1"], "2027-01-01T09:00:00Z")       # unchanged
        with open(os.path.join(self.config["output_dir"], "www", "index.html"), encoding="utf-8") as handle:
            page = handle.read()
        self.assertIn("+3 prev", page)
        self.assertIn("−1 prev", page)

        day_later = NOW + timedelta(hours=24, minutes=10)
        self.run_collector(self.config, self.api, day_later)
        latest = json.loads(self.read_latest(self.config))
        self.assertEqual(latest["deltas"]["day"]["at"], "2027-01-02T10:05:00Z")  # nearest to 24 h ago
        self.assertEqual(latest["deltas"]["day"]["values"]["meta.sealedbox.fb.followers"], 3)
        self.assertEqual(latest["deltas"]["previous"]["at"], "2027-01-02T11:05:00Z")

    def test_history_is_pruned_after_90_days(self):
        path = os.path.join(self.config["output_dir"], "history.sqlite")
        db = sqlite3.connect(path)
        db.execute("INSERT INTO runs VALUES ('2026-09-01T00:00:00Z', '{}')")
        db.execute("INSERT INTO comments (network, id, first_seen) VALUES ('facebook', 'OLD', '2026-09-01T00:00:00Z')")
        db.commit()
        db.close()
        self.run_collector(self.config, self.api, NOW + timedelta(hours=1))
        db = sqlite3.connect(path)
        self.assertEqual([row[0] for row in db.execute("SELECT ts FROM runs ORDER BY ts")],
                         ["2027-01-02T10:05:00Z", "2027-01-02T11:05:00Z"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM comments WHERE id = 'OLD'").fetchone()[0], 0)
        db.close()


class RunBehaviour(TempDirCase):
    def test_a_crashing_source_does_not_break_the_run(self):
        config = make_env(self.root)
        api = full_api()
        api.set("/P1/published_posts", {"data": "not a list"})  # makes the brand code raise
        code, _ = self.run_collector(config, api)
        latest = json.loads(self.read_latest(config))
        self.assertEqual(code, 0)
        self.assertEqual(latest["sources"]["meta.sealedbox"]["status"], "error")
        self.assertIn("internal error", latest["sources"]["meta.sealedbox"]["errors"][0])
        self.assertEqual(latest["sources"]["web.sealedbox"]["status"], "ok")

    def test_network_failures_are_reported_per_source(self):
        config = make_env(self.root, youtube_key=True)

        def down(url, headers):
            raise mc.ApiError(mc.scrub(f"network error: cannot reach {url}?access_token={TOKEN}"))

        code, stdout = self.run_collector(config, down)
        raw = self.read_latest(config)
        latest = json.loads(raw)
        self.assertEqual(code, 0)
        self.assertEqual(latest["sources"]["meta.sealedbox"]["status"], "error")
        self.assertEqual(latest["sources"]["youtube"]["status"], "error")
        self.assertEqual(latest["sources"]["web.sealedbox"]["status"], "ok")
        self.assertNotIn(TOKEN, raw + stdout)
        self.assertNotIn(YT_KEY, raw + stdout)
        self.assertIn("meta.sealedbox: facebook page: network error", stdout)

    def test_overlapping_run_is_skipped(self):
        config = make_env(self.root)
        os.makedirs(config["output_dir"])
        with open(os.path.join(config["output_dir"], ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            api = full_api()
            code, stdout = self.run_collector(config, api)
        self.assertEqual(code, 0)
        self.assertIn("another run holds the lock", stdout)
        self.assertEqual(api.calls, [])
        self.assertFalse(os.path.exists(os.path.join(config["output_dir"], "latest.json")))

    def test_exit_code_is_nonzero_when_outputs_cannot_be_written(self):
        blocker = os.path.join(self.root, "a-file")
        open(blocker, "w").close()
        config_path = os.path.join(self.root, "config.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump({"output_dir": os.path.join(blocker, "metrics")}, handle)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = mc.main(["--config", config_path])
        self.assertEqual(code, 1)
        self.assertIn("outputs could not be written", err.getvalue())

    def test_unreadable_config_exits_2(self):
        config_path = os.path.join(self.root, "config.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(mc.main(["--config", config_path]), 2)

    def test_run_deadline_stops_new_requests(self):
        fetcher = mc.Fetcher(FakeApi(), deadline=0)  # monotonic time is already past 0
        with self.assertRaisesRegex(mc.ApiError, "run time budget exhausted"):
            fetcher.get("https://example.invalid/", {})
        self.assertEqual(fetcher.requests, 0)


class ConfigAndFiles(TempDirCase):
    def test_example_config_matches_the_built_in_defaults(self):
        with open(os.path.join(HERE, "config.example.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), mc.DEFAULT_CONFIG)

    def test_load_config_overrides_section_keys_and_keeps_defaults(self):
        path = os.path.join(self.root, "config.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"output_dir": "/tmp/x", "youtube": {"recent_videos": 5}}, handle)
        config = mc.load_config(path)
        self.assertEqual(config["output_dir"], "/tmp/x")
        self.assertEqual(config["youtube"]["recent_videos"], 5)
        self.assertEqual(config["youtube"]["channels"], mc.DEFAULT_CONFIG["youtube"]["channels"])
        self.assertEqual(mc.load_config(os.path.join(self.root, "missing.json")), mc.DEFAULT_CONFIG)

    def test_write_atomic_keeps_an_existing_mode(self):
        path = os.path.join(self.root, "index.html")
        mc.write_atomic(path, "one")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        os.chmod(path, 0o644)
        mc.write_atomic(path, "two")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "two")

    def test_secrets_file_problems(self):
        pages, problem, _ = mc.load_meta_secrets(os.path.join(self.root, "missing.json"))
        self.assertEqual(pages, {})
        self.assertIn("secrets file not found", problem)
        path = os.path.join(self.root, "meta.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"pages": {}}, handle)
        os.chmod(path, 0o644)
        _, problem, notes = mc.load_meta_secrets(path)
        self.assertIsNone(problem)
        self.assertIn("chmod 600", notes[0])

    def test_scrub_removes_known_secrets_and_secret_parameters(self):
        mc.SECRETS.add("s3cret")
        text = mc.scrub("GET /x?access_token=abc123&key=AIzaXYZ&fields=id failed for s3cret")
        self.assertEqual(text, "GET /x?access_token=<redacted>&key=<redacted>&fields=id failed for <redacted>")

    def test_parse_time_variants(self):
        for text in ("2027-01-02T10:05:00Z", "2027-01-02T10:05:00+0000", "2027-01-02T11:05:00+01:00",
                     "2027-01-02 10:05:00", "2027-01-02T10:05:00.000Z"):
            self.assertEqual(mc.parse_time(text), NOW, text)
        self.assertIsNone(mc.parse_time("yesterday"))
        self.assertIsNone(mc.parse_time(None))


class GraphClient(TempDirCase):
    def graph(self, api):
        return mc.Graph(mc.Fetcher(api), TOKEN, GRAPH)

    def test_pagination_strips_tokens_and_stays_on_the_api_host(self):
        api = FakeApi()
        api.set("after=2", {"data": [{"id": "c"}], "paging": {"next": "https://evil.example/v27.0/X/feed?after=3"}})
        api.set("/X/feed", {"data": [{"id": "a"}, {"id": "b"}],
                            "paging": {"next": f"{GRAPH}/X/feed?access_token={TOKEN}&after=2"}})
        items = self.graph(api).get_list("X/feed", limit=2)
        self.assertEqual([item["id"] for item in items], ["a", "b", "c"])
        self.assertEqual(len(api.calls), 2)  # the foreign host was never asked
        self.assertEqual(api.calls[1][0], f"{GRAPH}/X/feed?after=2")

    def test_pagination_is_capped(self):
        api = FakeApi()
        api.set("/X/feed", {"data": [{"id": "a"}], "paging": {"next": f"{GRAPH}/X/feed?after=1"}})
        self.assertEqual(len(self.graph(api).get_list("X/feed")), mc.MAX_PAGES)
        self.assertEqual(len(api.calls), mc.MAX_PAGES)

    def test_errors_are_short_and_token_free(self):
        cases = [
            ({"error": {"message": f"Bad thing with {TOKEN} in it", "code": 1}}, 500, "HTTP 500 (#1) Bad thing with <redacted> in it", False),
            ({"error": {"message": "Error validating access token", "code": 190}}, 400, "access token invalid or expired", False),
            ({"error": {"message": "limit", "code": 4}}, 400, "rate limited by Meta", False),
            ({"error": {"message": "(#200) needs instagram_manage_messages", "code": 200}}, 400,
             "needs instagram_manage_messages permission", True),
            ("<html>gateway</html>", 502, "HTTP 502", False),
        ]
        mc.SECRETS.add(TOKEN)
        for body, status, expected, permission in cases:
            api = FakeApi()
            api.set("/X", body, status)
            with self.assertRaises(mc.ApiError) as caught:
                self.graph(api).get("X")
            self.assertEqual(str(caught.exception), expected)
            self.assertEqual(caught.exception.permission, permission)

    def test_insights_do_not_retry_per_metric_on_other_errors(self):
        api = FakeApi()
        api.set("/X/insights", {"error": {"message": "expired", "code": 190}}, 400)
        errors, notes = [], []
        values = mc.fetch_insights(self.graph(api), "X", ("a", "b"), "thing", errors, notes)
        self.assertEqual(values, {"a": None, "b": None})
        self.assertEqual(errors, ["thing insights: access token invalid or expired"])
        self.assertEqual(len(api.calls), 1)

    def test_insights_use_the_wanted_period_when_a_metric_has_several(self):
        # As seen live: the same metric twice, lifetime first, then daily values that are 0.
        both = {"data": [
            {"name": "post_total_media_view_unique", "period": "lifetime", "values": [{"value": 2}]},
            {"name": "post_total_media_view_unique", "period": "day",
             "values": [{"value": 0, "end_time": "2027-01-01T08:00:00+0000"},
                        {"value": 0, "end_time": "2027-01-02T08:00:00+0000"}]},
            {"name": "post_media_view", "period": "day", "values": [{"value": 3}]},
            {"name": "post_media_view", "period": "lifetime", "values": [{"value": 12}]},
        ]}
        self.assertEqual(mc.insight_values(both), {"post_total_media_view_unique": 2, "post_media_view": 12})
        # A daily request takes the latest day value, whatever the order of the entries.
        self.assertEqual(mc.insight_values(both, "day"), {"post_total_media_view_unique": 0, "post_media_view": 3})
        # Neither the wanted period nor lifetime: the longest period, then the first entry.
        other = {"data": [{"name": "a", "period": "day", "values": [{"value": 1}]},
                          {"name": "a", "period": "days_28", "values": [{"value": 5}]},
                          {"name": "a", "period": "week", "values": [{"value": 3}]},
                          {"name": "b", "period": "odd", "values": [{"value": 7}]},
                          {"name": "b", "period": "strange", "values": [{"value": 8}]}]}
        self.assertEqual(mc.insight_values(other), {"a": 5, "b": 7})

    def test_post_and_media_reach_is_the_lifetime_value(self):
        api = meta_api()
        api.set("/P1_A/insights?metric=post_total_media_view_unique", {"data": [
            {"name": "post_total_media_view_unique", "period": "lifetime", "values": [{"value": 2}]},
            {"name": "post_total_media_view_unique", "period": "day", "values": [{"value": 0}, {"value": 0}]}]})
        api.set("/M1/insights", {"data": [
            {"name": "reach", "period": "lifetime", "values": [{"value": 9}]},
            {"name": "reach", "period": "day", "values": [{"value": 0}]}]})
        errors, notes, comments = [], [], []
        since = NOW - timedelta(days=30)
        fb = mc.collect_facebook(self.graph(api), "P1", since, errors, notes, comments)
        self.assertEqual((fb["posts"][0]["reach"], fb["totals"]["reach"]), (2, 2))
        self.assertTrue(all("period=lifetime" in url for url in api.urls("/P1_A/insights")))
        self.assertIn("period=day", api.urls("/P1/insights")[0])
        self.assertEqual(fb["insights_day"]["page_media_view"], 10)
        ig = mc.collect_instagram(self.graph(api), "I1", since, errors, notes, comments)
        self.assertEqual((ig["media"][0]["reach"], ig["totals"]["reach"]), (9, 9))

    def test_rejected_metrics_are_not_asked_again_for_the_same_kind(self):
        api = FakeApi()
        api.set("/insights?metric=a,b", INVALID_METRIC, 400)
        api.set("/insights?metric=a", {"data": [{"name": "a", "values": [{"value": 1}]}]})
        api.set("/insights?metric=b", INVALID_METRIC, 400)
        graph, errors, notes = self.graph(api), [], []
        self.assertEqual(mc.fetch_insights(graph, "X", ("a", "b"), "thing", errors, notes), {"a": 1, "b": None})
        before = len(api.calls)
        self.assertEqual(mc.fetch_insights(graph, "Y", ("a", "b"), "thing", errors, notes), {"a": 1, "b": None})
        self.assertEqual(len(api.calls) - before, 1)  # only `a` is requested
        self.assertEqual((errors, notes), ([], ["thing insights: b not available"]))

    def test_messages_are_counted_when_the_permission_exists(self):
        api = FakeApi()
        api.set("/P1/conversations", {"data": [
            {"id": "t1", "updated_time": "2027-01-01T10:00:00+0000", "unread_count": 2, "message_count": 5},
            {"id": "t2", "updated_time": "2027-01-02T09:00:00+0000", "unread_count": 0, "message_count": 3}]})
        errors, notes = [], []
        info = mc.collect_messages(self.graph(api), "P1", "instagram", errors, notes)
        self.assertEqual(info, {"available": True, "conversations": 2, "unread": 2, "messages": 8,
                                "updated_time": "2027-01-02T09:00:00+0000"})
        self.assertIn("platform=instagram", api.calls[0][0])
        self.assertEqual((errors, notes), ([], []))

    def test_other_message_failures_are_errors(self):
        api = FakeApi()
        api.set("/P1/conversations", {"error": {"message": "boom", "code": 2}}, 500)
        errors, notes = [], []
        info = mc.collect_messages(self.graph(api), "P1", None, errors, notes)
        self.assertFalse(info["available"])
        self.assertEqual((len(errors), notes), (1, []))


class YouTubeSource(TempDirCase):
    def setUp(self):
        super().setUp()
        self.config = make_env(self.root, youtube_key=True)["youtube"]
        self.store = mc.Store(os.path.join(self.root, "history.sqlite"))
        self.addCleanup(self.store.close)

    def test_channels_videos_and_key_handling(self):
        api = youtube_api()
        data, status = mc.collect_youtube(self.config, mc.Fetcher(api), self.store)
        built, hecho, daily = data["channels"]
        self.assertEqual((built["subscribers"], built["views"], built["video_count"]), (10, 1000, 2))
        self.assertEqual([video["id"] for video in built["videos"]], ["vid2", "vid1"])  # newest first
        self.assertEqual((built["videos"][0]["views"], built["videos"][0]["comments"]), (30, None))
        self.assertTrue(hecho["subscribers_hidden"])
        self.assertIsNone(hecho["subscribers"])
        self.assertEqual((daily["id"], daily["videos"]), ("UCdaily0000000000000000", []))
        # One channel's quota error is reported (key scrubbed); a channel without uploads is not an error.
        self.assertEqual(status["status"], "partial")
        self.assertEqual(status["errors"], ["Hecho Desde Cero Labs videos: HTTP 403 (quotaExceeded) quota exceeded for key=<redacted>"])
        for url, headers in api.calls:
            self.assertTrue(url.startswith(YT))
            self.assertNotIn(YT_KEY, url)
            self.assertNotIn("key=", url)
            self.assertEqual(headers["X-Goog-Api-Key"], YT_KEY)

    def test_resolved_handle_is_cached_in_state(self):
        api = youtube_api()
        mc.collect_youtube(self.config, mc.Fetcher(api), self.store)
        self.assertEqual(len(api.urls("forHandle=@dailylethal")), 1)
        self.assertEqual(self.store.get_state("youtube_channel_id:@dailylethal"), "UCdaily0000000000000000")
        again = youtube_api()
        mc.collect_youtube(self.config, mc.Fetcher(again), self.store)
        self.assertEqual(again.urls("forHandle"), [])

    def test_unknown_handle_is_an_error_for_that_channel_only(self):
        api = youtube_api()
        api.set("channels?part=id&forHandle=@dailylethal", {"items": []})
        data, status = mc.collect_youtube(self.config, mc.Fetcher(api), self.store)
        self.assertIn("DailyLethal: no channel found for @dailylethal", status["errors"])
        self.assertEqual(data["channels"][0]["views"], 1000)

    def test_missing_key_file_disables_the_source(self):
        os.unlink(self.config["api_key_file"])
        api = FakeApi()
        data, status = mc.collect_youtube(self.config, mc.Fetcher(api), self.store)
        self.assertIsNone(data)
        self.assertEqual(status, {"status": "disabled", "errors": [], "notes": ["disabled (no API key)"]})
        self.assertEqual(api.calls, [])

    def test_empty_key_file_is_an_error(self):
        open(self.config["api_key_file"], "w").close()
        _, status = mc.collect_youtube(self.config, mc.Fetcher(FakeApi()), self.store)
        self.assertEqual(status["status"], "error")


class WebsiteSources(TempDirCase):
    def config(self, **overrides):
        return {"stats_db": os.path.join(self.root, "stats.sqlite"), "export_command": [],
                "sites": mc.DEFAULT_CONFIG["websites"]["sites"], **overrides}

    def test_missing_database_fails_every_analytics_site(self):
        results = mc.collect_sites(self.config(), NOW)
        self.assertEqual(set(results), {"sealedbox", "zerooverhead"})
        for data, status in results.values():
            self.assertIsNone(data)
            self.assertEqual(status["status"], "error")
            self.assertIn("stats database not found", status["errors"][0])

    def test_live_shop_database_is_refused(self):
        results = mc.collect_sites(self.config(stats_db="/var/lib/sealedbox/shop.sqlite"), NOW)
        self.assertIn("refusing to open the live shop database", results["sealedbox"][1]["errors"][0])

    def test_stale_export_and_failed_refresh_are_notes(self):
        config = self.config(export_command=["false"])
        make_stats_db(config["stats_db"], exported_at="2027-01-02T06:00:00Z")
        data, status = mc.collect_sites(config, NOW)["sealedbox"]
        self.assertEqual(status["status"], "ok")
        self.assertEqual(status["notes"], ["export refresh failed (exit 1); using the existing copy",
                                           "export is 245 min old; numbers may be out of date"])
        self.assertTrue(data["export"]["stale"])
        self.assertEqual(data["export"]["refresh_error"], "exit 1")

    def test_database_is_opened_read_only(self):
        config = self.config()
        make_stats_db(config["stats_db"])
        os.chmod(config["stats_db"], 0o400)
        os.chmod(self.root, 0o500)  # no journal could be created either
        self.addCleanup(os.chmod, self.root, 0o700)
        data, status = mc.collect_sites(config, NOW)["zerooverhead"]
        self.assertEqual((status["status"], data["windows"]["last_24h"]["pageviews"]), ("ok", 1))

    def test_today_starts_at_prague_midnight(self):
        starts = mc.window_starts(NOW)
        self.assertEqual(mc.iso_z(starts["today"]), "2027-01-01T23:00:00Z")
        self.assertEqual(mc.iso_z(starts["last_hour"]), "2027-01-02T09:05:00Z")

    def test_missing_nginx_log_is_an_error_with_the_privacy_note(self):
        entry = {"key": "dailylethal", "access_log": os.path.join(self.root, "nginx", "access.log")}
        data, status = mc.collect_nginx(entry, NOW)
        self.assertIsNone(data)
        self.assertEqual(status["status"], "error")
        os.makedirs(os.path.join(self.root, "nginx"))
        data, status = mc.collect_nginx(entry, NOW)
        self.assertIn("access log not found", status["errors"][0])

    def test_broken_rotated_file_keeps_the_rest(self):
        directory = os.path.join(self.root, "nginx")
        os.makedirs(directory)
        with open(os.path.join(directory, "access.log"), "w", encoding="utf-8") as handle:
            handle.write('[02/Jan/2027:10:30:00 +0100] "GET / HTTP/1.1" 200 5 rt=0.0\n')
        with open(os.path.join(directory, "access.log.2.gz"), "w", encoding="utf-8") as handle:
            handle.write("this is not gzip")
        for name in os.listdir(directory):
            os.utime(os.path.join(directory, name), (NOW.timestamp(),) * 2)
        data, status = mc.collect_nginx({"key": "d", "access_log": os.path.join(directory, "access.log")}, NOW)
        self.assertEqual(status["status"], "partial")
        self.assertIn("cannot read access.log.2.gz", status["errors"][0])
        self.assertEqual(data["windows"]["last_hour"]["page_loads"], 1)


class StaticFiles(unittest.TestCase):
    def read(self, *parts):
        with open(os.path.join(HERE, *parts), encoding="utf-8") as handle:
            return handle.read()

    def test_systemd_units(self):
        service = self.read("systemd", "metrics-collect.service")
        for line in ("Type=oneshot", "ExecStart=%h/bin/metrics-collect", "TimeoutStartSec=10min", "Nice=10"):
            self.assertIn(line, service.splitlines())
        timer = self.read("systemd", "metrics-collect.timer")
        for line in ("OnCalendar=*-*-* *:05:00", "RandomizedDelaySec=120", "Persistent=true", "AccuracySec=1min"):
            self.assertIn(line, timer.splitlines())
        dashboard = self.read("systemd", "metrics-dashboard.service")
        self.assertIn("Restart=on-failure", dashboard.splitlines())
        self.assertIn("ExecStart=%h/bin/metrics-dashboard-serve --dir %h/metrics/www --bind 192.168.0.15 --port 8090",
                      dashboard.splitlines())
        self.assertLess(mc.RUN_BUDGET + mc.TIMEOUT, 10 * 60)  # the collector stops before systemd kills it
        self.assertNotIn("network-online.target", service)  # a system target: it does not exist for user units

    def test_board_sync_units(self):
        service = self.read("systemd", "board-sync.service")
        for line in ("Type=oneshot", "ExecStart=%h/bin/board-sync"):
            self.assertIn(line, service.splitlines())
        self.assertNotIn("network-online.target", service)
        timer = self.read("systemd", "board-sync.timer")
        for line in ("OnCalendar=*:0/5", "RandomizedDelaySec=30", "Persistent=true", "WantedBy=timers.target"):
            self.assertIn(line, timer.splitlines())

    def test_nothing_binds_publicly_and_no_secret_names_in_units(self):
        self.assertFalse(os.path.exists(os.path.join(HERE, "nginx")))  # the dashboard has no reverse proxy
        for name in ("metrics-collect.service", "metrics-collect.timer", "metrics-dashboard.service",
                     "board-sync.service", "board-sync.timer"):
            text = self.read("systemd", name)
            self.assertNotIn("0.0.0.0", text)
            self.assertNotRegex(text.lower(), r"token|api_key|secret|environment")

    def test_dashboard_is_home_network_only(self):
        # No public hostname, tunnel, Cloudflare Access or reverse proxy for the dashboard, anywhere.
        names = ["README.md", "metrics-dashboard-serve", "metrics_collect.py", "metrics_summary.py", "board_sync.py"]
        names += [os.path.join("systemd", name) for name in os.listdir(os.path.join(HERE, "systemd"))]
        for name in names:
            text = self.read(name)
            for forbidden in ("dash.zerooverhead", "stats.zerooverhead", "Cloudflare", "cloudflared", "proxy_pass",
                              "sites-available", "8095", "0.0.0.0:"):
                self.assertNotIn(forbidden, text, name)
        readme = self.read("README.md")
        for expected in ("http://192.168.0.15:8090/", "no login",
                         "sudo ufw allow from 192.168.0.0/24 to any port 8090 proto tcp comment 'metrics dashboard (LAN only)'"):
            self.assertIn(expected, readme)


if __name__ == "__main__":
    unittest.main()
