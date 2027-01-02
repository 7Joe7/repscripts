import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from fixtures import NOW, TOKEN, full_api, make_env, mc

import metrics_summary as ms

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def summary(argv, now):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = ms.main(argv, now=now)
    return code, out.getvalue()


class SummaryFromCollectorOutput(unittest.TestCase):
    """Runs the real collector twice (now and 24 h later) and summarises its latest.json."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        config = make_env(cls.temp.name, youtube_key=True)
        api = full_api()
        cls.later = NOW + timedelta(hours=24)
        with contextlib.redirect_stdout(io.StringIO()):
            mc.run(config, now=NOW, transport=api)
            api.set("/P1?fields=followers_count", {"followers_count": 125, "fan_count": 118})
            api.set("/M1/comments", {"data": [
                {"id": "IC9", "text": "is it\nback in stock?", "username": "petr", "timestamp": "2027-01-03T08:00:00+0000"}]})
            mc.run(config, now=cls.later, transport=api)
        mc.SECRETS.clear()
        cls.file = os.path.join(config["output_dir"], "latest.json")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_text_summary(self):
        code, text = summary(["--file", self.file], self.later + timedelta(minutes=10))
        self.assertEqual(code, 0)
        for expected in (
            "Metrics, last updated 03 Jan 2027 11:05 CET (10 min ago)",
            "Changes in brackets are vs 02 Jan 11:05",
            "  Facebook: followers 125 (+5), page likes 118 (±0)",
            "    30 d: posts 1 (±0), reactions 4 (±0), comments 1 (±0), shares –, views 50 (±0), reach 40 (±0)",
            "    top post: \"New <b>boxes</b> in stock\" (01 Jan): 4 reactions, 1 comments, 50 views",
            "  Instagram: followers 300 (±0)",
            "New comments since 02 Jan 07:00 CET: 1",
            "  sealedbox.cz IG comment by petr (03 Jan 09:00): is it back in stock?",
            "  Built From Zero Labs: subscribers 10 (±0), views 1,000 (±0), videos 2 (±0)",
            "    latest: \"Newer <video>\" (30 Dec): 30 views, 2 likes, – comments",
            "  Hecho Desde Cero Labs: subscribers hidden, views 500 (±0), videos 1 (±0)",
            "\ndailylethal: no data (error)\n",
            "Problems",
            "  meta.dailylethal: no page token for this brand in the secrets file",
            "Notes",
            "  meta.sealedbox: facebook messages unavailable: needs pages_messaging permission",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("WARN", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("love it", text)  # seen a day earlier, before the 07:00 cut-off

    def test_since_options(self):
        now = self.later + timedelta(minutes=10)
        _, text = summary(["--file", self.file, "--since-hours", "0.1"], now)
        self.assertIn("New comments since 03 Jan 11:09 CET: none", text)
        _, text = summary(["--file", self.file, "--since", "2026-12-01 00:00"], now)
        self.assertIn("New comments since 01 Dec 00:00 CET: 4", text)
        self.assertIn("IG reply by sealedbox.cz", text)
        _, text = summary(["--file", self.file, "--since", "2027-01-03T10:05:00Z"], now)
        self.assertIn("New comments since 03 Jan 11:05 CET: 1", text)

    def test_stale_data_is_flagged(self):
        _, text = summary(["--file", self.file], self.later + timedelta(hours=5))
        self.assertIn("(300 min ago)", text)
        self.assertIn("WARN: the data is stale", text)

    def test_json_output(self):
        code, text = summary(["--file", self.file, "--json"], self.later + timedelta(hours=5))
        data = json.loads(text)
        self.assertEqual(code, 0)
        self.assertTrue(data["stale"])
        self.assertEqual(data["age_minutes"], 300)
        self.assertEqual([comment["id"] for comment in data["new_comments"]], ["IC9"])
        self.assertEqual(data["counters"]["meta.sealedbox.fb.followers"], 125)
        self.assertEqual(data["changes_24h"]["values"]["meta.sealedbox.fb.followers"], 5)
        self.assertIn("meta.dailylethal", data["problems"]["no page token for this brand in the secrets file"])


class SummaryEdgeCases(unittest.TestCase):
    def test_website_lines(self):
        windows = {name: {"visitors": n, "pageviews": n * 2, "product_views": 10, "add_to_cart_actions": 2,
                          "add_to_cart_units": 3, "checkout_starts": 1, "orders": 1, "restock_signups": 0,
                          "not_found": 2, "js_errors": 0}
                   for name, n in (("last_hour", 1), ("today", 5), ("last_24h", 9), ("last_7d", 40))}
        nginx = {name: {"requests": n, "page_loads": 2, "blocked_401": n - 3, "not_found": 1}
                 for name, n in (("last_hour", 4), ("today", 30), ("last_24h", 200), ("last_7d", 900))}
        latest = {
            "generated_at": {"utc": "2027-01-02T10:05:00Z"},
            "websites": {"sealedbox": {"kind": "analytics", "label": "sealedbox.cz", "windows": windows},
                         "dailylethal": {"kind": "nginx", "label": "dailylethal.com", "windows": nginx}},
            "deltas": {"day": {"at": "2027-01-01T10:05:00Z", "values": {
                "web.sealedbox.last_24h.visitors": 2, "web.sealedbox.last_24h.pageviews": -5,
                "web.sealedbox.last_24h.orders": 1, "web.dailylethal.last_24h.requests": 50}}},
            "sources": {"youtube": {"status": "disabled", "errors": [], "notes": ["disabled (no API key)"]}},
        }
        text = ms.render(latest, NOW, ms.default_since(NOW))
        for expected in (
            "  sealedbox.cz (visitors / pageviews): today 5 / 10 · 24 h 9 (+2) / 18 (−5) · 7 d 40 / 80",
            "    funnel 24 h: product views 10 · add-to-cart 2 actions (3 units) · checkout starts 1 · orders 1 (+1) · restock signups 0",
            "    24 h: 404s 2, JS errors 0",
            "  dailylethal.com: requests today 30 · 24 h 200 (+50) · 7 d 900",
            "    24 h: page loads 2, blocked by basic auth (401) 197, 404s 1; visitors and referrers unavailable",
            "YouTube\n  disabled (no API key)",
            "New comments since 01 Jan 07:00 CET: none",
        ):
            self.assertIn(expected, text)

    def test_default_since_is_yesterday_7am_prague(self):
        self.assertEqual(ms.default_since(NOW), datetime(2027, 1, 1, 6, 0, tzinfo=timezone.utc))
        summer = datetime(2027, 7, 10, 5, 1, tzinfo=timezone.utc)  # 07:01 CEST
        self.assertEqual(ms.default_since(summer), datetime(2027, 7, 9, 5, 0, tzinfo=timezone.utc))

    def test_missing_and_unreadable_files_are_reported(self):
        with tempfile.TemporaryDirectory() as root:
            missing = os.path.join(root, "latest.json")
            code, text = summary(["--file", missing], NOW)
            self.assertEqual(code, 0)
            self.assertIn("Metrics: no data.", text)
            self.assertIn("not found", text)
            code, text = summary(["--file", missing, "--json"], NOW)
            self.assertIn("not found", json.loads(text)["error"])
            with open(missing, "w", encoding="utf-8") as handle:
                handle.write("{broken")
            code, text = summary(["--file", missing], NOW)
            self.assertEqual(code, 0)
            self.assertIn("cannot read", text)

    def test_snapshot_without_any_data_still_renders(self):
        text = ms.render({"generated_at": {}, "sources": {"web.sealedbox": {"status": "error", "errors": ["db gone"], "notes": []}}},
                         NOW, ms.default_since(NOW))
        self.assertIn("WARN: the data is stale", text)
        self.assertIn("  sealedbox: no data (error)", text)
        self.assertIn("  web.sealedbox: db gone", text)


class DashboardServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("dashboard_serve", os.path.join(HERE, "metrics-dashboard-serve"))
        cls.module = importlib.util.module_from_spec(importlib.util.spec_from_loader("dashboard_serve", loader))
        loader.exec_module(cls.module)
        cls.module.Handler.log_message = lambda *args: None  # keep the test output quiet

    def get(self, port, path="/"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
            return response.read()

    def test_defaults_are_the_lan_address_and_never_a_wildcard(self):
        self.assertEqual((self.module.LOOPBACK, self.module.DEFAULT_BIND, self.module.DEFAULT_PORT),
                         ("127.0.0.1", "192.168.0.15", 8090))
        self.assertEqual(self.module.bind_address("192.168.0.15"), "192.168.0.15")
        for refused in ("0.0.0.0", "", "::", "smurf", "192.168.0.15:8090"):
            with self.assertRaises(ValueError):
                self.module.bind_address(refused)
        with contextlib.redirect_stderr(io.StringIO()), unittest.mock.patch("sys.argv", ["serve", "--bind", "0.0.0.0"]):
            with self.assertRaises(SystemExit) as caught:
                self.module.main()
        self.assertEqual(caught.exception.code, 2)

    def test_lan_bind_is_retried_until_it_works(self):
        real, calls = self.module.make_server, []

        def flaky(directory, port, host):  # the LAN address appears on the third attempt
            calls.append(host)
            if len(calls) < 3:
                raise OSError(99, "Cannot assign requested address")
            server = real(directory, 0, "127.0.0.1")
            bound.append(server.server_address[1])
            return server

        bound, stop, out = [], threading.Event(), io.StringIO()
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "index.html"), "w", encoding="utf-8") as handle:
                handle.write("<p>lan</p>")
            with unittest.mock.patch.object(self.module, "make_server", flaky), contextlib.redirect_stdout(out):
                thread = threading.Thread(target=self.module.serve_lan, args=(root, "192.168.0.15", 8090, stop, 0.02))
                thread.start()
                try:
                    deadline = time.monotonic() + 5
                    while not bound and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(calls, ["192.168.0.15"] * 3)
                    self.assertEqual(self.get(bound[0]), b"<p>lan</p>")
                finally:
                    stop.set()
                    thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2, lines)  # one line for the failures, not one per attempt
        self.assertIn("cannot bind 192.168.0.15:8090", lines[0])
        self.assertIn("retrying every 0.02 s", lines[0])
        self.assertIn("on http://192.168.0.15:8090", lines[1])

    def test_keeps_serving_on_loopback_while_the_lan_address_is_missing(self):
        # 192.0.2.1 (TEST-NET-1) is never a local address, like the LAN address before the network is up.
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "index.html"), "w", encoding="utf-8") as handle:
                handle.write("<p>local</p>")
            process = subprocess.Popen(
                [sys.executable, os.path.join(HERE, "metrics-dashboard-serve"), "--dir", root, "--bind", "192.0.2.1",
                 "--port", "0"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                first = process.stdout.readline()
                self.assertIn("on http://127.0.0.1:", first)
                port = int(first.rsplit(":", 1)[1])
                self.assertIn(f"cannot bind 192.0.2.1:{port}", process.stdout.readline())
                self.assertEqual(self.get(port), b"<p>local</p>")
                self.assertIsNone(process.poll())
            finally:
                process.terminate()
                process.communicate(timeout=10)

    def test_serves_loopback_without_listings(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "index.html"), "w", encoding="utf-8") as handle:
                handle.write("<p>hello</p>")
            os.makedirs(os.path.join(root, "sub"))
            server = self.module.make_server(root, 0)
            host, port = server.server_address
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertEqual(host, "127.0.0.1")
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as response:
                    self.assertEqual(response.read(), b"<p>hello</p>")
                    self.assertEqual(response.headers["X-Robots-Tag"], "noindex, nofollow")
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    opener.open(f"http://127.0.0.1:{port}/sub/", timeout=5)
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
