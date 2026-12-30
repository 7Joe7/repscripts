import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so tests run from any folder

from pipeline import publish
from pipeline.common import SUBJECTS, PipelineError, subject_key

SPECS = {"ok": True, "file": "final.mp4", "duration_seconds": 167.4, "integrated_lufs": -14.0,
         "true_peak_dbfs": -1.1, "checks": []}


def playlists():
    data = {}
    for lang, channel in publish.CHANNELS.items():
        keys = SUBJECTS if lang == "en" else [es for es, _ in SUBJECTS.values()]
        data[channel["playlists_key"]] = {
            k: {"id": f"PL_{k}", "title": k.title(), "url": "u", "videos": ["A", "B"]} for k in keys}
    return data


class HttpError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode()


class DescriptionTests(unittest.TestCase):
    def test_title_and_body(self):
        text = "\n\nWhy Robots Fold\n\nLine one.\n\nLine two.\n"
        self.assertEqual(publish.parse_description(text), ("Why Robots Fold", "Line one.\n\nLine two."))

    def test_heading_marker_is_dropped_but_number_sign_kept(self):
        self.assertEqual(publish.parse_description("# Title\n\nx")[0], "Title")
        self.assertEqual(publish.parse_description("#1 Mistake\n\nx")[0], "#1 Mistake")

    def test_invalid_files(self):
        for text in ("", "  \n\n", "Title\nno blank line"):
            with self.subTest(text=text), self.assertRaises(PipelineError) as ctx:
                publish.parse_description(text)
            self.assertEqual(ctx.exception.exit_code, 2)

    def test_youtube_limits(self):
        publish.validate_metadata("t" * 100, "d")
        for title, body in (("t" * 101, "d"), ("t", "é" * 2501), ("a < b", "d"), ("", "d")):
            with self.assertRaises(PipelineError):
                publish.validate_metadata(title, body)


class PlaylistTests(unittest.TestCase):
    def test_keys_map_both_ways(self):
        for english, (spanish, _) in SUBJECTS.items():
            self.assertEqual(subject_key(spanish), english)
            for given in (english, spanish):
                self.assertEqual(publish.resolve_playlist(playlists(), "en", given)["key"], english)
                self.assertEqual(publish.resolve_playlist(playlists(), "es", given)["key"], spanish)

    def test_position(self):
        self.assertEqual(publish.resolve_playlist(playlists(), "en", "biology")["position"], 2)
        self.assertFalse(publish.resolve_playlist(playlists(), "en", "biology", 0)["at_end"])
        for bad in (-1, 3):
            with self.assertRaises(PipelineError):
                publish.resolve_playlist(playlists(), "en", "biology", bad)

    def test_unknown_subject(self):
        with self.assertRaises(PipelineError):
            subject_key("astrology")


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.playlists, self.log = self.dir / "playlists.json", self.dir / "log.md"
        self.playlists.write_text(json.dumps(playlists()))
        self.log.write_text("- Update earlier")  # no trailing newline
        for name in ("final.mp4", "thumbnail.png"):
            (self.dir / name).write_bytes(b"x")
        (self.dir / "DESCRIPTION.md").write_text("My Title\n\nMy body")
        self.yt = mock.MagicMock()
        self.yt.channels().list().execute.return_value = {"items": [
            {"id": publish.CHANNELS["en"]["id"], "snippet": {"title": "Built From Zero Labs"}}]}
        self.yt.videos().insert().execute.return_value = {"id": "VID"}
        for patch in (mock.patch.object(publish, "PLAYLISTS_PATH", self.playlists),
                      mock.patch.object(publish, "LOG_PATH", self.log),
                      mock.patch.object(publish, "check_specs", lambda *a, **k: SPECS),
                      mock.patch.object(publish, "_media_upload", lambda p: p),
                      mock.patch.object(publish, "youtube_client", lambda lang: self.yt)):
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = publish.main(["--project-dir", str(self.dir), "--lang", "en",
                                 "--subject", "matematicas_de_la_ia", "--json", *extra])
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def assert_untouched(self):
        self.assertEqual(json.loads(self.playlists.read_text()), playlists())
        self.assertEqual(self.log.read_text(), "- Update earlier")

    def test_live_success(self):
        code, result = self.main("--position", "1", "--log-note", "Two\nlines")
        self.assertEqual((code, result["url"]), (0, "https://www.youtube.com/watch?v=VID"))
        videos = json.loads(self.playlists.read_text())["built_from_zero_labs"]["ai_maths"]["videos"]
        self.assertEqual(videos, ["A", "My Title", "B"])
        body = self.yt.videos().insert.call_args.kwargs["body"]
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertEqual(body["snippet"]["defaultAudioLanguage"], "en-GB")
        lines = self.log.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[1], r"^- Update \d\d [A-Z][a-z]{2} \d{4} \d\d:\d\d CES?T: \*\*My Title\*\*")
        self.assertTrue(lines[1].endswith("Two lines."))

    def test_upload_limit_exits_42_and_changes_nothing(self):
        self.yt.videos().insert().execute.side_effect = HttpError("uploadLimitExceeded")
        code, result = self.main()
        self.assertEqual((code, result["error"]), (42, "uploadLimitExceeded"))
        self.assert_untouched()

    def test_other_upload_error(self):
        self.yt.videos().insert().execute.side_effect = HttpError("quotaExceeded")
        code, result = self.main()
        self.assertEqual((code, result["reasons"]), (1, ["quotaExceeded"]))
        self.assert_untouched()

    def test_playlist_failure_still_reports_the_uploaded_video(self):
        self.yt.playlistItems().insert().execute.side_effect = HttpError("playlistNotFound")
        code, result = self.main()
        self.assertEqual((code, result["video_id"]), (1, "VID"))
        self.assertEqual(json.loads(self.playlists.read_text()), playlists())
        self.assertIn("FAILED after upload: playlist", self.log.read_text())

    def test_dry_runs_never_upload_or_write(self):
        for flag, verified in (("--dry-run", True), ("--offline-dry-run", False)):
            with self.subTest(flag=flag):
                self.yt.videos().insert.reset_mock()
                code, result = self.main(flag)
                self.assertEqual((code, result["channel_verified"]), (0, verified))
                self.yt.videos().insert.assert_not_called()
                self.assert_untouched()

    def test_wrong_channel_stops_before_upload(self):
        self.yt.channels().list().execute.return_value = {"items": [{"id": "X", "snippet": {"title": "Y"}}]}
        self.yt.videos().insert.reset_mock()
        self.assertEqual(self.main()[0], 2)
        self.yt.videos().insert.assert_not_called()

    def test_failed_specs_stop_the_upload(self):
        self.yt.videos().insert.reset_mock()
        with mock.patch.object(publish, "check_specs", lambda *a, **k: dict(SPECS, ok=False)):
            self.assertEqual(self.main()[0], 2)
        self.yt.videos().insert.assert_not_called()

    def test_live_output_ends_with_the_url(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            publish.main(["--project-dir", str(self.dir), "--lang", "en", "--subject", "biology"])
        self.assertTrue(re.search(r"\nhttps://\S+VID\n$", out.getvalue()))


if __name__ == "__main__":
    unittest.main()
