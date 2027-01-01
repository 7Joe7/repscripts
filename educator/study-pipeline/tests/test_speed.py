import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

from pipeline import media, speed
from pipeline.common import PipelineError, at_speed

DESCRIPTION = """10:30 News

Intro text, see 2:00.

0:00 Start
- 1:30 Who pays?
(08:15) The end
1:00:01 Extra
"""


def quiet(func, *args):
    """Run a command; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = func([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class ChapterTests(unittest.TestCase):
    def test_only_line_start_times_are_scaled(self):
        text, changes = speed.scale_chapters(DESCRIPTION, 1.5)
        self.assertEqual(text, "<!-- chapters: 1.5x -->\n10:30 News\n\nIntro text, see 2:00.\n\n"
                               "0:00 Start\n- 1:00 Who pays?\n(05:30) The end\n0:40:00 Extra\n")
        self.assertEqual(len(changes), 4)

    def test_rounds_down_and_other_speed(self):
        self.assertEqual(speed.scale_chapters("T\n\n0:00 a\n0:20 b\n", 1.5)[1][1], ("0:20", "0:13"))
        self.assertEqual(speed.scale_chapters("T\n\n0:00 a\n1:40 b\n", 1.25)[1][1], ("1:40", "1:20"))

    def test_never_scales_twice(self):
        once = speed.scale_chapters(DESCRIPTION, 1.5)[0]
        with self.assertRaises(PipelineError) as ctx:
            speed.scale_chapters(once, 1.5)
        self.assertEqual(ctx.exception.exit_code, 2)

    def test_marker_is_removed(self):
        once = speed.scale_chapters(DESCRIPTION, 1.5)[0]
        value, text = speed.split_chapter_marker(once)
        self.assertEqual((value, text.splitlines()[0]), (1.5, "10:30 News"))
        self.assertEqual(speed.split_chapter_marker(DESCRIPTION), (1.0, DESCRIPTION))

    def test_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "DESCRIPTION.md"
            source.write_text(DESCRIPTION)
            self.assertEqual(quiet(speed.scale_chapters_main, source)[0], 0)
            scaled = Path(tmp) / "DESCRIPTION_1.5.md"
            self.assertIn("- 1:00 Who pays?", scaled.read_text())
            self.assertEqual(quiet(speed.scale_chapters_main, scaled)[0], 2)
            self.assertEqual(quiet(speed.scale_chapters_main, source, "-o", source)[0], 1)
            self.assertEqual(source.read_text(), DESCRIPTION)
            source.write_text("T\n\nNo chapters.\n")
            self.assertEqual(quiet(speed.scale_chapters_main, source)[0], 2)
            source.write_text("T\n\n0:00 a\n0:12 b\n")
            self.assertIn("under 10 s", quiet(speed.scale_chapters_main, source)[2])


class NameTests(unittest.TestCase):
    def test_at_speed(self):
        self.assertEqual(at_speed(Path("a/final.mp4"), 1.5), Path("a/final_1.5.mp4"))
        self.assertEqual(at_speed(Path("final.mp4"), 1.25).name, "final_1.25.mp4")
        self.assertEqual(at_speed(Path("final.mp4"), 1.0).name, "final.mp4")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class SpeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.source = self.dir / "final.mp4"

    def make(self, audio, seconds=6):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc=s=1280x720:r=30:d={seconds}", "-f", "lavfi", "-i", audio,
                        "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(self.source)],
                       check=True, stdin=subprocess.DEVNULL, timeout=120)

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def test_speeds_up_masters_and_marks(self):
        # Quiet peaky noise: needs gain and limiting.
        self.make("anoisesrc=d=6:c=brown:a=0.1:seed=2:r=48000,tremolo=f=3:d=0.9")
        before = self.source.read_bytes()
        code, out, err = quiet(speed.speed_main, self.source, "--json")
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        output = self.dir / "final_1.5.mp4"
        self.assertEqual(result["output"], str(output))
        self.assertAlmostEqual(result["specs"]["duration_seconds"], 4.0, delta=0.07)
        self.assertEqual(media.marked_speed(media.probe(output)), 1.5)
        self.assertTrue(media.check_specs(output, speed=1.5)["ok"])
        # Checked as if it were a 1x cut, the mark gives it away.
        failed = [c["name"] for c in media.check_specs(output)["checks"] if not c["ok"]]
        self.assertEqual(failed, ["speed"])
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(self.files(), ["final.mp4", "final_1.5.mp4"])
        self.assertEqual(quiet(speed.speed_main, output)[0], 2)  # already sped up

    def test_other_speed_and_output_path(self):
        self.make("sine=f=300:r=48000:d=6")
        output = self.dir / "out" / "fast.mp4"
        code, _, err = quiet(speed.speed_main, self.source, "--speed", "1.25", "-o", output)
        self.assertEqual(code, 0, err)
        self.assertAlmostEqual(media.check_specs(output, speed=1.25)["duration_seconds"], 4.8, delta=0.07)

    def test_bad_requests_write_nothing(self):
        self.make("sine=f=300:r=48000:d=6", seconds=1)
        before = self.source.read_bytes()
        for args, code in ((["-o", self.source], 1), (["--speed", "1"], 1), (["--speed", "3"], None),
                           (["--long"], 2)):
            with self.subTest(args=args):
                if code is None:
                    with self.assertRaises(SystemExit):
                        quiet(speed.speed_main, self.source, *args)
                else:
                    self.assertEqual(quiet(speed.speed_main, self.source, *args)[0], code)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(self.files(), ["final.mp4"])


class MasterLoopTests(unittest.TestCase):
    """The gain loop, with ffmpeg replaced by canned measurements."""

    def run_loop(self, measurements):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source, self.output = Path(tmp.name) / "final.mp4", Path(tmp.name) / "final_1.5.mp4"
        source.write_bytes(b"x")
        self.masters = []
        readings = iter(measurements)

        def master(premaster, output, rate, gain, ceiling):
            self.masters.append((round(gain, 2), round(ceiling, 2)))
            output.write_bytes(b"y")

        def check(path, *args, **kwargs):
            lufs, peak = next(readings)
            checks = [{"name": "integrated loudness", "ok": abs(lufs + 14) <= 0.5, "actual": lufs, "expected": ""},
                      {"name": "true peak", "ok": peak <= -1, "actual": peak, "expected": ""}]
            return {"ok": all(c["ok"] for c in checks), "file": str(path), "duration_seconds": 100.0,
                    "integrated_lufs": lufs, "true_peak_dbfs": peak, "checks": checks}

        info = {"streams": [{"codec_type": "video"}, {"codec_type": "audio"}], "format": {"duration": "150"}}
        with mock.patch.multiple(speed, probe=lambda p: info, _encode_premaster=lambda *a: None,
                                 measure_loudness=lambda p: {"input_i": "-15"}, _master=master,
                                 check_specs=check), contextlib.redirect_stderr(io.StringIO()):
            return speed.speed_up(source, self.output)

    def test_adjusts_gain_and_limiter_until_it_passes(self):
        result = self.run_loop([(-14.8, -1.5), (-14.1, -0.7), (-14.2, -1.1)])
        self.assertEqual(self.masters, [(1.0, -2.0), (1.8, -2.0), (1.9, -2.5)])
        self.assertEqual(result["attempts"], 3)
        self.assertTrue(self.output.exists())

    def test_gives_up_without_writing(self):
        with self.assertRaises(PipelineError) as ctx:
            self.run_loop([(-20, -1.5)] * 20)
        self.assertEqual(ctx.exception.exit_code, 2)
        self.assertEqual(len(self.masters), speed.MAX_MASTER_ATTEMPTS)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
