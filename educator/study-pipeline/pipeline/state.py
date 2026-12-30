"""state: daily quota counts (Prague dates) and tracked project statuses."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from .common import (EXIT_OK, LOCAL_RENDER_ROOT, PIPELINE_DIR, REVIEW_ROOT, ArgParser, PipelineError,
                     now_prague, read_json, run_main, to_json, write_json)

STATE_PATH = PIPELINE_DIR / "state.json"
VIDEO_ROOTS = (REVIEW_ROOT, LOCAL_RENDER_ROOT)
SKIP_DIRS = {"venv", "models", "tools", ".git"}
TARGETS = {"en_short": 5, "es_short": 2, "en_long": 1}


def load(path: Path) -> dict:
    state = read_json(path, default={"version": 1})
    state.setdefault("days", {})      # date -> kind -> [project ids]
    state.setdefault("projects", {})  # project id -> status fields
    state.setdefault("handled_videos", {})  # final.mp4 path -> fingerprint the watcher stays silent about
    return state


def _dirs(root: Path, depth: int):
    """Yield directories below root, at most `depth` levels down."""
    if depth == 0 or not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if child.is_dir() and not child.is_symlink() and child.name not in SKIP_DIRS:
            yield child
            yield from _dirs(child, depth - 1)


def project_dirs(root: Path):
    # Depth 3 covers <project>/<dir> and <batch>/<project>/<dir>.
    return _dirs(root, 3)


def fingerprint(stat: os.stat_result) -> str:
    """Identify one version of a file; a re-render gives a new value."""
    return f"{stat.st_size}:{int(stat.st_mtime)}"


def current_videos(roots, project=None) -> dict:
    """Return {path: fingerprint} of every final.mp4, or only those of one project."""
    videos = {}
    for root in roots:
        for folder in project_dirs(root):
            relative, video = folder.relative_to(root), folder / "final.mp4"
            if project in (None, str(relative), *relative.parts) and video.is_file():
                videos[str(video)] = fingerprint(video.stat())
    return videos


def today() -> str:
    return now_prague().date().isoformat()


def quota(state: dict, date: str) -> dict:
    """Return {kind: {done, target, remaining}} for one Prague date."""
    day = state["days"].get(date, {})
    result = {}
    for kind, target in TARGETS.items():
        done = len(day.get(kind, []))
        result[kind] = {"done": done, "target": target, "remaining": max(0, target - done)}
    return result


def record(state: dict, project: str, status: str, date: str, kind=None, url=None, video_id=None) -> None:
    """Update a project. Status "published" counts towards the day's quota, once per project."""
    entry = state["projects"].setdefault(project, {})
    kind = kind or entry.get("kind")
    if status == "published":
        if kind is None:
            raise PipelineError("--kind is needed to record a published video")
        counted = state["days"].setdefault(date, {}).setdefault(kind, [])
        if project not in counted:
            counted.append(project)
    updates = {"kind": kind, "status": status, "url": url, "video_id": video_id,
               "updated_at": now_prague().isoformat(timespec="seconds")}
    entry.update({k: v for k, v in updates.items() if v is not None})


def show_markdown(state: dict, date: str) -> str:
    lines = [f"Quota for {date} (Prague):"]
    for kind, q in quota(state, date).items():
        lines.append(f"- {kind}: {q['done']}/{q['target']}")
    if state["projects"]:
        lines += ["", "Projects:"]
        for name, p in sorted(state["projects"].items()):
            lines.append(f"- {name}: {p.get('status', '-')}, synced: {'yes' if p.get('synced') else 'no'}"
                         + (f", {p['url']}" if p.get("url") else ""))
    return "\n".join(lines)


def _date(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(value)
    return value


def _main(argv) -> int:
    parser = ArgParser(prog="state", description="Quota counts and project statuses.")
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("show")
    p.add_argument("--date", type=_date)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("record", help="set a project's status; 'published' counts to the quota")
    p.add_argument("--project", required=True)
    p.add_argument("--kind", choices=list(TARGETS))
    p.add_argument("--status", default="published")
    p.add_argument("--date", type=_date)
    p.add_argument("--url")
    p.add_argument("--video-id")
    p = sub.add_parser("mark-synced", help="tell the watcher the current final.mp4 is on the box")
    p.add_argument("--project", required=True)
    p = sub.add_parser("reset", help="clear one day's quota counts (default: today)")
    p.add_argument("--date", type=_date)
    args = parser.parse_args(argv)

    state = load(STATE_PATH)
    date = getattr(args, "date", None) or today()
    if args.action == "show":
        if args.json:
            print(to_json({"date": date, "quota": quota(state, date), "projects": state["projects"]}))
        else:
            print(show_markdown(state, date))
        return EXIT_OK
    if args.action == "record":
        record(state, args.project, args.status, date, args.kind, args.url, args.video_id)
    elif args.action == "mark-synced":
        state["projects"].setdefault(args.project, {})["synced"] = True
        videos = current_videos(VIDEO_ROOTS, args.project)
        state["handled_videos"].update(videos)
        if not videos:
            print(f"note: no final.mp4 found for {args.project}; a later one will be announced", file=sys.stderr)
    else:
        state["days"].pop(date, None)
    write_json(STATE_PATH, state)
    print(show_markdown(state, date))
    return EXIT_OK


def main(argv=None) -> int:
    return run_main(_main, argv)
