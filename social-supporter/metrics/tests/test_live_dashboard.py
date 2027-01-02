"""The live dashboard: what the collector writes into www/, the static server's headers, and
(when node is installed) the inline script run against a fake DOM."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
import urllib.request

from fixtures import NOW, full_api, make_env, mc

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")

BOARD = {
    "generated_at": "2027-01-02T09:00:00Z",
    "projects": [
        {"title": "Alpha <img onerror=x>", "owner": "Josef", "status": "active", "waiting_on": "Neon",
         "next_steps": ["ship it", "<b>test</b> it"], "updated": "2027-01-01", "stale": True, "unknown": {"deep": [1, 2]}},
        {"name": "Beta", "status": "active", "url": "javascript:alert(1)", "stale": False, "waiting_on": "none"},
        {"name": "Gamma", "state": "paused", "waiting": ["Josef", "Neon"], "next": "- one\n- two",
         "url": "https://github.com/example/gamma"},
        "not a project", None, 7,
    ],
}
README = """# Board

<!-- generated -->
Intro with **bold**, `code <b>`, a [good link](https://example.org/x) and a [bad link](javascript:alert(1)).
<script>alert(1)</script>

## Active
- first item
- second **item**

1. numbered

| Project | Owner |
|---|---|
| Alpha | Josef |

```
raw <code> block
```
"""


def collect_into(root):
    """Run the collector once; returns (www dir, page text)."""
    config = make_env(root)
    with contextlib.redirect_stdout(io.StringIO()):
        mc.run(config, now=NOW, transport=full_api())
    mc.SECRETS.clear()
    www = os.path.join(config["output_dir"], "www")
    with open(os.path.join(www, "index.html"), encoding="utf-8") as handle:
        return www, handle.read()


def inline_script(page):
    head, _, rest = page.partition("<script>")
    script, _, tail = rest.partition("</script>")
    assert script and "<script" not in head + tail, "expected exactly one inline script"
    return script


class CollectorOutput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.www, cls.page = collect_into(cls.temp.name)

    def test_www_gets_the_same_snapshot_as_latest_json(self):
        with open(os.path.join(self.www, "latest.json"), encoding="utf-8") as handle:
            served = handle.read()
        with open(os.path.join(os.path.dirname(self.www), "latest.json"), encoding="utf-8") as handle:
            self.assertEqual(served, handle.read())
        self.assertEqual(json.loads(served)["generated_at"]["utc"], "2027-01-02T10:05:00Z")
        self.assertEqual([name for name in os.listdir(self.www) if name.startswith(".tmp.")], [])

    def test_page_is_a_shell_with_two_views_and_one_inline_script(self):
        page = self.page
        for expected in ('<nav id="tabs" hidden>', 'href="#metrics"', 'href="#projects"', '<div id="metrics">',
                         '<div id="projects" hidden>', 'data-utc="2027-01-02T10:05:00Z"', "<noscript>",
                         "prefers-color-scheme:dark"):
            self.assertIn(expected, page)
        script = inline_script(page)
        for expected in ('"latest.json"', '"board.json"', '"board-readme.md"', "visibilitychange", "hashchange",
                         "could not refresh", "board not synced yet"):
            self.assertIn(expected, script)
        # Data only ever enters the page as text nodes, and nothing is loaded from elsewhere.
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "http://", "import("):
            self.assertNotIn(forbidden, script)
        self.assertNotIn("https://", script.replace("https://www.youtube.com/watch?v=", ""))
        # Opened from a phone on the LAN: the only fetch takes the bare file names above, relative
        # to wherever the page came from, and no host is written into the page.
        self.assertEqual(script.count("fetch("), 1)
        self.assertIn("fetch(name, ", script)
        for forbidden in ("192.168.", "127.0.0.1", "localhost", "dash.zerooverhead", "stats.zerooverhead",
                          "location.host", "location.origin", "<base"):
            self.assertNotIn(forbidden, page)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_inline_script_is_valid_javascript(self):
        path = os.path.join(self.temp.name, "inline.js")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(inline_script(self.page))
        result = subprocess.run([NODE, "--check", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(NODE, "node is not installed")
class ScriptInFakeDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.www, page = collect_into(cls.temp.name)
        cls.script = os.path.join(cls.temp.name, "inline.js")
        with open(cls.script, "w", encoding="utf-8") as handle:
            handle.write(inline_script(page))

    def setUp(self):
        for name in ("board.json", "board-readme.md"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(os.path.join(self.www, name))

    def put(self, name, content):
        with open(os.path.join(self.www, name), "w", encoding="utf-8") as handle:
            handle.write(content if isinstance(content, str) else json.dumps(content))

    def render(self, page_hash="", broken="", stalled=""):
        result = subprocess.run([NODE, os.path.join(HERE, "tests", "dom_harness.js"), self.script, self.www, page_hash, broken,
                                 stalled],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_metrics_view_renders_the_snapshot_as_text(self):
        dom = self.render()
        metrics = dom["metrics"]["text"]
        for expected in ("sealedbox.cz ✓ ok", "Facebook", "Followers120", "Instagram @sealedbox.cz", "New <b>boxes</b> in stock",
                         "Eva <i>N</i>", "<script>alert(1)</script> nice", "/p/<x>", "dailylethal ✕ error", "no data",
                         "no page token for this brand", "YouTube – disabled", "disabled (no API key)",
                         "zerooverhead.dev", "dailylethal.com", "Visitors and referrers: unavailable", "facebook: unavailable"):
            self.assertIn(expected, metrics)
        self.assertNotIn("server-rendered metrics", metrics)
        for tag in ("script", "b", "i", "img"):  # markup inside the data stayed text
            self.assertNotIn(tag, dom["metrics"]["tags"])
        self.assertIn(["New <b>boxes</b> in stock", "https://www.facebook.com/P1/posts/A"], dom["metrics"]["links"])
        self.assertEqual(dom["updated"]["text"],
                         "Last updated: 2027-01-02 11:05 CET (Europe/Prague) · no earlier run to compare with yet")
        self.assertRegex(dom["age"]["text"], r"^· updated (\d+ (min|h) ago|less than a minute ago)$")
        self.assertEqual(dom["note"]["text"], "")
        self.assertEqual((dom["tabs"]["hidden"], dom["metrics"]["hidden"], dom["projects"]["hidden"]), (False, False, True))
        self.assertEqual((dom["tab-metrics"]["classes"], dom["tab-projects"]["classes"]), (["on"], []))

    def test_projects_view_from_board_json(self):
        self.put("board.json", BOARD)
        dom = self.render("#projects")
        self.assertEqual((dom["metrics"]["hidden"], dom["projects"]["hidden"]), (True, False))
        self.assertEqual(dom["tab-projects"]["classes"], ["on"])
        text = dom["projects"]["text"]
        for expected in ("3 projects · board generated 02 Jan, 10:00 (Europe/Prague)", "Waiting on",
                         "Neon: Alpha <img onerror=x>, Gamma", "Josef: Gamma", "active (2)", "paused (1)",
                         "Alpha <img onerror=x> stale", "owner: Josef · updated 2027-01-01", "Waiting on: Neon",
                         "Waiting on: Josef, Neon", "ship it", "<b>test</b> it", "one", "two"):
            self.assertIn(expected, text)
        self.assertNotIn("deep", text)          # unknown fields are ignored
        self.assertNotIn("not a project", text)
        self.assertIn("stale", dom["projects"]["classes"])
        self.assertEqual(dom["projects"]["links"], [["Gamma", "https://github.com/example/gamma"]])  # no javascript: link
        for tag in ("img", "b", "script"):
            self.assertNotIn(tag, dom["projects"]["tags"])

    def test_board_json_may_be_a_plain_list(self):
        self.put("board.json", [{"name": "Solo", "status": "done"}])
        text = self.render()["projects"]["text"]
        self.assertIn("1 project", text)
        self.assertIn("done (1)", text)
        self.assertIn("Solo", text)

    def test_readme_fallback_is_rendered_safely(self):
        self.put("board-readme.md", README)
        dom = self.render("#projects")
        text = dom["projects"]["text"]
        for expected in ("showing the board README", "Board", "Intro with bold, code <b>, a good link and a bad link.",
                         "<script>alert(1)</script>", "first item", "second item", "numbered", "Alpha", "Josef",
                         "raw <code> block"):
            self.assertIn(expected, text)
        self.assertNotIn("generated", text)
        self.assertNotIn("**", text)
        for tag in ("h2", "h3", "ul", "ol", "li", "table", "th", "td", "strong", "code", "pre", "a", "p"):
            self.assertIn(tag, dom["projects"]["tags"])
        self.assertNotIn("script", dom["projects"]["tags"])
        self.assertEqual(dom["projects"]["links"], [["good link", "https://example.org/x"]])

    def test_unusable_board_json_falls_back_to_the_readme(self):
        self.put("board.json", {"something": "else"})
        self.put("board-readme.md", "# Fallback\n")
        self.assertIn("Fallback", self.render()["projects"]["text"])

    def test_board_not_synced_yet(self):
        dom = self.render()
        self.assertEqual(dom["projects"]["text"], "board not synced yet")
        self.assertEqual(dom["note"]["text"], "")

    def test_failed_refresh_keeps_the_last_render_and_says_so(self):
        self.put("board.json", "{broken")
        dom = self.render("", "latest.json")
        self.assertEqual(dom["metrics"]["text"], "server-rendered metrics")
        self.assertIn("could not refresh (metrics: HTTP 500; projects: ", dom["note"]["text"])
        self.assertIn("showing the last good data", dom["note"]["text"])
        self.assertRegex(dom["age"]["text"], "updated")  # still counted from the page's own data-utc

    def test_stalled_request_times_out_and_does_not_block_later_refreshes(self):
        dom = self.render("", "", "latest.json")
        self.assertEqual(dom["metrics"]["text"], "server-rendered metrics")
        self.assertEqual(dom["note"]["text"],
                         "could not refresh (metrics: timed out after 20 s); showing the last good data")
        self.assertEqual(dom["projects"]["text"], "board not synced yet")
        # Two refreshes of three requests each: the second one was not skipped as "busy".
        self.assertEqual(dom["fetches"], 6)

    def test_every_request_has_a_20_s_timeout(self):
        with open(self.script, encoding="utf-8") as handle:
            script = handle.read()
        self.assertIn("FETCH_TIMEOUT_MS = 20000", script)
        self.assertIn("signal: control.signal", script)


def load_server():
    loader = importlib.machinery.SourceFileLoader("dashboard_serve_live", os.path.join(HERE, "metrics-dashboard-serve"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("dashboard_serve_live", loader))
    loader.exec_module(module)
    module.Handler.log_message = lambda *args: None
    return module


class StaticServerHeaders(unittest.TestCase):
    def test_silent_client_is_dropped_after_the_request_timeout(self):
        module = load_server()
        self.assertEqual(module.Handler.timeout, 30)
        module.Handler.timeout = 0.2
        with tempfile.TemporaryDirectory() as root:
            server = module.make_server(root, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) as client:
                    self.assertEqual(client.recv(1), b"")  # closed by the server; a timeout error if it never is
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_json_is_served_as_json_without_caching(self):
        module = load_server()
        with tempfile.TemporaryDirectory() as root:
            for name, content in (("latest.json", '{"a": 1}'), ("board.json", "[]"), ("board-readme.md", "# hi")):
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write(content)
            server = module.make_server(root, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                base = f"http://127.0.0.1:{server.server_address[1]}/"
                for name in ("latest.json", "board.json"):
                    with opener.open(base + name, timeout=5) as response:
                        self.assertEqual(response.headers["Content-Type"], "application/json")
                        self.assertEqual(response.headers["Cache-Control"], "no-cache")
                        json.loads(response.read())
                with opener.open(base + "board-readme.md", timeout=5) as response:
                    self.assertTrue(response.headers["Content-Type"].startswith("text/markdown"))
                    self.assertEqual(response.headers["Cache-Control"], "no-cache")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
