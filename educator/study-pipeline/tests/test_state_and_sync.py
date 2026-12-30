import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

from pipeline import state, sync_helper
from pipeline.common import PipelineError, read_json


def quiet(func, argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return func(argv)


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.json"
        patch = mock.patch.object(state, "STATE_PATH", self.path)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(state, "VIDEO_ROOTS", (Path(tmp.name) / "review",))
        patch.start()
        self.addCleanup(patch.stop)

    def done(self, date, kind="en_short"):
        return state.quota(state.load(self.path), date)[kind]["done"]

    def test_empty_state_shows_targets(self):
        quota = state.quota(state.load(self.path), "2026-12-30")
        self.assertEqual({k: q["remaining"] for k, q in quota.items()},
                         {"en_short": 5, "es_short": 2, "en_long": 1})

    def test_published_counts_once_per_project_and_day(self):
        args = ["record", "--project", "a", "--kind", "en_short", "--date", "2026-12-30"]
        self.assertEqual(quiet(state.main, args), 0)
        quiet(state.main, args)
        quiet(state.main, ["record", "--project", "b", "--status", "rendering", "--date", "2026-12-30"])
        self.assertEqual(self.done("2026-12-30"), 1)
        self.assertEqual(self.done("2026-12-31"), 0)

    def test_remaining_never_goes_negative(self):
        for name in "ab":
            quiet(state.main, ["record", "--project", name, "--kind", "en_long", "--date", "2026-12-30"])
        self.assertEqual(state.quota(state.load(self.path), "2026-12-30")["en_long"]["remaining"], 0)

    def test_reset_clears_only_that_day_and_keeps_projects(self):
        for date in ("2026-12-29", "2026-12-30"):
            quiet(state.main, ["record", "--project", "a", "--kind", "en_short", "--date", date])
        quiet(state.main, ["reset", "--date", "2026-12-30"])
        self.assertEqual((self.done("2026-12-29"), self.done("2026-12-30")), (1, 0))
        self.assertIn("a", state.load(self.path)["projects"])

    def test_published_needs_a_kind(self):
        self.assertEqual(quiet(state.main, ["record", "--project", "a"]), 1)

    def test_mark_synced(self):
        quiet(state.main, ["mark-synced", "--project", "a"])
        self.assertTrue(read_json(self.path)["projects"]["a"]["synced"])

    def test_corrupt_state_is_an_error_not_a_reset(self):
        self.path.write_text("{broken")
        self.assertEqual(quiet(state.main, ["show"]), 1)
        self.assertEqual(self.path.read_text(), "{broken")


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in sync_helper.REQUIRED_FILES:
            (self.dir / name).write_text(name)

    def verify(self):
        return quiet(sync_helper.main, ["verify", "--manifest", str(self.dir / "sync_manifest.json"),
                                        "--box-dir", str(self.dir)])

    def test_prepare_then_verify(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sync_helper.main(["prepare", "--project-dir", str(self.dir), "--box-dir", "/box/p/"])
        self.assertEqual(code, 0)
        self.assertIn("-> /box/p/final.mp4", out.getvalue())
        self.assertIn("--manifest /box/p/sync_manifest.json", out.getvalue())
        self.assertEqual(self.verify(), 0)
        (self.dir / "final.mp4").write_text("changed")
        self.assertEqual(self.verify(), 2)
        (self.dir / "final.mp4").unlink()
        self.assertEqual(self.verify(), 2)

    def test_missing_required_file(self):
        (self.dir / "script.md").unlink()
        self.assertEqual(quiet(sync_helper.main, ["prepare", "--project-dir", str(self.dir),
                                                  "--box-dir", "/box"]), 2)

    def test_names_cannot_leave_the_project(self):
        for name in ("../x", "/etc/hosts"):
            with self.assertRaises(PipelineError):
                sync_helper.prepare(self.dir, "/box", files=[name])


if __name__ == "__main__":
    unittest.main()
