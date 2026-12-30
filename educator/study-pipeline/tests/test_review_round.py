import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

from pipeline import review_round
from pipeline.review_round import parse_verdict


class VerdictTests(unittest.TestCase):
    def test_formats_seen_in_real_reviews(self):
        cases = {
            "Verdict: APPROVE\n\nNo fixes.": "APPROVE",
            "verdict: revise": "REVISE",
            "# Review\n\n**VERDICT: REVISE**": "REVISE",
            "# Review\n\n**Verdict:** **APPROVE** (for `p1c2` narration)": "APPROVE",
            "Verdict: REVISE (table only; the narration and audio are approved)": "REVISE",
            "The check is finished and my verdict is **APPROVE**, but the file isn't saved": "APPROVE",
            "a\nb\nc\nd\ne\nf\n\nFinal Verdict: APPROVE": "APPROVE",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_verdict(text), expected)

    def test_first_lines_win_over_later_mentions(self):
        self.assertEqual(parse_verdict("Verdict: APPROVE\n\nCycle 1 verdict: REVISE is resolved."), "APPROVE")

    def test_unclear_output_has_no_verdict(self):
        for text in ("", "I approve of this.", "Verdict: The tone is right.", "Verdict: NOT APPROVED",
                     'Reply with "Verdict: APPROVE" or "Verdict: REVISE".',
                     "x\n" * 6 + "Verdict: APPROVE\nVerdict: REVISE"):
            with self.subTest(text=text):
                self.assertIsNone(parse_verdict(text))


class RoundTests(unittest.TestCase):
    """Full rounds with small Python scripts in place of the real reviewers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "script.md").write_text("hello")
        self.round_dir = self.dir / "review_p1c1"

    def run_round(self, claude, neon, *extra):
        code = {"claude": claude, "neon": neon}
        out = io.StringIO()
        with mock.patch.object(review_round, "reviewer_command",
                               lambda name, prompt: [sys.executable, "-c", code[name]]), \
                mock.patch.object(review_round.signal, "signal"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = review_round.main(["--project", "demo", "--stage", "script", "--round", "1",
                                        "--review-dir", str(self.dir), "--subject", "ai_maths",
                                        "--script", "script.md", *extra])
        return status, out.getvalue()

    def test_all_approve(self):
        status, out = self.run_round("print('Verdict: APPROVE')", "print('Verdict: APPROVE')")
        self.assertEqual(status, 0)
        self.assertIn("APPROVE", out)
        self.assertEqual((self.round_dir / "claude.done").read_text().strip(), "0")
        self.assertEqual(json.loads((self.round_dir / "summary.json").read_text())["overall"], "APPROVE")
        self.assertIn("SCRIPT", (self.round_dir / "claude_prompt.txt").read_text())

    def test_one_revise(self):
        status, out = self.run_round("print('Verdict: REVISE\\nFix beat 2')", "print('Verdict: APPROVE')")
        self.assertEqual(status, 2)
        self.assertIn("Fix beat 2", out)

    def test_error_beats_revise(self):
        status, _ = self.run_round("print('Verdict: REVISE')", "import sys; sys.exit(3)")
        self.assertEqual(status, 1)

    def test_unparseable_verdict(self):
        status, _ = self.run_round("print('looks fine')", "print('Verdict: APPROVE')")
        self.assertEqual(status, 1)

    def test_timeout_is_an_error_and_can_be_retried(self):
        status, _ = self.run_round("import time; time.sleep(60)", "print('Verdict: APPROVE')", "--timeout", "1")
        self.assertEqual(status, 1)
        self.assertEqual((self.round_dir / "claude.done").read_text().strip(), "124")
        status, _ = self.run_round("print('Verdict: APPROVE')", "print('Verdict: APPROVE')")
        self.assertEqual(status, 0)

    def test_finished_round_is_not_overwritten(self):
        self.run_round("print('Verdict: REVISE')", "print('Verdict: APPROVE')")
        status, _ = self.run_round("print('Verdict: APPROVE')", "print('Verdict: APPROVE')")
        self.assertEqual(status, 1)
        self.assertIn("REVISE", (self.round_dir / "claude.md").read_text())

    def test_dry_run_writes_nothing(self):
        status, out = self.run_round("", "", "--dry-run")
        self.assertEqual(status, 0)
        self.assertIn("Verdict: APPROVE", out)
        self.assertFalse(self.round_dir.exists())

    def test_bad_arguments_exit_1(self):
        for extra in (["--reviewers", "bob"], ["--audio", "missing.wav"], ["--stage", "video"]):
            with self.subTest(extra=extra):
                try:
                    status, _ = self.run_round("", "", *extra)
                except SystemExit as exc:
                    status = exc.code
                self.assertEqual(status, 1)

    def test_prompts_follow_stage_language_and_length(self):
        (self.dir / "v.mp4").write_text("")
        _, out = self.run_round("", "", "--dry-run", "--stage", "video", "--video", "v.mp4",
                                "--lang", "es", "--long", "--context", "Beat 2 was redone.")
        for text in ("RENDERED long", "Hecho Desde Cero Labs", "em_alex", "360-720 s", "v.mp4",
                     "LOCKED", "Beat 2 was redone."):
            self.assertIn(text, out)


if __name__ == "__main__":
    unittest.main()
