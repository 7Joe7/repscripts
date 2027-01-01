"""speed and scale-chapters: turn the reviewed 1x cut and its description into the published speed."""

from __future__ import annotations

import math
import os
import re
import sys
import tempfile
from pathlib import Path

from .common import (DEFAULT_SPEED, EXIT_FAILED_CHECK, EXIT_OK, ArgParser, PipelineError, at_speed,
                     run_main, speed_value, to_json)
from .media import (MAX_TRUE_PEAK, _duration_check, _run_tool, _stream, check_specs, marked_speed,
                    measure_loudness, probe, refuse_overwrite, specs_markdown, speed_marker)

TARGET_LUFS = -14.0
LIMITER_CEILING_DB = -2.0  # leaves room for the peaks that AAC encoding adds
MAX_MASTER_ATTEMPTS = 8
MIN_CHAPTER_SECONDS = 10  # YouTube drops all chapters if one is shorter


# --- video -------------------------------------------------------------------

def _encode_premaster(source: Path, premaster: Path, speed: float) -> None:
    """The slow step, done once. PCM audio, so the final AAC encode is the only lossy one."""
    _run_tool(["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-y", "-i", str(source),
               "-map", "0:v:0", "-map", "0:a:0",
               "-vf", f"setpts=(PTS-STARTPTS)/{speed:g},fps=30",
               "-af", f"asetpts=PTS-STARTPTS,atempo={speed:g}",
               "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
               "-c:a", "pcm_s24le", "-ar", "48000", "-ac", "1", str(premaster)])


def _master(premaster: Path, output: Path, speed: float, gain: float, ceiling: float) -> None:
    limit = 10 ** (ceiling / 20)
    # Limit at 192 kHz, so that inter-sample peaks are caught too.
    audio = (f"aresample=192000,volume={gain:.3f}dB,alimiter=limit={limit:.4f}:attack=5:release=60:"
             "level=false:latency=true,aresample=48000")
    _run_tool(["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-y", "-i", str(premaster),
               "-map", "0:v:0", "-c:v", "copy", "-map", "0:a:0", "-af", audio,
               "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k", "-ar", "48000", "-ac", "1",
               "-metadata", f"comment={speed_marker(speed)}", "-movflags", "+faststart", str(output)])


def speed_up(source: Path, output: Path, speed: float = DEFAULT_SPEED, long: bool = False,
             max_duration=None) -> dict:
    """Write a sped-up, re-mastered copy. The output appears only once it passes every spec."""
    source, output = Path(source), Path(output)
    if speed == 1:
        raise PipelineError("--speed must be above 1; the 1x cut needs no new file")
    if not source.is_file():
        raise PipelineError(f"file not found: {source}")
    refuse_overwrite(output, [source])
    info = probe(source)
    if _stream(info, "video") is None or _stream(info, "audio") is None:
        raise PipelineError(f"{source} needs both a video and an audio stream")
    if marked_speed(info):
        raise PipelineError(f"{source} is already sped up ({marked_speed(info):g}x); start from the 1x cut",
                            EXIT_FAILED_CHECK)
    seconds = float(info["format"]["duration"])
    ok, expected = _duration_check(round(seconds, 3), long, max_duration)
    if not ok:
        raise PipelineError(f"the 1x cut is {seconds:.3f} s, expected {expected}"
                            + ("" if long else " (long videos need --long)"), EXIT_FAILED_CHECK)

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".speed-", dir=output.parent) as work:
        premaster, mastered = Path(work) / "premaster.mov", Path(work) / "mastered.mp4"
        print(f"[speed] encoding at {speed:g}x", file=sys.stderr)
        _encode_premaster(source, premaster, speed)
        loudness = float(measure_loudness(premaster)["input_i"])
        if not math.isfinite(loudness):
            raise PipelineError("audio is silent; nothing to normalise")
        gain, ceiling = TARGET_LUFS - loudness, LIMITER_CEILING_DB
        for attempt in range(1, MAX_MASTER_ATTEMPTS + 1):
            _master(premaster, mastered, speed, gain, ceiling)
            specs = check_specs(mastered, long, max_duration, speed=speed)
            lufs, peak = specs["integrated_lufs"], specs["true_peak_dbfs"]
            print(f"[speed] master {attempt}: gain {gain:+.2f} dB, limiter {ceiling:.2f} dB -> "
                  f"{lufs} LUFS, {peak} dBFS", file=sys.stderr)
            failed = {c["name"] for c in specs["checks"] if not c["ok"]}
            if not failed:
                break
            if failed - {"integrated loudness", "true peak"} or lufs is None or peak is None:
                raise PipelineError("sped-up file failed its checks; output not written\n"
                                    + specs_markdown(specs), EXIT_FAILED_CHECK)
            if "true peak" in failed:
                ceiling -= peak - MAX_TRUE_PEAK + 0.2
            gain += TARGET_LUFS - lufs
        else:
            raise PipelineError(f"loudness still off after {MAX_MASTER_ATTEMPTS} attempts; output not "
                                "written\n" + specs_markdown(specs), EXIT_FAILED_CHECK)
        if abs(specs["duration_seconds"] - seconds / speed) > 0.1:
            raise PipelineError(f"sped-up file is {specs['duration_seconds']} s, expected "
                                f"{seconds / speed:.3f} s; output not written", EXIT_FAILED_CHECK)
        os.replace(mastered, output)
    specs["file"] = str(output)
    return {"input": str(source), "output": str(output), "speed": speed, "attempts": attempt,
            "gain_db": round(gain, 3), "limiter_db": round(ceiling, 3), "specs": specs}


# --- description chapters ----------------------------------------------------

# A time at the start of a line, optionally after a bullet or bracket. Times inside text stay as is.
_CHAPTER = re.compile(r"^([ \t]*(?:[-*•][ \t]*)?[(\[]?)((?:\d{1,2}:)?\d{1,2}:\d{2})(?![\d:])", re.M)
_MARKER = re.compile(r"\A\ufeff?<!-- chapters: (\d+(?:\.\d+)?)x -->[ \t]*\r?\n")


def chapter_marker(speed: float) -> str:
    """First line of a scaled description. publish checks and removes it."""
    return f"<!-- chapters: {speed:g}x -->"


def split_chapter_marker(text: str) -> tuple:
    """Return (speed of the chapter times, text without the marker). No marker means 1x."""
    match = _MARKER.match(text)
    return (float(match.group(1)), text[match.end():]) if match else (1.0, text)


def has_chapters(text: str) -> bool:
    return bool(_CHAPTER.search(text))


def _seconds(stamp: str) -> int:
    total = 0
    for part in stamp.split(":"):
        total = total * 60 + int(part)
    return total


def scale_chapters(text: str, speed: float) -> tuple:
    """Divide chapter times by `speed`. Returns (marked text, [(old, new), ...])."""
    done, text = split_chapter_marker(text)
    if done != 1:
        raise PipelineError(f"chapter times are already scaled to {done:g}x; start from the 1x description",
                            EXIT_FAILED_CHECK)
    changes = []

    def scale(match):
        stamp = match.group(2)
        # Round down, so that a chapter link never skips the chapter's first words.
        seconds = int(_seconds(stamp) / speed + 1e-6)
        fields = stamp.split(":")
        if len(fields) == 3:
            new = f"{seconds // 3600:0{len(fields[0])}d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
        else:
            new = f"{seconds // 60:0{len(fields[0])}d}:{seconds % 60:02d}"
        changes.append((stamp, new))
        return match.group(1) + new

    # The title line is never a chapter.
    title = re.match(r"\s*[^\n]*\n?", text).group()
    body = _CHAPTER.sub(scale, text[len(title):])
    if not changes:
        raise PipelineError("no chapter times found; use the description as it is", EXIT_FAILED_CHECK)
    return f"{chapter_marker(speed)}\n{title}{body}", changes


# --- CLI ---------------------------------------------------------------------

def _parser(prog: str, description: str, default_output: str) -> ArgParser:
    parser = ArgParser(prog=prog, description=description)
    parser.add_argument("input", type=Path)
    parser.add_argument("-o", "--output", type=Path, help=f"default: {default_output} next to the input")
    parser.add_argument("--speed", type=speed_value, default=DEFAULT_SPEED, help="default: %(default)s")
    return parser


def _speed(argv) -> int:
    parser = _parser("speed", "Make the sped-up cut to publish, mastered to spec.", "<name>_<speed>.mp4")
    parser.add_argument("--long", action="store_true", help="long video: 360-720 s at 1x")
    parser.add_argument("--max-duration", type=float, metavar="SEC", help="override the upper limit at 1x")
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    args = parser.parse_args(argv)
    output = args.output or at_speed(args.input, args.speed).with_suffix(".mp4")
    result = speed_up(args.input, output, args.speed, args.long, args.max_duration)
    if args.json:
        print(to_json(result))
    else:
        print(f"Sped up `{result['input']}` {args.speed:g}x -> `{result['output']}` "
              f"(gain {result['gain_db']:+.2f} dB, {result['attempts']} attempt(s))\n")
        print(specs_markdown(result["specs"]))
    return EXIT_OK


def _scale_chapters(argv) -> int:
    parser = _parser("scale-chapters", "Divide a description's chapter times by the speed.",
                     "<name>_<speed>.md")
    args = parser.parse_args(argv)
    if args.speed == 1:
        raise PipelineError("--speed must be above 1; the 1x description needs no change")
    output = args.output or at_speed(args.input, args.speed)
    refuse_overwrite(output, [args.input])
    text, changes = scale_chapters(args.input.read_text(encoding="utf-8"), args.speed)
    output.write_text(text, encoding="utf-8")
    for old, new in changes:
        print(f"{old} -> {new}")
    starts = [_seconds(new) for _, new in changes]
    if any(b - a < MIN_CHAPTER_SECONDS for a, b in zip(starts, starts[1:])):
        print(f"WARNING: a chapter is now under {MIN_CHAPTER_SECONDS} s; YouTube will show no chapters",
              file=sys.stderr)
    print(f"Wrote `{output}`")
    return EXIT_OK


def speed_main(argv=None) -> int:
    return run_main(_speed, argv)


def scale_chapters_main(argv=None) -> int:
    return run_main(_scale_chapters, argv)
