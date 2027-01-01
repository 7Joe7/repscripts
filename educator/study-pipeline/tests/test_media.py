import contextlib
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

from pipeline import media


def box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


class FaststartTests(unittest.TestCase):
    def check(self, data: bytes) -> bool:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.mp4"
            path.write_bytes(data)
            return media.is_faststart(path)

    def test_moov_first(self):
        self.assertTrue(self.check(box(b"ftyp", b"isom") + box(b"moov", b"x" * 20) + box(b"mdat", b"y")))

    def test_mdat_first(self):
        self.assertFalse(self.check(box(b"ftyp", b"isom") + box(b"mdat", b"y") + box(b"moov")))

    def test_64_bit_and_to_end_of_file_sizes(self):
        big_moov = struct.pack(">I4sQ", 1, b"moov", 20) + b"abcd"
        open_mdat = struct.pack(">I4s", 0, b"mdat") + b"data"
        self.assertTrue(self.check(big_moov + open_mdat))
        big_mdat = struct.pack(">I4sQ", 1, b"mdat", 20) + b"abcd"
        self.assertFalse(self.check(big_mdat + box(b"moov")))

    def test_damaged_files(self):
        self.assertFalse(self.check(b""))
        self.assertFalse(self.check(struct.pack(">I4s", 4, b"free") + b"zzzz"))
        self.assertFalse(self.check(box(b"moov")))


class DurationTests(unittest.TestCase):
    def ok(self, *args):
        return media._duration_check(*args)[0]

    def test_limits(self):
        self.assertTrue(self.ok(179.99, False, None))
        self.assertFalse(self.ok(180.0, False, None))
        self.assertTrue(self.ok(500, True, None))
        self.assertFalse(self.ok(170, True, None))
        self.assertFalse(self.ok(721, True, None))
        self.assertTrue(self.ok(721, True, 800))

    def test_limits_apply_to_the_1x_cut(self):
        for seconds, long, ok in ((332, True, True), (240, True, True), (480, True, True),
                                  (239.95, True, True), (480.05, True, True),  # frame rounding
                                  (239.8, True, False), (480.2, True, False), (498, True, False),
                                  (119.9, False, True), (120.05, False, True), (120.2, False, False)):
            with self.subTest(seconds=seconds, long=long):
                self.assertEqual(self.ok(seconds, long, None, 1.5), ok)
        self.assertFalse(self.ok(332, True, None))
        self.assertFalse(self.ok(359.99, True, None))  # no tolerance at 1x
        self.assertTrue(self.ok(300, True, None, 1.25))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class FfmpegTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def make(self, name, *args):
        path = self.dir / name
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(path)], check=True,
                       stdin=subprocess.DEVNULL, timeout=120)
        return path

    def test_master_quiet_stereo_video_then_passes(self):
        raw = self.make("raw.mp4", "-f", "lavfi", "-i", "testsrc=s=1280x720:r=30:d=6", "-f", "lavfi",
                        "-i", "sine=f=300:r=44100:d=6,volume=0.2,aformat=channel_layouts=stereo",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac")
        before = media.check_specs(raw)
        failed = {c["name"] for c in before["checks"] if not c["ok"]}
        self.assertLessEqual({"faststart", "sample rate", "channels", "integrated loudness"}, failed)
        out = self.dir / "final.mp4"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(media.master_audio_main([str(raw), "-o", str(out), "--json"]), 0)
        self.assertTrue(media.check_specs(out)["ok"])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["final.mp4", "raw.mp4"])

    def test_audio_only_input(self):
        raw = self.make("raw.wav", "-f", "lavfi", "-i", "sine=f=300:d=6")
        result = media.master_audio(raw, self.dir / "out.m4a")
        self.assertTrue(result["specs"]["ok"], result["specs"])

    def test_true_peak_target_leaves_room_for_aac_overshoot(self):
        raw = self.make("raw.wav", "-f", "lavfi", "-i",
                        "anoisesrc=d=8:c=brown:a=0.3:seed=2:r=48000,tremolo=f=3:d=0.3")
        default = media.master_audio(raw, self.dir / "default.m4a")["specs"]
        self.assertTrue(default["ok"], default)
        # The old -1.0 target exceeds the limit once encoded; this also exercises the flag.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = media.master_audio_main([str(raw), "-o", str(self.dir / "hot.m4a"),
                                            "--true-peak-target", "-1.0", "--json"])
        self.assertEqual(code, 2)
        hot = json.loads(out.getvalue())["specs"]
        self.assertEqual([c["name"] for c in hot["checks"] if not c["ok"]], ["true peak"])

    def test_silence_and_same_file_are_errors(self):
        raw = self.make("raw.wav", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "4")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(media.master_audio_main([str(raw), "-o", str(self.dir / "o.m4a")]), 1)
            self.assertEqual(media.master_audio_main([str(raw), "-o", str(raw)]), 1)


class VideoFormatTests(unittest.TestCase):
    def failed(self, width, height, fps, high_quality=True):
        from unittest.mock import patch
        video = {"width": width, "height": height, "codec_name": "h264", "pix_fmt": "yuv420p"}
        with patch.object(media, "_fps", return_value=fps):
            return [c["name"] for c in media.video_checks(video, allow_high_quality=high_quality)
                    if not c["ok"]]

    def test_supported_formats(self):
        self.assertEqual(self.failed(1280, 720, 30), [])
        self.assertEqual(self.failed(2560, 1440, 60), [])
        self.assertEqual(self.failed(2560, 1440, 59.94), [])
        self.assertEqual(self.failed(640, 360, 24), ["resolution", "frame rate"])
        self.assertEqual(self.failed(2560, 1440, 60, high_quality=False), ["resolution", "frame rate"])


if __name__ == "__main__":
    unittest.main()
