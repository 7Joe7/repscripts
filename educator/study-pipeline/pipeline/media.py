"""check-specs and master-audio: verify and master final videos with ffmpeg/ffprobe."""

from __future__ import annotations

import json
import math
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

from .common import (EXIT_FAILED_CHECK, EXIT_OK, ArgParser, PipelineError, run_main, speed_value,
                     to_json, write_json)

WIDTH, HEIGHT = 1280, 720
FPS_RANGE = (29.97, 30.03)
LUFS_RANGE = (-14.5, -13.5)
MAX_TRUE_PEAK = -1.0
SHORT_MAX_SECONDS = 180.0
LONG_RANGE_SECONDS = (360.0, 720.0)
# A sped-up file may be this much off at a limit: two frames, for frame and AAC packet rounding.
SPEED_ROUNDING_SECONDS = 2 / 30
# Master below MAX_TRUE_PEAK, because AAC encoding can push inter-sample peaks up again.
TRUE_PEAK_TARGET = -1.5
TOOL_TIMEOUT_SECONDS = 1800
# Used only when a video stream misses the spec and therefore cannot be copied.
REENCODE_SETTINGS = ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
                     "-r", "30"]


# --- probing -----------------------------------------------------------------

def _run_tool(cmd: list) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", timeout=TOOL_TIMEOUT_SECONDS)
    except FileNotFoundError:
        raise PipelineError(f"{cmd[0]} not found on PATH")
    except subprocess.TimeoutExpired:
        raise PipelineError(f"{cmd[0]} timed out after {TOOL_TIMEOUT_SECONDS} s")
    if proc.returncode != 0:
        raise PipelineError(f"{cmd[0]} failed: {proc.stderr.strip()[-800:]}")
    return proc


def probe(path: Path) -> dict:
    proc = _run_tool(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                      "-show_data_hash", "md5", "-of", "json", str(path)])
    return json.loads(proc.stdout)


def _stream(info: dict, kind: str):
    return next((s for s in info.get("streams", []) if s.get("codec_type") == kind), None)


def speed_marker(speed: float) -> str:
    """The `comment` tag that the speed command writes into its output."""
    return f"speed={speed:g}"


def marked_speed(info: dict):
    """Speed recorded in a probed file by the speed command, or None."""
    comment = info.get("format", {}).get("tags", {}).get("comment", "")
    match = re.fullmatch(r"speed=(\d+(?:\.\d+)?)", comment)
    return float(match.group(1)) if match else None


def is_faststart(path: Path) -> bool:
    """True if the top-level `moov` box comes before `mdat`."""
    size_on_disk = os.path.getsize(path)
    offset = 0
    moov_seen = False
    with open(path, "rb") as handle:
        while offset + 8 <= size_on_disk:
            handle.seek(offset)
            size, kind = struct.unpack(">I4s", handle.read(8))
            header = 8
            if size == 1:  # 64-bit size follows the type
                extended = handle.read(8)
                if len(extended) < 8:
                    return False
                size, header = struct.unpack(">Q", extended)[0], 16
            elif size == 0:  # box runs to the end of the file
                size = size_on_disk - offset
            if kind == b"mdat":
                return moov_seen
            if kind == b"moov":
                moov_seen = True
            if size < header:
                return False
            offset += size
    return False


def parse_loudnorm(stderr: str) -> dict:
    """Extract the JSON block that loudnorm prints at the end of stderr."""
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end < start:
        raise PipelineError("could not find loudnorm measurements in ffmpeg output")
    return json.loads(stderr[start:end + 1])


def _loudnorm(true_peak_target: float) -> str:
    return f"loudnorm=I=-14.0:TP={true_peak_target}:LRA=11"


def measure_loudness(path: Path, mono: bool = False,
                     true_peak_target: float = TRUE_PEAK_TARGET) -> dict:
    # When mastering, measure the mono downmix, because that is what gets normalised.
    downmix = "aformat=channel_layouts=mono," if mono else ""
    proc = _run_tool(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
                      "-af", f"{downmix}{_loudnorm(true_peak_target)}:print_format=json",
                      "-f", "null", "-"])
    return parse_loudnorm(proc.stderr)


# --- spec checks -------------------------------------------------------------

def _fps(stream: dict) -> float:
    num, _, den = stream.get("avg_frame_rate", "0/1").partition("/")
    return float(num) / float(den or 1) if float(den or 1) else 0.0


def _check(name, ok, actual, expected) -> dict:
    return {"name": name, "ok": bool(ok), "actual": actual, "expected": expected}


def video_checks(video: dict, allow_high_quality: bool = False) -> list:
    """The video-stream part of the spec. Also decides whether a stream may be copied."""
    size = f"{video.get('width')}x{video.get('height')}"
    fps = round(_fps(video), 3)
    return [
        _check("resolution", size in ([f"{WIDTH}x{HEIGHT}", "2560x1440"] if allow_high_quality
                                       else [f"{WIDTH}x{HEIGHT}"]),
               size, f"{WIDTH}x{HEIGHT}" + (" or 2560x1440" if allow_high_quality else "")),
        _check("frame rate", FPS_RANGE[0] <= fps <= FPS_RANGE[1]
               or (allow_high_quality and 59.94 <= fps <= 60.03),
               fps, "30 (29.97-30.03)" + (" or 60 (59.94-60.03)" if allow_high_quality else "")),
        _check("video codec", video.get("codec_name") == "h264", video.get("codec_name"), "h264"),
        _check("pixel format", video.get("pix_fmt") == "yuv420p", video.get("pix_fmt"), "yuv420p"),
    ]


def _duration_check(seconds: float, long: bool, max_duration, speed: float = 1.0):
    """The limits always apply to the 1x cut, so a sped-up file is converted back first."""
    unit = "s" if speed == 1 else "s at 1x"
    tolerance = 0 if speed == 1 else SPEED_ROUNDING_SECONDS * speed
    seconds *= speed
    if long:
        low = LONG_RANGE_SECONDS[0]
        high = LONG_RANGE_SECONDS[1] if max_duration is None else max_duration
        return low - tolerance <= seconds <= high + tolerance, f"{low:g}-{high:g} {unit}"
    high = SHORT_MAX_SECONDS if max_duration is None else max_duration
    return 0 < seconds < high + tolerance, f"< {high:g} {unit}"


def check_specs(path: Path, long: bool = False, max_duration=None, audio_only: bool = False,
                speed: float = 1.0) -> dict:
    """Check a file against the charter specs. `audio_only` skips the video-stream checks.

    `speed` is how much faster the file plays than its 1x cut.
    """
    path = Path(path)
    if not path.is_file():
        raise PipelineError(f"file not found: {path}")
    info = probe(path)
    video, audio = _stream(info, "video"), _stream(info, "audio")
    checks = []

    def add(name, ok, actual, expected):
        checks.append(_check(name, ok, actual, expected))

    if not audio_only:
        if video is None:
            add("video stream", False, "missing", "H.264")
        else:
            checks += video_checks(video, allow_high_quality=True)

    faststart = is_faststart(path)
    add("faststart", faststart, "moov first" if faststart else "moov not before mdat",
        "moov before mdat")

    seconds = round(float(info.get("format", {}).get("duration", 0)), 3)
    ok, expected = _duration_check(seconds, long, max_duration, speed)
    add("duration", ok, seconds if speed == 1 else f"{seconds} ({seconds * speed:.3f} at 1x)", expected)
    marked = marked_speed(info)
    if marked is not None or speed != 1:
        add("speed", marked in (None, speed), "not marked in file" if marked is None else f"{marked:g}x",
            f"{speed:g}x")

    lufs = peak = None
    if audio is None:
        add("audio stream", False, "missing", "AAC-LC")
    else:
        codec = f"{audio.get('codec_name')} ({audio.get('profile', '?')})"
        add("audio codec", audio.get("codec_name") == "aac" and audio.get("profile") == "LC",
            codec, "aac (LC)")
        add("sample rate", str(audio.get("sample_rate")) == "48000", audio.get("sample_rate"), "48000")
        add("channels", audio.get("channels") == 1, audio.get("channels"), "1 (mono)")
        measured = measure_loudness(path)
        lufs, peak = float(measured["input_i"]), float(measured["input_tp"])
        add("integrated loudness", LUFS_RANGE[0] <= lufs <= LUFS_RANGE[1], f"{lufs:.2f} LUFS",
            f"-14.0 LUFS ({LUFS_RANGE[0]} to {LUFS_RANGE[1]})")
        add("true peak", peak <= MAX_TRUE_PEAK, f"{peak:.2f} dBFS", f"<= {MAX_TRUE_PEAK} dBFS")

    return {
        "file": str(path),
        "ok": all(c["ok"] for c in checks),
        "duration_seconds": seconds,
        "speed": speed,
        # Silence measures as -inf, which is not valid JSON.
        "integrated_lufs": lufs if lufs is not None and math.isfinite(lufs) else None,
        "true_peak_dbfs": peak if peak is not None and math.isfinite(peak) else None,
        "checks": checks,
    }


def specs_markdown(result: dict) -> str:
    lines = [f"**Specs: {'PASS' if result['ok'] else 'FAIL'}** `{result['file']}`", "",
             "| Check | Result | Actual | Expected |", "| --- | --- | --- | --- |"]
    for c in result["checks"]:
        lines.append(f"| {c['name']} | {'ok' if c['ok'] else 'FAIL'} | {c['actual']} | {c['expected']} |")
    return "\n".join(lines)


# --- copy or re-encode (shared with mux.py) ----------------------------------

def refuse_overwrite(output: Path, inputs: list) -> None:
    for path in inputs:
        # samefile also catches hard links and case-only differences on macOS.
        if path.resolve() == output.resolve() or (output.exists() and os.path.samefile(path, output)):
            raise PipelineError("output must be a different file from the input")


def temp_output(output: Path) -> Path:
    """Write next to the target and rename, so a failed run never clobbers an earlier good file."""
    return output.with_name(f".{output.stem}.{os.getpid()}.tmp{output.suffix or '.mp4'}")


def copy_problems(paths: list, streams: list) -> list:
    """Reasons why these video streams cannot be copied (and joined); empty if they can."""
    problems = [f"{path.name}: {c['name']} is {c['actual']}, expected {c['expected']}"
                for path, stream in zip(paths, streams) for c in video_checks(stream) if not c["ok"]]
    # Joined clips share one set of decoder parameters and one clock in the output.
    for key, name in (("extradata_hash", "H.264 parameters"), ("time_base", "time base")):
        if len({stream.get(key) for stream in streams}) > 1:
            problems.append(f"clips have different {name}")
    return problems


def warn_reencode(problems: list) -> None:
    print(f"WARNING: cannot copy the video; failed checks: {'; '.join(problems)}\n"
          f"WARNING: falling back to re-encoding with {' '.join(REENCODE_SETTINGS)}", file=sys.stderr)


def reencode_args(count: int) -> list:
    """ffmpeg arguments that bring the video of inputs 0 to count-1 to spec and join them."""
    fix = (f"fps=30,scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:out_range=tv,"
           f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p")
    if count == 1:
        graph = f"[0:v:0]{fix}[v]"
    else:
        graph = "".join(f"[{i}:v:0]{fix}[v{i}];" for i in range(count))
        graph += "".join(f"[v{i}]" for i in range(count)) + f"concat=n={count}:v=1:a=0[v]"
    return ["-filter_complex", graph, "-map", "[v]", *REENCODE_SETTINGS]


# --- mastering ---------------------------------------------------------------

def master_audio(source: Path, output: Path, long: bool = False, max_duration=None,
                 true_peak_target: float = TRUE_PEAK_TARGET) -> dict:
    """Two-pass loudnorm to AAC-LC mono; a video stream that meets the spec is copied untouched."""
    source, output = Path(source), Path(output)
    if not source.is_file():
        raise PipelineError(f"file not found: {source}")
    refuse_overwrite(output, [source])
    info = probe(source)
    if _stream(info, "audio") is None:
        raise PipelineError(f"no audio stream in {source}")
    video = _stream(info, "video")
    has_video = video is not None
    problems = copy_problems([source], [video]) if has_video else []

    first = measure_loudness(source, mono=True, true_peak_target=true_peak_target)
    if not math.isfinite(float(first["input_i"])):
        raise PipelineError("audio is silent; nothing to normalise")
    audio_filter = (
        f"aformat=channel_layouts=mono,{_loudnorm(true_peak_target)}"
        f":measured_I={first['input_i']}:measured_TP={first['input_tp']}"
        f":measured_LRA={first['input_lra']}:measured_thresh={first['input_thresh']}"
        f":offset={first['target_offset']}:linear=true"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = temp_output(output)
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-y", "-i", str(source)]
    if problems:
        warn_reencode(problems)
        cmd += reencode_args(1)
    elif has_video:
        cmd += ["-map", "0:v:0", "-c:v", "copy"]
    cmd += ["-map", "0:a:0", "-af", audio_filter, "-c:a", "aac", "-profile:a", "aac_low",
            "-b:a", "128k", "-ar", "48000", "-ac", "1", "-movflags", "+faststart", str(tmp)]
    try:
        _run_tool(cmd)
        os.replace(tmp, output)
    finally:
        tmp.unlink(missing_ok=True)

    return {
        "input": str(source),
        "output": str(output),
        "input_lufs": float(first["input_i"]),
        "input_true_peak_dbfs": float(first["input_tp"]),
        "specs": check_specs(output, long, max_duration, audio_only=not has_video),
    }


# --- CLI ---------------------------------------------------------------------

def _add_common(parser):
    parser.add_argument("--long", action="store_true", help="long video: accept 360-720 s at 1x")
    parser.add_argument("--max-duration", type=float, metavar="SEC", help="override the upper limit")
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")


def _check_specs(argv) -> int:
    parser = ArgParser(prog="check-specs", description="Check a video against the charter specs.")
    parser.add_argument("file", type=Path)
    _add_common(parser)
    parser.add_argument("--speed", type=speed_value, default=1.0,
                        help="speed of this file; length limits apply to the 1x cut (default: 1)")
    parser.add_argument("--json-out", type=Path, help="also write the JSON result to this file")
    args = parser.parse_args(argv)
    result = check_specs(args.file, args.long, args.max_duration, speed=args.speed)
    if args.json_out:
        write_json(args.json_out, result)
    print(to_json(result) if args.json else specs_markdown(result))
    return EXIT_OK if result["ok"] else EXIT_FAILED_CHECK


def _master_audio(argv) -> int:
    parser = ArgParser(prog="master-audio", description="Two-pass loudness mastering + spec check.")
    parser.add_argument("input", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--true-peak-target", type=float, default=TRUE_PEAK_TARGET, metavar="DB",
                        help="loudnorm true-peak target before AAC encoding (default: %(default)s)")
    _add_common(parser)
    args = parser.parse_args(argv)
    result = master_audio(args.input, args.output, args.long, args.max_duration,
                          args.true_peak_target)
    if args.json:
        print(to_json(result))
    else:
        print(f"Mastered `{result['input']}` ({result['input_lufs']:.2f} LUFS, "
              f"{result['input_true_peak_dbfs']:.2f} dBFS) -> `{result['output']}`\n")
        print(specs_markdown(result["specs"]))
    return EXIT_OK if result["specs"]["ok"] else EXIT_FAILED_CHECK


def check_specs_main(argv=None) -> int:
    return run_main(_check_specs, argv)


def master_audio_main(argv=None) -> int:
    return run_main(_master_audio, argv)
