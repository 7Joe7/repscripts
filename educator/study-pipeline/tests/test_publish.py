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
REAL_MEDIA_UPLOAD = publish._media_upload  # PublishTests replaces it


def playlists():
    data = {}
    for lang, channel in publish.CHANNELS.items():
        keys = SUBJECTS if lang == "en" else [es for es, _ in SUBJECTS.values() if es]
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
            if spanish is None:
                self.assertEqual(publish.resolve_playlist(playlists(), "en", english)["key"], english)
                with self.assertRaises(PipelineError) as ctx:
                    publish.resolve_playlist(playlists(), "es", english)
                self.assertEqual(ctx.exception.exit_code, 2)
                continue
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

    def place(self, kind, position=None, subject="electronics", lang="en", **entry):
        data = playlists()
        channel = data[publish.CHANNELS[lang]["playlists_key"]]
        key = subject if lang == "en" else SUBJECTS[subject][0]
        channel[key].update(entry)
        result = publish.resolve_playlist(data, lang, subject, position, kind)
        return result["position"], result["starts_trending"]

    def test_kind_sets_the_place(self):
        block = {"videos": ["A", "B", "T1", "T2"], "trending_from": "T1"}
        self.assertEqual(self.place("fundamental", **block), (2, False))
        self.assertEqual(self.place("trending", **block), (4, False))
        self.assertEqual(self.place(None, **block), (4, False))
        self.assertEqual(self.place("fundamental", 1, **block), (1, False))  # explicit wins
        self.assertEqual(self.place("trending", 2, **block), (2, True))  # new head of the block
        # Without a block, a trending video appended at the end starts one.
        self.assertEqual(self.place("fundamental"), (2, False))
        self.assertEqual(self.place("trending"), (2, True))
        self.assertEqual(self.place("trending", 0), (0, False))
        # The storytelling series has no block.
        for kind in ("fundamental", "trending"):
            self.assertEqual(self.place(kind, subject="future_history"), (2, False))

    def test_known_blocks_work_without_a_marker_in_the_file(self):
        for (channel_key, key), title in publish.TRENDING_FROM.items():
            lang = next(k for k, c in publish.CHANNELS.items() if c["playlists_key"] == channel_key)
            with self.subTest(key=key):
                self.assertEqual(self.place("fundamental", subject=subject_key(key), lang=lang,
                                            videos=["A", title, "T2"]), (1, False))

    def test_lost_block_start_needs_a_position(self):
        with self.assertRaises(PipelineError) as ctx:
            self.place("fundamental", trending_from="Renamed")
        self.assertEqual(ctx.exception.exit_code, 2)
        self.assertEqual(self.place("fundamental", 1, trending_from="Renamed"), (1, False))
        self.assertEqual(self.place("trending", trending_from="Renamed"), (2, False))

    def test_parse_positions(self):
        self.assertEqual(publish.parse_positions("3", ["physics"]), {"physics": 3})
        self.assertEqual(publish.parse_positions("estadistica=3", ["physics", "statistics"]), {"statistics": 3})
        for text in ("3", "x", "physics=x", "biology=1", "physics=1=2"):
            with self.subTest(text=text), self.assertRaises(PipelineError):
                publish.parse_positions(text, ["physics", "statistics"])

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
        for name in ("final.mp4", "final_1.5.mp4"):
            (self.dir / name).write_bytes(b"x")
        (self.dir / "thumbnail.png").write_bytes(b"\x89PNG\r\n\x1a\n...")
        (self.dir / "DESCRIPTION.md").write_text("My Title\n\nMy body")
        self.yt = mock.MagicMock()
        self.yt.channels().list().execute.return_value = {"items": [
            {"id": publish.CHANNELS["en"]["id"], "snippet": {"title": "Built From Zero Labs"}}]}
        self.yt.videos().insert().execute.return_value = {"id": "VID"}
        for patch in (mock.patch.object(publish, "PLAYLISTS_PATH", self.playlists),
                      mock.patch.object(publish, "LOG_PATH", self.log),
                      mock.patch.object(publish, "check_specs", lambda *a, **k: SPECS),
                      mock.patch.object(publish, "file_speed", lambda p: 1.5 if "1.5" in p.name else 1.0),
                      mock.patch.object(publish, "_media_upload", lambda p, mimetype=None: (p, mimetype)),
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

    def saved(self, key):
        return json.loads(self.playlists.read_text())["built_from_zero_labs"][key]

    def test_several_playlists_share_one_upload(self):
        self.yt.videos().insert.reset_mock()
        self.yt.playlistItems().insert.reset_mock()
        code, result = self.main("--subject", "physics,estadistica,physics", "--position", "statistics=1")
        self.assertEqual((code, [p["key"] for p in result["playlists"]]), (0, ["physics", "statistics"]))
        self.yt.videos().insert.assert_called_once()
        snippets = [c.kwargs["body"]["snippet"] for c in self.yt.playlistItems().insert.call_args_list]
        self.assertEqual([(s["playlistId"], s.get("position")) for s in snippets],
                         [("PL_physics", None), ("PL_statistics", 1)])
        self.assertEqual(self.saved("physics")["videos"], ["A", "B", "My Title"])
        self.assertEqual(self.saved("statistics")["videos"], ["A", "My Title", "B"])

    def test_one_failed_playlist_does_not_stop_the_next(self):
        self.yt.playlistItems().insert().execute.side_effect = [HttpError("playlistNotFound"), {}]
        code, result = self.main("--subject", "physics,statistics")
        self.assertEqual((code, result["video_id"]), (1, "VID"))
        self.assertEqual(result["failed_steps"], ["playlist physics (playlistNotFound)"])
        self.assertEqual(self.saved("physics")["videos"], ["A", "B"])
        self.assertEqual(self.saved("statistics")["videos"], ["A", "B", "My Title"])
        log = self.log.read_text()
        self.assertIn("PL_statistics", log)
        self.assertNotIn("PL_physics", log)

    def test_bad_playlist_stops_before_upload(self):
        self.yt.videos().insert.reset_mock()
        for args, code in ((["--subject", "physics,astrology"], 2), (["--lang", "es", "--subject", "biology,physics"], 2),
                           (["--subject", "physics,biology", "--position", "biology=9"], 2),
                           (["--subject", "physics,biology", "--position", "1"], 1)):
            with self.subTest(args=args):
                self.assertEqual(self.main(*args)[0], code)
        self.yt.videos().insert.assert_not_called()
        self.assert_untouched()

    def test_trending_then_fundamental(self):
        self.main("--subject", "electronics", "--kind", "trending", "--title", "Hot")
        self.assertEqual(self.saved("electronics")["trending_from"], "Hot")
        self.main("--subject", "electronics", "--kind", "fundamental", "--title", "Basics")
        self.assertEqual(self.saved("electronics")["videos"], ["A", "B", "Basics", "Hot"])

    def test_thumbnail_is_a_media_upload(self):
        (self.dir / "thumbnail.png").write_bytes(b"\xff\xd8\xff\xe0 a JPEG with the wrong name")
        self.main()
        self.assertEqual(self.yt.thumbnails().set.call_args.kwargs["media_body"],
                         (str(self.dir / "thumbnail.png"), "image/jpeg"))
        (self.dir / "thumbnail.png").write_bytes(b"GIF89a")
        self.assertEqual(self.main()[0], 2)

    def test_media_upload_object(self):
        http = mock.MagicMock()
        modules = {"googleapiclient": mock.MagicMock(http=http), "googleapiclient.http": http}
        with mock.patch.dict(sys.modules, modules):
            self.assertIs(REAL_MEDIA_UPLOAD("t.png", "image/png"), http.MediaFileUpload.return_value)
        http.MediaFileUpload.assert_called_once_with("t.png", mimetype="image/png", chunksize=-1, resumable=True)

    def test_speed_selects_the_cut_and_refuses_the_wrong_one(self):
        self.assertTrue(self.main("--dry-run")[1]["plan"]["video"].endswith("final_1.5.mp4"))
        self.assertTrue(self.main("--dry-run", "--speed", "1")[1]["plan"]["video"].endswith("final.mp4"))
        self.yt.videos().insert.reset_mock()
        for args in (["--file", str(self.dir / "final.mp4")],
                     ["--file", str(self.dir / "final.mp4"), "--skip-spec-check"],
                     ["--speed", "1", "--file", str(self.dir / "final_1.5.mp4")]):
            with self.subTest(args=args):
                self.assertEqual(self.main(*args)[0], 2)
        (self.dir / "final_1.5.mp4").unlink()
        self.assertEqual(self.main()[0], 2)  # never falls back to the 1x cut
        self.yt.videos().insert.assert_not_called()

    def test_chapter_times_must_match_the_speed(self):
        plain, scaled = self.dir / "DESCRIPTION.md", self.dir / "DESCRIPTION_1.5.md"
        plain.write_text("My Title\n\n0:00 Start\n3:00 End")
        self.assertEqual(self.main("--dry-run")[0], 2)
        self.assertEqual(self.main("--dry-run", "--speed", "1")[0], 0)
        scaled.write_text("<!-- chapters: 1.5x -->\nMy Title\n\n0:00 Start\n2:00 End")
        code, result = self.main("--dry-run")
        self.assertEqual((code, result["plan"]["description"]), (0, "0:00 Start\n2:00 End"))
        self.assertEqual(self.main("--dry-run", "--speed", "1", "--description-file", str(scaled))[0], 2)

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
