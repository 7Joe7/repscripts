import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

from pipeline import media, mux
from pipeline.common import PipelineError

GOOD = {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720, "pix_fmt": "yuv420p",
        "avg_frame_rate": "30/1", "time_base": "1/15360", "extradata_hash": "MD5:a"}
TEMPLATE = Path(__file__).resolve().parents[1] / "templates/final.sh"


class CopyDecisionTests(unittest.TestCase):
    def problems(self, *changes):
        streams = [dict(GOOD, **change) for change in changes]
        return media.copy_problems([Path(f"c{i}.mp4") for i in range(len(streams))], streams)

    def test_each_property_is_checked(self):
        self.assertEqual(self.problems({}), [])
        self.assertEqual(self.problems({"avg_frame_rate": "30000/1001"}), [])
        for change, name in (({"codec_name": "hevc"}, "video codec"), ({"pix_fmt": "yuv444p"}, "pixel format"),
                             ({"width": 1920, "height": 1080}, "resolution"),
                             ({"avg_frame_rate": "60/1"}, "frame rate"), ({"avg_frame_rate": "0/0"}, "frame rate")):
            with self.subTest(change=change):
                found = self.problems(change)
                self.assertEqual(len(found), 1)
                self.assertIn(f"c0.mp4: {name} is", found[0])

    def test_every_clip_is_checked_and_clips_must_match(self):
        self.assertEqual(self.problems({}, {}), [])
        self.assertIn("c1.mp4: pixel format", self.problems({}, {"pix_fmt": "yuv444p"})[0])
        self.assertIn("H.264 parameters", self.problems({}, {"extradata_hash": "MD5:b"})[0])
        self.assertIn("time base", self.problems({}, {"time_base": "1/90000"})[0])

    def test_concat_list_escapes_quotes(self):
        text = mux._concat_list([Path("/tmp/it's.mp4")], [1.5])
        self.assertIn("it'\\''s.mp4'\nduration 1.500000\n", text)


class TemplateTests(unittest.TestCase):
    def test_template_uses_the_shared_mux(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("$PIPELINE mux ", text)
        self.assertNotIn("-c:v", text)
        self.assertNotIn("libx264", text)
        self.assertTrue(os.access(TEMPLATE, os.X_OK))

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_template_syntax(self):
        subprocess.run(["zsh", "-n", str(TEMPLATE)], check=True, timeout=30)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class MuxTests(unittest.TestCase):
    """Real ffmpeg runs on generated clips of at most one second, two encoder threads, niced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patches = [mock.patch.object(media, "REENCODE_SETTINGS", [*media.REENCODE_SETTINGS, "-threads", "2"])]
        real_run = subprocess.run
        patches.append(mock.patch.object(media.subprocess, "run",
                                         lambda cmd, **kw: real_run(["nice", "-n", "10", *cmd], **kw)))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.voice = self.make("voice.wav", "-f", "lavfi", "-i", "sine=f=300:r=44100:d=1")

    def ffmpeg(self, *args):
        return subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=120).stdout

    def make(self, name, *args):
        self.ffmpeg(*args, str(self.dir / name))
        return self.dir / name

    def clip(self, name, seconds=0.5, size="1280x720", rate=30, pix_fmt="yuv420p", codec="libx264", extra=()):
        return self.make(name, "-f", "lavfi", "-i", f"testsrc=s={size}:r={rate}:d={seconds}", *extra,
                         "-c:v", codec, "-threads", "2", "-pix_fmt", pix_fmt)

    def frames(self, *paths):
        """Decoded-frame hashes, without timestamps."""
        lines = []
        for path in paths:
            text = self.ffmpeg("-i", str(path), "-map", "0:v:0", "-f", "framemd5", "-")
            lines += [line.split(",")[-1].strip() for line in text.splitlines() if not line.startswith("#")]
        return lines

    def times(self, path):
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "packet=pts_time", "-of", "json", str(path)], check=True, capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=60).stdout
        return sorted(float(p["pts_time"]) for p in json.loads(out)["packets"])

    def mux(self, clips, output="render.mp4"):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = mux.mux(clips, self.voice, self.dir / output)
        return result, err.getvalue()

    def assert_in_spec(self, path):
        info = media.probe(path)
        self.assertEqual([c for c in media.video_checks(media._stream(info, "video")) if not c["ok"]], [])
        audio = media._stream(info, "audio")
        self.assertEqual((audio["codec_name"], audio["profile"], audio["sample_rate"], audio["channels"]),
                         ("aac", "LC", "48000", 1))
        self.assertTrue(media.is_faststart(path))
        self.assertAlmostEqual(float(audio["duration"]), 1.0, delta=0.03)

    def test_single_clip_is_copied_with_the_same_timing(self):
        clip = self.clip("a.mp4", 1)
        result, warnings = self.mux([clip])
        out = self.dir / "render.mp4"
        self.assertEqual((result["video"], result["failed_checks"], warnings), ("copy", [], ""))
        self.assert_in_spec(out)
        self.assertEqual(self.times(out), self.times(clip))
        packets = [self.ffmpeg("-i", str(p), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-") for p in (clip, out)]
        self.assertEqual(*packets)  # the H.264 stream itself is unchanged
        self.assertEqual(list(self.dir.glob(".*")), [])

    def test_several_clips_are_joined_by_copy(self):
        # The second clip has longer audio, which must not open a gap in the video.
        clips = [self.clip("it's one.mp4"),
                 self.clip("b.mp4", 0.3, extra=("-f", "lavfi", "-i", "sine=d=0.8", "-c:a", "aac")),
                 self.clip("c.mp4", 0.2)]
        result, warnings = self.mux(clips)
        out = self.dir / "render.mp4"
        self.assertEqual((result["video"], warnings), ("copy", ""))
        self.assert_in_spec(out)
        self.assertEqual(self.frames(out), self.frames(*clips))
        for n, seconds in enumerate(self.times(out)):
            self.assertAlmostEqual(seconds, n / 30, delta=0.001)

    def test_fallback_fixes_every_property_and_warns(self):
        clip = self.clip("bad.mkv", 1, size="640x480", rate=15, pix_fmt="yuv444p", codec="ffv1")
        result, warnings = self.mux([clip])
        self.assertEqual(result["video"], "re-encode")
        for text in ("resolution is 640x480", "frame rate is 15", "video codec is ffv1",
                     "pixel format is yuv444p", "falling back to re-encoding", "-crf 16"):
            self.assertIn(text, warnings)
        self.assert_in_spec(self.dir / "render.mp4")
        self.assertEqual(len(self.times(self.dir / "render.mp4")), 30)

    def test_fallback_for_full_range_video(self):
        result, _ = self.mux([self.clip("full.mp4", pix_fmt="yuvj420p")])
        self.assertEqual(result["video"], "re-encode")
        self.assert_in_spec(self.dir / "render.mp4")

    def test_one_bad_clip_re_encodes_the_join(self):
        result, warnings = self.mux([self.clip("a.mp4"), self.clip("b.mp4", size="854x480")])
        self.assertEqual(result["video"], "re-encode")
        self.assertIn("b.mp4: resolution", warnings)
        self.assertNotIn("a.mp4: resolution", warnings)
        self.assert_in_spec(self.dir / "render.mp4")
        self.assertEqual(len(self.times(self.dir / "render.mp4")), 30)

    def test_inputs_are_never_overwritten(self):
        clip = self.clip("a.mp4", 0.2)
        os.link(clip, self.dir / "hardlink.mp4")
        before = clip.read_bytes()
        for output in ("a.mp4", "hardlink.mp4", "voice.wav"):
            with self.subTest(output=output), self.assertRaisesRegex(PipelineError, "different file"):
                self.mux([clip], output)
        self.assertEqual(clip.read_bytes(), before)

    def test_failure_keeps_the_previous_output(self):
        clip = self.clip("a.mp4", 0.2)
        out = self.dir / "render.mp4"
        out.write_text("previous good output")
        failures = (mock.patch.object(mux, "AUDIO_ARGS", ["-c:a", "no_such_encoder"]),
                    mock.patch.object(mux, "_verify", side_effect=PipelineError("bad output")))
        for failure in failures:
            with failure, self.assertRaises(PipelineError):
                self.mux([clip])
            self.assertEqual(out.read_text(), "previous good output")
            self.assertEqual(list(self.dir.glob(".*")), [])

    def test_verification_catches_lost_frames(self):
        clip = self.clip("a.mp4", extra=("-movflags", "+faststart"))
        self.assertAlmostEqual(mux._verify(clip, 0.5, 1, 15), 0.5, places=2)
        with self.assertRaisesRegex(PipelineError, "frame count"):
            mux._verify(clip, 0.5, 1, 16)
        with self.assertRaisesRegex(PipelineError, "duration"):
            mux._verify(clip, 1.0, 1, None)

    def test_command_line(self):
        clip = self.clip("a.mp4", 0.2)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(mux.main([str(clip), "--audio", str(self.voice), "-o",
                                       str(self.dir / "r.mp4"), "--json"]), 0)
            self.assertEqual(mux.main([str(self.voice), "--audio", str(self.voice), "-o",
                                       str(self.dir / "x.mp4")]), 1)
            self.assertEqual(mux.main([str(clip), "--audio", str(clip), "-o", str(self.dir / "x.mp4")]), 1)
        self.assertEqual(json.loads(out.getvalue())["video"], "copy")
        self.assertIn("no video stream", err.getvalue())
        self.assertIn("no audio stream", err.getvalue())

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_template_muxes_scenes_in_order(self):
        media_dir = self.dir / "media/videos/scene/720p30"
        media_dir.mkdir(parents=True)
        clips = [self.clip(f"media/videos/scene/720p30/{name}.mp4", seconds)
                 for name, seconds in (("Beat2", 0.3), ("Beat1", 0.2))]
        text = TEMPLATE.read_text(encoding="utf-8")
        for old, new in (("SCENES=(MyScene)", "SCENES=(Beat2 Beat1)"),
                         ("NARRATION=../p1c1/narration_p1c1.wav", "NARRATION=voice.wav"),
                         ("PIPELINE=/Users/jerneker/repscripts/educator/study-pipeline/study-pipeline",
                          f"PIPELINE={TEMPLATE.parents[1] / 'study-pipeline'}")):
            self.assertIn(old, text)
            text = text.replace(old, new)
        script = self.dir / "final.sh"
        script.write_text(text, encoding="utf-8")
        done = subprocess.run(["zsh", str(script), "mux"], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("video: copy", done.stdout)
        self.assertEqual(self.frames(self.dir / "render.mp4"), self.frames(*clips))

    def test_master_audio_copies_good_video_and_fixes_bad_video(self):
        for name, size, copied in (("good.mp4", "1280x720", True), ("bad.mp4", "640x360", False)):
            with self.subTest(name=name):
                clip = self.clip(name, 1, size=size, extra=("-f", "lavfi", "-i", "sine=f=300:d=1", "-c:a", "aac"))
                out, err = self.dir / f"final_{name}", io.StringIO()
                with contextlib.redirect_stderr(err):
                    media.master_audio(clip, out)
                self.assert_in_spec(out)
                self.assertEqual(self.frames(out) == self.frames(clip), copied)
                self.assertEqual("re-encoding" in err.getvalue(), not copied)


if __name__ == "__main__":
    unittest.main()
