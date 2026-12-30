#!/usr/bin/env python3
"""Free production watcher: finds new pipeline events and wakes Educator by webhook. No LLM calls."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pipeline import state as state_mod
from pipeline.common import (EXIT_ERROR, EXIT_OK, LOCAL_RENDER_ROOT, PIPELINE_DIR, PRAGUE, REVIEW_ROOT,
                             ArgParser, PipelineError, now_prague, read_json, run_main, to_json,
                             write_json)
from pipeline.review_round import REVIEWERS, parse_verdict

WAKE_ENV_TEMPLATE = """\
# Settings for the study-pipeline watcher (watcher.py). Keep this file private.

# Webhook that wakes Educator. The watcher cannot post until this is set.
EDU_WAKE_URL=

# File holding the webhook signing key. Every POST is signed with it (X-Edu-Signature header).
# Put only the path here, never the key itself.
EDU_WAKE_SECRET_FILE=~/.study-pipeline/wake_secret

# A started review or render with no file changes for this long counts as stalled.
EDU_WATCHER_STALL_MINUTES=45

# Ignore reviews, renders and videos older than this.
EDU_WATCHER_LOOKBACK_HOURS=48
"""

ROUND_DIR = re.compile(r"review_p([12])c(\d+)$")
STUDY_PROCESS = re.compile(r"\.study-review|\.study-videos-local|study[-_ ]videos?\b|review-round", re.I)
UNRELATED_PROCESS = re.compile(r"sealedbox|topdeck", re.I)
QUOTA_OPEN_HOUR = 12  # Prague time


@dataclass
class Config:
    review_root: Path
    local_root: Path
    state_dir: Path
    url: str = ""
    secret_file: Path = PIPELINE_DIR / "wake_secret"
    stall_minutes: float = 45
    lookback_hours: float = 48


# --- configuration -----------------------------------------------------------

def parse_env(text: str) -> dict:
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("\"'")
    return values


def load_config(review_root=REVIEW_ROOT, local_root=LOCAL_RENDER_ROOT, state_dir=PIPELINE_DIR) -> Config:
    path = state_dir / "wake.env"
    if not path.exists():
        state_dir.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(WAKE_ENV_TEMPLATE)
    env = parse_env(path.read_text(encoding="utf-8"))
    try:
        stall = float(env.get("EDU_WATCHER_STALL_MINUTES") or 45)
        lookback = float(env.get("EDU_WATCHER_LOOKBACK_HOURS") or 48)
    except ValueError as exc:
        raise PipelineError(f"bad number in {path}: {exc}")
    secret_file = Path(env.get("EDU_WAKE_SECRET_FILE") or state_dir / "wake_secret").expanduser()
    return Config(review_root, local_root, state_dir, env.get("EDU_WAKE_URL", ""), secret_file, stall, lookback)


# --- scanning ----------------------------------------------------------------

def _prague_date(now: float) -> str:
    return datetime.fromtimestamp(now, PRAGUE).date().isoformat()


def _latest_mtime(folder: Path) -> float:
    latest = 0.0
    for base, _, names in os.walk(folder):
        for name in names:
            try:
                latest = max(latest, os.stat(os.path.join(base, name)).st_mtime)
            except FileNotFoundError:
                pass  # renderers delete temporary files while we look
    return latest


def _round_verdicts(folder: Path) -> dict:
    summary = folder / "summary.json"
    if summary.exists():
        reviewers = read_json(summary).get("reviewers", {})
        return {name: "ERROR" if r.get("error") else r.get("verdict") for name, r in reviewers.items()}
    verdicts = {}
    for name in REVIEWERS:
        # Older hand-run rounds named the file e.g. claude_p1c1.md.
        for path in (folder / f"{name}.md", folder / f"{name}_{folder.name[7:]}.md"):
            if path.exists():
                verdicts[name] = parse_verdict(path.read_text(encoding="utf-8", errors="replace"))
                break
    return verdicts


def _review_event(folder: Path, cfg: Config, now: float):
    match = ROUND_DIR.fullmatch(folder.name)
    base = {"project": str(folder.parent.relative_to(cfg.review_root)), "dir": str(folder),
            "stage": "script" if match.group(1) == "1" else "video", "round": int(match.group(2))}
    done = [folder / f"{r}.done" for r in REVIEWERS]
    finished = [p for p in [folder / "summary.json"] + done if p.exists()]
    if (folder / "summary.json").exists() or all(p.exists() for p in done):
        stamp = max(p.stat().st_mtime for p in finished)
        if (folder / ".picked_up").exists() or now - stamp > cfg.lookback_hours * 3600:
            return None
        return dict(base, type="review_complete", key=f"review_complete:{folder}:{int(stamp)}",
                    verdicts=_round_verdicts(folder))
    # A reviewer's .err file appears when it starts and its .done file when it ends.
    waiting = [r for r in REVIEWERS if (folder / f"{r}.err").exists() and not (folder / f"{r}.done").exists()]
    return _stall_event(dict(base, kind="review", waiting_for=waiting), folder, cfg, now) if waiting else None


def _render_event(folder: Path, cfg: Config, now: float):
    places = (folder, folder / "output", folder / "work")
    started = any((p / "scene.py").exists() for p in places)
    finished = (
        (folder / "producer.done").exists()
        or (folder.parent / f"producer_{folder.name}.done").exists()
        or any((p / "RENDER_NOTES.md").exists() or any(p.glob("*.mp4")) for p in places[:2])
    )
    if not started or finished:
        return None
    root = cfg.review_root if cfg.review_root in folder.parents else cfg.local_root
    base = {"project": str(folder.parent.relative_to(root)), "dir": str(folder), "kind": "render"}
    return _stall_event(base, folder, cfg, now)


def _stall_event(base: dict, folder: Path, cfg: Config, now: float):
    latest = _latest_mtime(folder)
    idle = now - latest
    if idle < cfg.stall_minutes * 60 or idle > cfg.lookback_hours * 3600:
        return None
    return dict(base, type="stalled", key=f"stalled:{folder}:{int(latest)}", idle_minutes=int(idle // 60))


def _video_event(folder: Path, root: Path, handled: dict, cfg: Config, now: float):
    video = folder / "final.mp4"
    if not video.is_file() or (folder / ".synced").exists():
        return None
    stat = video.stat()
    if now - stat.st_mtime > cfg.lookback_hours * 3600:
        return None
    version = state_mod.fingerprint(stat)
    if handled.get(str(video)) == version:
        return None
    return {"type": "video_ready", "key": f"video_ready:{video}:{version}",
            "project": str(folder.relative_to(root)), "file": str(video), "bytes": stat.st_size}


def _active_today(cfg: Config, state: dict, now: float, running: list) -> bool:
    """True if there was any production activity on the Prague date of `now`."""
    midnight = datetime.fromtimestamp(now, PRAGUE).replace(hour=0, minute=0, second=0, microsecond=0)
    date = midnight.date().isoformat()
    if running or any(state["days"].get(date, {}).values()):
        return True
    if any(p.get("updated_at", "").startswith(date) for p in state["projects"].values()):
        return True
    start, end = midnight.timestamp(), (midnight + timedelta(days=1)).timestamp()
    for root in (cfg.review_root, cfg.local_root):
        for base, _, names in os.walk(root):
            for name in names:
                try:
                    if start <= os.stat(os.path.join(base, name)).st_mtime < end:
                        return True
                except FileNotFoundError:
                    pass  # renderers delete temporary files while we look
    return False


def collect_events(cfg: Config, state: dict, now: float, running: list) -> list:
    events = []
    for root in (cfg.review_root, cfg.local_root):
        for folder in state_mod.project_dirs(root):
            if ROUND_DIR.fullmatch(folder.name):
                if root == cfg.review_root:
                    events.append(_review_event(folder, cfg, now))
            elif re.fullmatch(r"p2c\d+", folder.name):
                events.append(_render_event(folder, cfg, now))
            events.append(_video_event(folder, root, state["handled_videos"], cfg, now))
    if datetime.fromtimestamp(now, PRAGUE).hour >= QUOTA_OPEN_HOUR and not _active_today(cfg, state, now, running):
        date = _prague_date(now)
        # Keyed by date only: at most one reminder a day.
        events.append({"type": "quota_open", "key": f"quota_open:{date}", "date": date,
                       "remaining": {k: q["remaining"] for k, q in state_mod.quota(state, date).items()}})
    return [e for e in events if e]


def running_processes(ps_output: str) -> list:
    """Study-video processes only. Command lines stay local because they can contain whole prompts."""
    found = []
    for line in ps_output.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or int(parts[0]) == os.getpid():
            continue
        pid, elapsed, command = parts
        if not STUDY_PROCESS.search(command) or UNRELATED_PROCESS.search(command):
            continue
        if "watcher.py" in command:
            continue
        program = os.path.basename(command.split()[0])
        kind = "reviewer" if program in ("claude", "agy") else "render" if re.search(
            r"manim|ffmpeg|render", command) else "other"
        found.append({"pid": int(pid), "elapsed": elapsed, "program": program, "kind": kind})
    return found


def _ps() -> str:
    proc = subprocess.run(["ps", "-axo", "pid=,etime=,command="], capture_output=True, text=True,
                          errors="replace", timeout=30, check=False)
    return proc.stdout


# --- posting -----------------------------------------------------------------

def read_secret(path: Path) -> str:
    try:
        secret = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise PipelineError(f"cannot read the signing key file {path}: {exc.strerror}; nothing sent")
    except UnicodeDecodeError:
        # The original exception carries the file contents, so drop it.
        raise PipelineError(f"the signing key file {path} is not UTF-8 text; nothing sent") from None
    if not secret:
        raise PipelineError(f"the signing key file {path} is empty; nothing sent")
    return secret


def signature(secret: str, body: bytes, timestamp: int) -> str:
    """X-Edu-Signature value. The key is the secret's text itself, not decoded from hex."""
    digest = hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode("ascii") + body, hashlib.sha256)
    return f"t={timestamp},v1={digest.hexdigest()}"


def send(cfg: Config, payload: dict) -> int:
    """POST the signed payload and return the HTTP status."""
    if not re.match(r"https?://", cfg.url):
        raise PipelineError(f"EDU_WAKE_URL is not set in {cfg.state_dir / 'wake.env'}; nothing sent")
    secret = read_secret(cfg.secret_file)
    body = to_json(payload).encode("utf-8")

    def quoted(text):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

    # The URL and signature go through stdin so they never show up in `ps`.
    config = (f"url = {quoted(cfg.url)}\n"
              f"header = {quoted('X-Edu-Signature: ' + signature(secret, body, int(time.time())))}\n")
    with tempfile.NamedTemporaryFile(prefix="study-pipeline-") as body_file:
        body_file.write(body)  # the exact bytes that were signed
        body_file.flush()
        proc = subprocess.run(
            ["curl", "-sS", "-X", "POST", "--max-time", "30", "-o", os.devnull, "-w", "%{http_code}",
             "-H", "Content-Type: application/json", "--data-binary", f"@{body_file.name}", "-K", "-"],
            input=config, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise PipelineError(f"webhook POST failed: {proc.stderr.strip()}")
    return int(proc.stdout)


def post(cfg: Config, payload: dict) -> None:
    status = send(cfg, payload)
    if not 200 <= status < 300:
        raise PipelineError(f"webhook POST failed: HTTP {status}")


def _status(state: dict, now: float, running: list) -> dict:
    date = _prague_date(now)
    return {"date": date, "quota": state_mod.quota(state, date), "running": running}


def run(cfg: Config, dry_run: bool = False, now=None, ps_output=None, poster=post) -> int:
    now = time.time() if now is None else now
    state = state_mod.load(cfg.state_dir / "state.json")
    seen_path = cfg.state_dir / "watcher_seen.json"
    seen = read_json(seen_path, default={})
    running = running_processes(_ps() if ps_output is None else ps_output)
    fresh = [e for e in collect_events(cfg, state, now, running) if e["key"] not in seen]
    if not fresh:
        if dry_run:
            print("no new events")
        return EXIT_OK
    sent_at = now_prague().isoformat(timespec="seconds")
    payload = {
        "source": "study-pipeline-watcher", "version": 1, "generated_at": sent_at, "events": fresh,
        "status": _status(state, now, running),
    }
    if dry_run:
        print(to_json(payload))
        return EXIT_OK
    poster(cfg, payload)
    # Only after a successful POST, so a failed one is retried on the next run.
    seen.update({e["key"]: sent_at for e in fresh})
    write_json(seen_path, seen)
    print(f"{sent_at} sent {len(fresh)} event(s): {', '.join(e['type'] for e in fresh)}")
    return EXIT_OK


def seed(cfg: Config, now=None, ps_output=None) -> int:
    """Record everything that would be reported now as handled, without posting."""
    now = time.time() if now is None else now
    state_path, seen_path = cfg.state_dir / "state.json", cfg.state_dir / "watcher_seen.json"
    state = state_mod.load(state_path)
    seen = read_json(seen_path, default={})
    events = collect_events(cfg, state, now, running_processes(_ps() if ps_output is None else ps_output))
    # All finished videos, not only recent ones, in case the lookback time is raised later.
    videos = state_mod.current_videos((cfg.review_root, cfg.local_root))
    seeded_at = now_prague().isoformat(timespec="seconds")
    seen.update({e["key"]: seeded_at for e in events})
    write_json(seen_path, seen)
    state["handled_videos"].update(videos)
    write_json(state_path, state)
    print(f"seeded {len(events)} event(s), marked {len(videos)} finished video(s) as handled; nothing sent")
    return EXIT_OK


def test_post(cfg: Config, now=None, ps_output=None) -> int:
    """Send one signed test event. Leaves watcher_seen.json alone."""
    now = time.time() if now is None else now
    state = state_mod.load(cfg.state_dir / "state.json")
    running = running_processes(_ps() if ps_output is None else ps_output)
    status = send(cfg, {
        "source": "study-pipeline-watcher", "version": 1,
        "events": [{"type": "test", "key": f"test-{int(now)}", "note": "wiring test"}],
        "status": _status(state, now, running),
    })
    print(f"HTTP {status}")
    return EXIT_OK if 200 <= status < 300 else EXIT_ERROR


def _main(argv) -> int:
    parser = ArgParser(prog="watcher.py", description="Wake Educator when there is pipeline news.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the payload; send nothing")
    mode.add_argument("--seed", action="store_true",
                      help="record all current events and finished videos as handled; send nothing")
    mode.add_argument("--test-post", action="store_true",
                      help="send one signed test event and print the HTTP status")
    mode.add_argument("--mark-picked-up", type=Path, metavar="DIR",
                      help="mark a review round as handled, then exit")
    args = parser.parse_args(argv)
    if args.mark_picked_up:
        if not ROUND_DIR.fullmatch(args.mark_picked_up.resolve().name) or not args.mark_picked_up.is_dir():
            raise PipelineError(f"not a review round dir: {args.mark_picked_up}")
        marker = args.mark_picked_up / ".picked_up"
        marker.write_text(now_prague().isoformat(timespec="seconds") + "\n", encoding="utf-8")
        print(f"marked {args.mark_picked_up}")
        return EXIT_OK
    if args.seed:
        return seed(load_config())
    if args.test_post:
        return test_post(load_config())
    return run(load_config(), dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(run_main(_main))
