"""Constants and small helpers shared by every command."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_FAILED_CHECK = 2

PRAGUE = ZoneInfo("Europe/Prague")
PIPELINE_DIR = Path.home() / ".study-pipeline"
REVIEW_ROOT = Path.home() / ".study-review"
LOCAL_RENDER_ROOT = Path.home() / ".study-videos-local"

# New videos are produced and reviewed at 1x and published at this speed.
DEFAULT_SPEED = 1.5

# English subject key -> (Spanish key or None if there is no Spanish playlist, display name)
SUBJECTS = {
    "electronics": ("electronica", "Electronics"),
    "biology": ("biologia", "Biology"),
    "statistics": ("estadistica", "Statistics"),
    "ai_maths": ("matematicas_de_la_ia", "AI Maths"),
    "future_history": ("historias_del_futuro", "Histories from the Future"),
    "law_policy": (None, "Law & Policy"),
    "physics": (None, "Physics"),
    "computing": (None, "Computing"),
}


class PipelineError(Exception):
    """An expected failure with a message for the user and an exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message)
        self.exit_code = exit_code


class ArgParser(argparse.ArgumentParser):
    """argparse exits 2 on bad arguments; here 2 means REVISE / spec violation, so use 1."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def subject_key(subject: str) -> str:
    """Return the English key for an English or Spanish subject key."""
    wanted = subject.strip().lower().replace("-", "_").replace(" ", "_")
    for english, (spanish, _) in SUBJECTS.items():
        if wanted in (english, spanish):
            return english
    known = ", ".join(f"{en}/{es}" if es else en for en, (es, _) in SUBJECTS.items())
    raise PipelineError(f"unknown subject {subject!r} (known: {known})", EXIT_FAILED_CHECK)


def speed_value(text: str) -> float:
    """argparse type for a playback speed."""
    speed = float(text)
    if not 1 <= speed <= 2:
        raise argparse.ArgumentTypeError("speed must be from 1 to 2")
    return speed


def at_speed(path: Path, speed: float) -> Path:
    """final.mp4 -> final_1.5.mp4; the 1x file keeps its plain name."""
    return path if speed == 1 else path.with_name(f"{path.stem}_{speed:g}{path.suffix}")


def now_prague() -> datetime:
    return datetime.now(PRAGUE)


def md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path, default=None):
    """Read JSON; a missing file gives `default` (if set), a corrupt one is always an error."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        if default is not None:
            return default
        raise PipelineError(f"file not found: {path}")
    except ValueError as exc:
        raise PipelineError(f"invalid JSON in {path}: {exc}")


def write_json(path: Path, data) -> None:
    """Write JSON atomically, so a crash never leaves a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(to_json(data) + "\n", encoding="utf-8")
    if path.exists():
        os.chmod(tmp, path.stat().st_mode & 0o777)
    os.replace(tmp, path)


def to_json(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def run_main(func, argv=None) -> int:
    """Run a command body, turning expected errors into a message and exit code."""
    try:
        return func(argv)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
