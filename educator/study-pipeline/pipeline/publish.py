"""publish: upload one finished video to the right YouTube channel and playlists (runs on the box)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .common import (DEFAULT_SPEED, EXIT_ERROR, EXIT_FAILED_CHECK, EXIT_OK, SUBJECTS, ArgParser,
                     PipelineError, at_speed, md5_file, now_prague, read_json, run_main, speed_value,
                     subject_key, to_json, write_json)
from .media import check_specs, marked_speed, probe, specs_markdown
from .speed import chapter_marker, has_chapters, split_chapter_marker

AUTH_DIR = Path("/workspace/youtube_auth")
PLAYLISTS_PATH = AUTH_DIR / "playlists.json"
LOG_PATH = Path("/home/box/agent-data/study-videos-log.md")
EXIT_UPLOAD_LIMIT = 42
CATEGORY_EDUCATION = "27"
MAX_TITLE_CHARS, MAX_DESCRIPTION_BYTES = 100, 5000

CHANNELS = {
    "en": {"id": "UCUXWgseUFjJD3auuf9TGrIw", "title": "Built From Zero Labs", "token": "token.json",
           "playlists_key": "built_from_zero_labs", "language": "en-GB"},
    "es": {"id": "UCG5WkoLUH0ev1TVOPsoJJaQ", "title": "Hecho Desde Cero Labs", "token": "token_es.json",
           "playlists_key": "hecho_desde_cero_labs", "language": "es-ES"},
}

# Storytelling series: always appended, whatever the --kind.
SERIES = {"future_history"}
# First video of the trailing trending/applied block, for playlists whose playlists.json entry has
# no "trending_from" title yet. An entry's own "trending_from" wins.
TRENDING_FROM = {
    ("built_from_zero_labs", "biology"): "Why Does Coffee Hit Your Friend Harder Than You?",
    ("built_from_zero_labs", "statistics"):
        "Why \"Never Miss Twice\" Beats a Perfect New Year's Resolution",
    ("built_from_zero_labs", "ai_maths"):
        "The First Home Robots Are Here. How Does 1X NEO Imagine a Move?",
    ("built_from_zero_labs", "law_policy"): "Why Can't He Ever Buy Cigarettes, But His Friend Can?",
    ("built_from_zero_labs", "physics"): "How Do Fireworks Get Their Colours?",
    ("built_from_zero_labs", "computing"): "Why AI's Fastest Chip Can't Run Your Computer",
    ("hecho_desde_cero_labs", "biologia"):
        "Cómo una pastilla diminuta convence a tu cerebro de que ya has comido",
    ("hecho_desde_cero_labs", "estadistica"):
        "Por qué «nunca falles dos veces seguidas» es mejor que un propósito de Año Nuevo perfecto",
}


# --- local preparation -------------------------------------------------------

def parse_description(text: str) -> tuple:
    """First non-empty line is the title; everything after the next blank line is the body."""
    lines = text.lstrip("\ufeff").splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip()), None)
    if start is None:
        raise PipelineError("description file is empty", EXIT_FAILED_CHECK)
    title = re.sub(r"^#+\s+", "", lines[start].strip())  # tolerate a markdown heading
    rest = lines[start + 1:]
    if rest and rest[0].strip():
        raise PipelineError("description file needs a blank line after the title", EXIT_FAILED_CHECK)
    return title, "\n".join(rest).strip()


def validate_metadata(title: str, description: str) -> None:
    problems = []
    if not title:
        problems.append("title is empty")
    if len(title) > MAX_TITLE_CHARS:
        problems.append(f"title has {len(title)} characters (max {MAX_TITLE_CHARS})")
    if len(description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
        problems.append(f"description is over {MAX_DESCRIPTION_BYTES} bytes")
    if any(c in title + description for c in "<>"):
        problems.append("YouTube does not allow < or > in the title or description")
    if problems:
        raise PipelineError("; ".join(problems), EXIT_FAILED_CHECK)


def parse_positions(text, subjects: list) -> dict:
    """--position: "3" for a single playlist, or "physics=0,statistics=3". Returns {subject: int}."""
    if text is None:
        return {}
    try:
        if "=" not in text:
            if len(subjects) > 1:
                raise PipelineError("with several playlists use --position SUBJECT=N[,SUBJECT=N]")
            return {subjects[0]: int(text)}
        pairs = [item.split("=") for item in text.split(",")]
        positions = {subject_key(key): int(number) for key, number in pairs}
    except ValueError:
        raise PipelineError(f"bad --position {text!r}: use N or SUBJECT=N[,SUBJECT=N]")
    unused = set(positions) - set(subjects)
    if unused:
        raise PipelineError(f"--position names a playlist not in --subject: {', '.join(sorted(unused))}")
    return positions


def resolve_playlist(playlists: dict, lang: str, subject: str, position=None, kind=None) -> dict:
    """Find the channel's playlist for an English or Spanish subject key, and the place in it.

    Subject playlists hold fundamentals in learning order, then the trending block. An explicit
    position wins; without one, a fundamental goes just before the block and the rest at the end.
    """
    english = subject_key(subject)
    key = english if lang == "en" else SUBJECTS[english][0]
    if key is None:
        raise PipelineError(f"{english} has no Spanish playlist; nothing was uploaded", EXIT_FAILED_CHECK)
    channel_key = CHANNELS[lang]["playlists_key"]
    try:
        entry = playlists[channel_key][key]
    except KeyError:
        raise PipelineError(f"no playlist for {key!r} in playlists.json", EXIT_FAILED_CHECK)
    videos = entry["videos"]
    count = len(videos)
    first_trending = entry.get("trending_from", TRENDING_FROM.get((channel_key, key)))
    if english in SERIES:
        kind = None
    if position is not None and not 0 <= position <= count:
        raise PipelineError(f"--position must be 0-{count} for the {key} playlist", EXIT_FAILED_CHECK)
    if position is None and kind == "fundamental" and first_trending:
        if first_trending not in videos:
            raise PipelineError(f"cannot place a fundamental: the first trending video of {key}, "
                                f"{first_trending!r}, is not in playlists.json; give --position",
                                EXIT_FAILED_CHECK)
        position = videos.index(first_trending)
    elif position is None:
        position = count
    if first_trending is None:
        block_start = count  # a first trending video at the end opens the block
    else:
        block_start = videos.index(first_trending) if first_trending in videos else None
    return {"key": key, "id": entry["id"], "title": entry["title"],
            "position": position, "at_end": position == count,
            "starts_trending": kind == "trending" and position == block_start}


def image_mimetype(path: Path) -> str:
    """YouTube takes JPEG and PNG thumbnails. Judge by content, since file names can be wrong."""
    with open(path, "rb") as handle:
        head = handle.read(8)
    if head == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise PipelineError(f"thumbnail is not a PNG or JPEG image: {path}", EXIT_FAILED_CHECK)


def file_speed(path: Path) -> float:
    """Speed marked by the speed command; a file without a mark is a 1x cut."""
    return marked_speed(probe(path)) or 1.0


def check_speed(video: Path, description: str, chapters_speed: float, speed: float) -> None:
    """Refuse a video or chapter times made for another speed than the one being published."""
    actual = file_speed(video)
    if actual != speed:
        raise PipelineError(
            f"{video} is a {actual:g}x cut (by its speed mark), but --speed is {speed:g}. Make the "
            "sped-up cut with `study-pipeline speed`, or pass --speed 1 to publish a 1x cut on purpose",
            EXIT_FAILED_CHECK)
    if has_chapters(description) and chapters_speed != speed:
        raise PipelineError(
            f"the description has {chapters_speed:g}x chapter times, but --speed is {speed:g}. Use "
            "`study-pipeline scale-chapters` on the 1x description; if the times are already right, "
            f"make this its first line: {chapter_marker(speed)}", EXIT_FAILED_CHECK)


def _find_input(explicit, project_dir, default_name: str, required: bool):
    if explicit:
        path = explicit
        required = True
    elif project_dir:
        path = project_dir / default_name
    else:
        path = None
    if path is not None and path.is_file():
        return path
    if required:
        raise PipelineError(f"{default_name} not found" + (f": {path}" if path else
                            "; give --project-dir or an explicit path"), EXIT_FAILED_CHECK)
    return None


def build_plan(args) -> dict:
    """Validate everything local and return a full description of the upload."""
    subjects = list(dict.fromkeys(subject_key(s) for s in args.subject.split(",")))
    positions = parse_positions(args.position, subjects)
    data = read_json(PLAYLISTS_PATH)
    playlists = [resolve_playlist(data, args.lang, s, positions.get(s), args.kind) for s in subjects]
    video = _find_input(args.file, args.project_dir, at_speed(Path("final.mp4"), args.speed).name,
                        required=True)
    thumbnail = _find_input(args.thumbnail, args.project_dir, "thumbnail.png", required=False)
    mimetype = image_mimetype(thumbnail) if thumbnail else None
    description_name = at_speed(Path("DESCRIPTION.md"), args.speed).name
    if not (args.project_dir and (args.project_dir / description_name).is_file()):
        description_name = "DESCRIPTION.md"
    description_file = _find_input(args.description_file, args.project_dir, description_name, required=True)
    chapters_speed, text = split_chapter_marker(description_file.read_text(encoding="utf-8"))
    title, description = parse_description(text)
    title = args.title or title
    validate_metadata(title, description)
    check_speed(video, description, chapters_speed, args.speed)
    specs = None if args.skip_spec_check else check_specs(video, long=args.long, speed=args.speed)
    channel = CHANNELS[args.lang]
    return {
        "video": str(video), "md5": md5_file(video), "speed": args.speed,
        "description_file": str(description_file),
        "thumbnail": str(thumbnail) if thumbnail else None, "thumbnail_mimetype": mimetype,
        "title": title, "description": description, "tags": args.tags, "privacy": args.privacy,
        "language": channel["language"], "channel": {"id": channel["id"], "title": channel["title"]},
        "subject": " + ".join(SUBJECTS[s][1] for s in subjects), "kind": args.kind,
        "playlists": playlists, "specs": specs,
    }


# --- YouTube -----------------------------------------------------------------

def youtube_client(lang: str):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    credentials = Credentials.from_authorized_user_file(str(AUTH_DIR / CHANNELS[lang]["token"]))
    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def _media_upload(path: str, mimetype=None):
    from googleapiclient.http import MediaFileUpload
    return MediaFileUpload(path, mimetype=mimetype, chunksize=-1, resumable=True)


def error_reasons(exc: Exception) -> set:
    """Reasons from a googleapiclient HttpError body (empty for any other exception)."""
    try:
        errors = json.loads(exc.content)["error"]["errors"]
        return {e.get("reason") for e in errors}
    except (AttributeError, KeyError, TypeError, ValueError):
        return set()


def verify_channel(yt, lang: str) -> None:
    expected = CHANNELS[lang]
    items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    actual = [(i["id"], i["snippet"]["title"]) for i in items]
    if actual != [(expected["id"], expected["title"])]:
        raise PipelineError(f"wrong channel: expected {expected['id']} ({expected['title']}), "
                            f"token gives {actual}", EXIT_FAILED_CHECK)


def upload(yt, plan: dict) -> str:
    snippet = {"title": plan["title"], "description": plan["description"],
               "categoryId": CATEGORY_EDUCATION, "defaultLanguage": plan["language"],
               "defaultAudioLanguage": plan["language"]}
    if plan["tags"]:
        snippet["tags"] = plan["tags"]
    body = {"snippet": snippet,
            "status": {"privacyStatus": plan["privacy"], "selfDeclaredMadeForKids": False}}
    request = yt.videos().insert(part="snippet,status", body=body, media_body=_media_upload(plan["video"]))
    return request.execute(num_retries=3)["id"]


def add_to_playlist(yt, plan: dict, playlist: dict, video_id: str) -> None:
    """Insert on YouTube first, then mirror the change in playlists.json."""
    snippet = {"playlistId": playlist["id"],
               "resourceId": {"kind": "youtube#video", "videoId": video_id}}
    if not playlist["at_end"]:
        snippet["position"] = playlist["position"]
    yt.playlistItems().insert(part="snippet", body={"snippet": snippet}).execute()
    playlists = read_json(PLAYLISTS_PATH)
    lang = next(k for k, c in CHANNELS.items() if c["id"] == plan["channel"]["id"])
    entry = playlists[CHANNELS[lang]["playlists_key"]][playlist["key"]]
    entry["videos"].insert(playlist["position"], plan["title"])
    if playlist["starts_trending"]:
        entry["trending_from"] = plan["title"]
    write_json(PLAYLISTS_PATH, playlists)


def _playlist_text(playlist: dict) -> str:
    return (f"{playlist['title']} playlist {playlist['id']}, position {playlist['position']}"
            f"{' (end)' if playlist['at_end'] else ''}")


def log_entry(plan: dict, url: str, failures: list, note: str = "") -> str:
    final = [plan["video"], f"md5 {plan['md5']}", f"{plan['speed']:g}x speed"]
    s = plan["specs"]
    if s and s["ok"]:
        final += [f"{s['duration_seconds']:.3f} s",f"{s['integrated_lufs']:.1f} LUFS", f"true peak {s['true_peak_dbfs']:.1f} dBFS"]
    parts = [f"**{plan['title']}** ({plan['subject']}, {plan['language']}) uploaded {plan['privacy']} to "
             f"{plan['channel']['title']} (channel verified via API before upload): {url}"]
    added = [_playlist_text(p) for p in plan["playlists"]
             if not any(f.startswith(f"playlist {p['key']} ") for f in failures)]
    if added:
        parts[0] += f" — {'; '.join(added)}"
    parts.append(f"Final: {', '.join(final)}")
    if failures:
        parts.append(f"FAILED after upload: {'; '.join(failures)}")
    if note:
        parts.append(note)
    text = ". ".join(p.rstrip(".") for p in parts) + "."
    stamp = now_prague().strftime("%d %b %Y %H:%M %Z")
    return f"- Update {stamp}: {' '.join(text.split())}\n"


def append_log(entry: str) -> None:
    needs_newline = False
    if LOG_PATH.exists() and LOG_PATH.stat().st_size:
        with open(LOG_PATH, "rb") as handle:
            handle.seek(-1, os.SEEK_END)
            needs_newline = handle.read(1) != b"\n"
    with open(LOG_PATH, "a", encoding="utf-8") as handle:
        handle.write(("\n" if needs_newline else "") + entry)


def publish(yt, plan: dict, note: str = "") -> tuple:
    """Upload and do every follow-up step. Returns (result dict, exit code).

    Once the upload succeeds, later failures are collected and reported instead of raised: the
    video exists, so the caller must see its ID and must not run the command again.
    """
    try:
        video_id = upload(yt, plan)
    except Exception as exc:
        reasons = error_reasons(exc)
        if "uploadLimitExceeded" in reasons:
            return {"ok": False, "error": "uploadLimitExceeded",
                    "message": "YouTube's daily upload limit is reached; try again later."}, EXIT_UPLOAD_LIMIT
        return {"ok": False, "error": "upload failed", "reasons": sorted(filter(None, reasons)),
                "message": str(exc)}, EXIT_ERROR

    url = f"https://www.youtube.com/watch?v={video_id}"
    failures = []

    def step(name, func):
        try:
            func()
        except Exception as exc:
            failures.append(f"{name} ({exc})")

    if plan["thumbnail"]:
        step("thumbnail", lambda: yt.thumbnails().set(
            videoId=video_id,
            media_body=_media_upload(plan["thumbnail"], plan["thumbnail_mimetype"])).execute())
    for playlist in plan["playlists"]:
        step(f"playlist {playlist['key']}", lambda: add_to_playlist(yt, plan, playlist, video_id))
    step("log", lambda: append_log(log_entry(plan, url, failures, note)))
    result = {"ok": not failures, "video_id": video_id, "url": url, "title": plan["title"],
              "privacy": plan["privacy"], "channel": plan["channel"],
              "playlist": plan["playlists"][0], "playlists": plan["playlists"], "md5": plan["md5"]}
    if failures:
        result["failed_steps"] = failures
        result["message"] = "The video IS uploaded. Fix the failed steps by hand; do not run publish again."
    return result, EXIT_ERROR if failures else EXIT_OK


# --- CLI ---------------------------------------------------------------------

def plan_markdown(plan: dict, channel_verified: bool, note: str) -> str:
    lines = [
        "# Publish dry run: nothing was uploaded or changed", "",
        f"- Title: {plan['title']}",
        f"- Video: {plan['video']} ({plan['speed']:g}x, md5 {plan['md5']})",
        f"- Description file: {plan['description_file']}",
        f"- Thumbnail: {plan['thumbnail'] or 'NONE FOUND'}",
        f"- Channel: {plan['channel']['title']} ({plan['channel']['id']}), "
        f"{'verified via API' if channel_verified else 'NOT verified (offline)'}",
        f"- Privacy: {plan['privacy']}; language: {plan['language']}; tags: {', '.join(plan['tags']) or '-'}",
        f"- Kind: {plan['kind'] or 'not given, so appended unless --position says otherwise'}",
        *(f"- Playlist: {_playlist_text(p)}" for p in plan["playlists"]),
        f"- Log entry: {log_entry(plan, 'https://www.youtube.com/watch?v=<new-id>', [], note).strip()}",
        "", "Description:", "", plan["description"], "",
        specs_markdown(plan["specs"]) if plan["specs"] else "Specs: check skipped",
    ]
    return "\n".join(lines)


def _parse_args(argv):
    p = ArgParser(prog="publish", description="Publish one finished video to YouTube.")
    p.add_argument("--project-dir", type=Path, help="finds final_<speed>.mp4, thumbnail.png and the description")
    p.add_argument("--file", type=Path)
    p.add_argument("--thumbnail", type=Path)
    p.add_argument("--description-file", type=Path)
    p.add_argument("--title", help="overrides the title in the description file")
    p.add_argument("--lang", choices=sorted(CHANNELS), required=True)
    p.add_argument("--subject", required=True, help="English or Spanish subject key; give several, "
                   "comma-separated, to add the one upload to several playlists")
    p.add_argument("--kind", choices=("fundamental", "trending"),
                   help="fundamental: before the trending block; trending: at the end (default: at the end)")
    p.add_argument("--speed", type=speed_value, default=DEFAULT_SPEED,
                   help="speed of the cut to publish; 1 publishes final.mp4 (default: %(default)s)")
    p.add_argument("--privacy", choices=("public", "private", "unlisted"), default="private")
    p.add_argument("--position", metavar="N|SUBJECT=N,...",
                   help="0-based playlist position; overrides the placement by --kind")
    p.add_argument("--tags", default="", help="comma-separated")
    p.add_argument("--log-note", default="")
    p.add_argument("--long", action="store_true", help="long video: spec check accepts 360-720 s at 1x")
    p.add_argument("--skip-spec-check", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="check everything, change nothing")
    p.add_argument("--offline-dry-run", action="store_true", help="dry run without the YouTube API")
    p.add_argument("--json", action="store_true", help="print JSON only")
    args = p.parse_args(argv)
    args.tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    return args


def _main(argv) -> int:
    args = _parse_args(argv)
    plan = build_plan(args)
    specs_ok = plan["specs"] is None or plan["specs"]["ok"]
    dry_run = args.dry_run or args.offline_dry_run
    if not specs_ok and not dry_run:
        print(to_json({"ok": False, "error": "spec check failed", "specs": plan["specs"]}))
        return EXIT_FAILED_CHECK

    yt = None
    if not args.offline_dry_run:
        try:
            yt = youtube_client(args.lang)
            verify_channel(yt, args.lang)
        except PipelineError:
            raise
        except Exception as exc:  # auth, network and API errors
            raise PipelineError(f"could not verify the channel: {exc}")

    if dry_run:
        output = {"ok": specs_ok, "dry_run": True, "channel_verified": yt is not None, "plan": plan}
        if not args.json:
            print(plan_markdown(plan, yt is not None, args.log_note) + "\n")
        print(to_json(output))
        return EXIT_OK if specs_ok else EXIT_FAILED_CHECK

    result, code = publish(yt, plan, args.log_note)
    print(to_json(result))
    if "url" in result and not args.json:
        print(result["url"])
    return code


def main(argv=None) -> int:
    return run_main(_main, argv)
