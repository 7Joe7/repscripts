import contextlib
import hashlib
import hmac
import io
import json
import os
import plistlib
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

import watcher
from pipeline import state
from pipeline.common import PRAGUE, PipelineError, read_json, write_json

DATE = "2026-12-30"
NOW = datetime(2026, 12, 30, 15, 0, tzinfo=PRAGUE).timestamp()
STUDY_PS = "  12 02:00 /opt/bin/manim render /Users/j/.study-review/x/scene.py\n"


class WatcherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cfg = watcher.Config(root / "review", root / "local", root / "state",
                                  secret_file=root / "state" / "wake_secret")
        for folder in (self.cfg.review_root, self.cfg.local_root, self.cfg.state_dir):
            folder.mkdir()
        # Published videos make the day active, so quota_open stays quiet unless a test wants it.
        self.full_day = {k: [str(i) for i in range(n)] for k, n in state.TARGETS.items()}
        self.save_state({})
        self.posts = []

    def save_state(self, projects, days=None):
        write_json(self.cfg.state_dir / "state.json",
                   {"days": {DATE: self.full_day} if days is None else days, "projects": projects})

    def put(self, path, text="", age_minutes=5, root=None):
        path = (root or self.cfg.review_root) / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        stamp = NOW - age_minutes * 60
        os.utime(path, (stamp, stamp))
        return path

    def run_watcher(self, dry_run=False, poster=None, ps_output="", now=NOW):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = watcher.run(self.cfg, dry_run, now, ps_output,
                               poster or (lambda cfg, payload: self.posts.append(payload)))
        self.assertEqual(code, 0)
        return out.getvalue()

    def events(self, **kwargs):
        self.posts.clear()
        self.run_watcher(**kwargs)
        return self.posts[0]["events"] if self.posts else []

    def finished_round(self, folder="demo/review_p1c2"):
        self.put(f"{folder}/claude.md", "Verdict: APPROVE")
        self.put(f"{folder}/neon.md", "Verdict: REVISE")
        self.put(f"{folder}/claude.done", "0")
        return self.put(f"{folder}/neon.done", "0").parent

    def test_silent_without_events(self):
        self.assertEqual(self.run_watcher(), "")
        self.assertEqual(self.posts, [])

    def test_finished_round_is_posted_once(self):
        self.finished_round()
        event, = self.events()
        self.assertEqual((event["type"], event["project"], event["stage"], event["round"]),
                         ("review_complete", "demo", "script", 2))
        self.assertEqual(event["verdicts"], {"claude": "APPROVE", "neon": "REVISE"})
        self.assertEqual(self.events(), [])

    def test_nested_batch_project(self):
        self.finished_round("batch/demo_es/review_p2c1")
        self.assertEqual(self.events()[0]["project"], "batch/demo_es")

    def test_picked_up_and_old_rounds_are_ignored(self):
        (self.finished_round() / ".picked_up").touch()
        self.put("old/review_p1c1/summary.json", "{}", age_minutes=49 * 60)
        self.assertEqual(self.events(), [])

    def test_dry_run_changes_nothing(self):
        self.finished_round()
        payload = json.loads(self.run_watcher(dry_run=True))
        self.assertEqual(len(payload["events"]), 1)
        self.assertEqual(self.posts, [])
        self.assertFalse((self.cfg.state_dir / "watcher_seen.json").exists())

    def test_failed_post_is_retried(self):
        self.finished_round()

        def fail(cfg, payload):
            raise PipelineError("down")

        with self.assertRaises(PipelineError):
            self.run_watcher(poster=fail)
        self.assertEqual(len(self.events()), 1)

    def test_stalled_review_and_running_review(self):
        self.put("slow/review_p1c1/claude.err", age_minutes=50)
        self.put("fresh/review_p1c1/claude.err", age_minutes=10)
        event, = self.events()
        self.assertEqual((event["type"], event["project"], event["waiting_for"]), ("stalled", "slow", ["claude"]))
        self.assertEqual(event["idle_minutes"], 50)

    def test_stalled_render(self):
        self.put("stuck/p2c1/scene.py", age_minutes=60)
        self.put("done/p2c1/scene.py", age_minutes=60)
        self.put("done/p2c1/RENDER_NOTES.md", age_minutes=60)
        self.put("done2/p2c1/scene.py", age_minutes=60)
        self.put("done2/producer_p2c1.done", age_minutes=60)
        event, = self.events()
        self.assertEqual((event["kind"], event["project"]), ("render", "stuck"))

    def mark_synced(self, project):
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(state, "STATE_PATH", self.cfg.state_dir / "state.json"), \
                mock.patch.object(state, "VIDEO_ROOTS", (self.cfg.review_root, self.cfg.local_root)):
            self.assertEqual(state.main(["mark-synced", "--project", project]), 0)

    def test_video_ready_until_synced(self):
        self.put("a/final.mp4")
        self.put("b/delivery_stage/final.mp4")
        self.put("c/final.mp4", root=self.cfg.local_root)
        self.put("d/final.mp4")
        self.put("d/.synced")
        self.mark_synced("b")
        self.assertEqual([e["project"] for e in self.events()], ["a", "c"])

    def test_mark_synced_silences_only_the_current_version(self):
        self.put("a/final.mp4", "one")
        self.mark_synced("a")
        self.assertEqual(self.events(), [])
        self.put("a/final.mp4", "two", age_minutes=4)  # same size, new mtime
        self.assertEqual([e["project"] for e in self.events()], ["a"])
        self.put("a/final.mp4", "three", age_minutes=4)  # new size, same mtime
        self.assertEqual([e["project"] for e in self.events()], ["a"])
        self.put("a/final.mp4", "four!!", age_minutes=3)
        self.mark_synced("a")
        self.assertEqual(self.events(), [])

    def test_quota_open_once_per_inactive_day(self):
        self.save_state({}, days={})
        event, = self.events()
        self.assertEqual((event["type"], event["key"]), ("quota_open", f"quota_open:{DATE}"))
        self.assertEqual(event["remaining"], {"en_short": 5, "es_short": 2, "en_long": 1})
        self.assertEqual(self.events(now=NOW + 3600), [])
        self.assertEqual(self.events(now=NOW + 24 * 3600)[0]["key"], "quota_open:2026-12-31")

    def test_quota_open_only_from_noon_prague(self):
        self.save_state({}, days={})
        noon = datetime(2026, 12, 30, 12, 0, tzinfo=PRAGUE).timestamp()
        self.assertEqual(self.events(now=noon - 1), [])
        self.assertEqual(len(self.events(now=noon)), 1)

    def test_any_activity_today_prevents_quota_open(self):
        self.save_state({}, days={DATE: {"en_short": ["x"]}})  # published, but below target
        self.assertEqual(self.events(), [])
        self.save_state({"x": {"status": "rendered", "updated_at": f"{DATE}T08:00:00+01:00"}}, days={})
        self.assertEqual(self.events(), [])
        self.save_state({}, days={})
        self.assertEqual(self.events(ps_output=STUDY_PS), [])
        for root in (self.cfg.review_root, self.cfg.local_root):
            path = self.put("x/notes.txt", root=root)
            self.assertEqual(self.events(), [])
            path.unlink()
        self.assertEqual(len(self.events()), 1)

    def test_yesterdays_activity_does_not_count(self):
        self.save_state({"x": {"updated_at": "2026-12-29T23:59:00+01:00"}},
                        days={"2026-12-29": {"en_short": ["x"]}})
        self.put("x/notes.txt", age_minutes=15 * 60 + 1)  # 23:59 the evening before
        self.assertEqual([e["type"] for e in self.events()], ["quota_open"])

    def seed(self):
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(watcher, "send") as send:
            self.assertEqual(watcher.seed(self.cfg, NOW, ""), 0)
        send.assert_not_called()

    def files(self):
        return sorted(p for root in (self.cfg.review_root, self.cfg.local_root) for p in root.rglob("*"))

    def test_seed_silences_everything_current(self):
        self.finished_round()
        self.put("slow/review_p1c1/claude.err", age_minutes=50)
        a = self.put("a/final.mp4")
        b = self.put("batch/b/final.mp4", age_minutes=30 * 24 * 60, root=self.cfg.local_root)
        self.save_state({"a": {"status": "rendered"}})
        write_json(self.cfg.state_dir / "watcher_seen.json", {"earlier": "x"})
        before = self.files()
        self.seed()
        self.assertEqual(self.files(), before)
        seen = read_json(self.cfg.state_dir / "watcher_seen.json")
        self.assertEqual(sorted(k.split(":")[0] for k in seen),
                         ["earlier", "review_complete", "stalled", "video_ready"])
        self.assertEqual(read_json(self.cfg.state_dir / "state.json"), {
            "days": {DATE: self.full_day},
            "projects": {"a": {"status": "rendered"}},
            "handled_videos": {str(p): f"0:{int(p.stat().st_mtime)}" for p in (a, b)}})
        self.assertEqual(self.events(), [])
        self.finished_round("new/review_p1c1")
        self.assertEqual([e["project"] for e in self.events()], ["new"])

    def test_rerender_and_new_video_after_seed_are_reported(self):
        def ready():
            out = self.run_watcher(dry_run=True)
            events = [] if out == "no new events\n" else json.loads(out)["events"]
            return [(e["type"], e["project"]) for e in events]

        self.put("a/final.mp4", "first render")
        self.put("batch/b/final.mp4", "old", age_minutes=30 * 24 * 60, root=self.cfg.local_root)
        self.seed()
        self.assertEqual(ready(), [])
        self.put("a/final.mp4", "second, longer render", age_minutes=1)
        self.assertEqual(ready(), [("video_ready", "a")])
        self.put("batch/b/final.mp4", "new", age_minutes=1, root=self.cfg.local_root)
        self.put("a/delivery/final.mp4", "new folder in a seeded project")
        self.put("new/final.mp4", "new project")
        self.assertEqual(ready(), [("video_ready", p) for p in ("a", "a/delivery", "new", "batch/b")])
        self.seed()
        self.assertEqual(ready(), [])

    def test_seed_includes_quota_open(self):
        self.save_state({}, days={})
        self.seed()
        self.assertEqual(self.events(), [])

    def test_process_filter(self):
        ps = ("  11 01:00 claude -p You are reviewing a short study video\n"
              "  12 02:00 /opt/bin/manim render /Users/j/.study-review/x/scene.py\n"
              "  13 03:00 python /Users/j/sealedbox/run.py .study-review\n"
              "  14 04:00 python topdeck study video\n"
              "  15 05:00 /usr/bin/ssh host\n")
        found = watcher.running_processes(ps)
        self.assertEqual([(p["pid"], p["kind"]) for p in found], [(11, "reviewer"), (12, "render")])
        self.assertNotIn("reviewing", json.dumps(found))

    def test_env_template_is_created_private_and_kept(self):
        cfg = watcher.load_config(self.cfg.review_root, self.cfg.local_root, self.cfg.state_dir)
        path = self.cfg.state_dir / "wake.env"
        self.assertEqual((cfg.url, cfg.stall_minutes, cfg.lookback_hours), ("", 45, 48))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.write_text('EDU_WAKE_URL="https://x.test/hook"\nEDU_WATCHER_STALL_MINUTES=30\n')
        cfg = watcher.load_config(self.cfg.review_root, self.cfg.local_root, self.cfg.state_dir)
        self.assertEqual((cfg.url, cfg.stall_minutes), ("https://x.test/hook", 30))

    def test_secret_file_setting(self):
        def secret_file():
            return watcher.load_config(self.cfg.review_root, self.cfg.local_root, self.cfg.state_dir).secret_file

        self.assertEqual(secret_file(), Path.home() / ".study-pipeline/wake_secret")  # from the template
        env = self.cfg.state_dir / "wake.env"
        env.write_text("EDU_WAKE_SECRET=ignored\n")
        self.assertEqual(secret_file(), self.cfg.state_dir / "wake_secret")
        env.write_text("EDU_WAKE_SECRET_FILE=~/other_key\n")
        self.assertEqual(secret_file(), Path.home() / "other_key")

    def test_signature_known_value(self):
        # Expected value computed separately from the HMAC definition, without the hmac module.
        self.assertEqual(watcher.signature("00ff-fake-key", b'{"a":1}', 1700000000),
                         "t=1700000000,v1=3636f82b873ed4873bdf96a014fcc079cbbaebfd4ed3ec0dc9e13216438460a7")

    def test_secret_whitespace_is_stripped(self):
        self.cfg.secret_file.write_text(" \n00ff-fake-key\r\n\n")
        self.assertEqual(watcher.read_secret(self.cfg.secret_file), "00ff-fake-key")

    def test_bad_settings_stop_before_posting(self):
        self.cfg.url = "https://x.test/hook"
        with mock.patch.object(watcher.subprocess, "run") as run:
            with self.assertRaisesRegex(PipelineError, "cannot read the signing key"):
                watcher.post(self.cfg, {})
            self.cfg.secret_file.write_text(" \n")
            with self.assertRaisesRegex(PipelineError, "is empty"):
                watcher.post(self.cfg, {})
            self.cfg.secret_file.write_text("fake-key")
            self.cfg.url = ""
            with self.assertRaisesRegex(PipelineError, "EDU_WAKE_URL"):
                watcher.post(self.cfg, {})
        run.assert_not_called()

    def start_server(self):
        """Point the config at a local webhook; return the list of (headers, raw body) it receives."""
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response({"/bad": 500, "/moved": 302}.get(self.path, 200))
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.cfg.url = f"http://127.0.0.1:{server.server_port}/hook"
        self.cfg.secret_file.write_text("fake-key\n")
        return received

    def assert_signed(self, headers, body):
        self.assertRegex(headers["X-Edu-Signature"], r"\At=\d{10},v1=[0-9a-f]{64}\Z")
        t, v1 = (part.split("=")[1] for part in headers["X-Edu-Signature"].split(","))
        self.assertEqual(v1, hmac.new(b"fake-key", t.encode() + b"." + body, hashlib.sha256).hexdigest())
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertIsNone(headers["Authorization"])

    def test_real_post_with_curl(self):
        received = self.start_server()
        payload = {"text": 'ñ\n@"', "list": [1, 2]}
        with mock.patch.object(watcher.subprocess, "run", wraps=watcher.subprocess.run) as run:
            watcher.post(self.cfg, payload)
        (headers, body), = received
        self.assertEqual(json.loads(body), payload)
        self.assert_signed(headers, body)
        argv = " ".join(run.call_args.args[0])
        for private in (self.cfg.url, "X-Edu-Signature", "fake-key"):
            self.assertNotIn(private, argv)
        for path, status in (("/bad", "500"), ("/moved", "302")):
            self.cfg.url = self.cfg.url.rsplit("/", 1)[0] + path
            with self.assertRaisesRegex(PipelineError, status):
                watcher.post(self.cfg, {})

    def test_test_post(self):
        received = self.start_server()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(watcher.test_post(self.cfg, NOW, STUDY_PS), 0)
            self.cfg.url = self.cfg.url.replace("/hook", "/bad")
            self.assertEqual(watcher.test_post(self.cfg, NOW, ""), 1)
        self.assertEqual(out.getvalue(), "HTTP 200\nHTTP 500\n")
        headers, body = received[0]
        self.assert_signed(headers, body)
        payload = json.loads(body)
        self.assertEqual(list(payload), ["source", "version", "events", "status"])
        self.assertEqual(payload["events"], [{"type": "test", "key": f"test-{int(NOW)}", "note": "wiring test"}])
        self.assertEqual((payload["status"]["date"], len(payload["status"]["running"])), (DATE, 1))
        self.assertFalse((self.cfg.state_dir / "watcher_seen.json").exists())


class PlistTests(unittest.TestCase):
    def test_schedule_and_disabled(self):
        path = Path(__file__).parent.parent / "launchd/com.jerneker.study-pipeline-watcher.plist"
        data = plistlib.loads(path.read_bytes())
        self.assertIs(data["Disabled"], True)
        home = "/Users/jerneker/repscripts/educator/study-pipeline"
        self.assertEqual(data["WorkingDirectory"], home)
        self.assertEqual(data["ProgramArguments"][-1], f"{home}/watcher.py")
        self.assertEqual([(e["Hour"], e["Minute"]) for e in data["StartCalendarInterval"]],
                         [(h, m) for h in range(8, 23) for m in (0, 30)])


if __name__ == "__main__":
    unittest.main()
