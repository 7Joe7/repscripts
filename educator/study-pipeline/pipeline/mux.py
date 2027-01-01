"""mux: join rendered clips and add the unprocessed narration, copying the video if it is to spec."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from .common import EXIT_OK, ArgParser, PipelineError, run_main, to_json
from .media import (_run_tool, _stream, copy_problems, is_faststart, probe, reencode_args,
                    refuse_overwrite, temp_output, video_checks, warn_reencode)

AUDIO_ARGS = ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", "192k", "-ar", "48000", "-ac", "1"]


def _video_seconds(info: dict) -> float:
    duration = _stream(info, "video").get("duration") or info.get("format", {}).get("duration")
    return float(duration or 0)


def _concat_list(clips: list, seconds: list) -> str:
    lines = ["ffconcat version 1.0"]
    for clip, duration in zip(clips, seconds):
        quoted = str(clip.resolve()).replace("'", "'\\''")
        # Explicit video duration, so that a longer audio track in a clip leaves no gap.
        lines += [f"file '{quoted}'", f"duration {duration:.6f}"]
    return "\n".join(lines) + "\n"


def _verify(path: Path, seconds: float, clip_count: int, frames) -> float:
    """Check the new file before it replaces an earlier one; return its video duration."""
    info = probe(path)
    video = _stream(info, "video")
    if video is None:
        raise PipelineError("muxed file has no video stream; output not written")
    bad = [f"{c['name']} is {c['actual']}" for c in video_checks(video) if not c["ok"]]
    actual = _video_seconds(info)
    if abs(actual - seconds) > (clip_count + 1) / 30:  # up to a frame of rounding per clip
        bad.append(f"video duration is {actual:.3f} s, expected {seconds:.3f} s")
    if frames is not None and int(video.get("nb_frames", 0)) != frames:
        bad.append(f"frame count is {video.get('nb_frames')}, expected {frames}")
    if not is_faststart(path):
        bad.append("moov is not before mdat")
    if bad:
        raise PipelineError("muxed file failed verification; output not written: " + "; ".join(bad))
    return actual


def mux(clips: list, narration: Path, output: Path) -> dict:
    clips, narration, output = [Path(c) for c in clips], Path(narration), Path(output)
    for path in [*clips, narration]:
        if not path.is_file():
            raise PipelineError(f"file not found: {path}")
    refuse_overwrite(output, [*clips, narration])
    infos = [probe(clip) for clip in clips]
    streams = [_stream(info, "video") for info in infos]
    for clip, stream in zip(clips, streams):
        if stream is None:
            raise PipelineError(f"no video stream in {clip}")
    if _stream(probe(narration), "audio") is None:
        raise PipelineError(f"no audio stream in {narration}")

    seconds = [_video_seconds(info) for info in infos]
    problems = copy_problems(clips, streams)
    frames = None  # only a copy must keep the exact frame count
    if problems:
        warn_reencode(problems)
    elif all("nb_frames" in stream for stream in streams):
        frames = sum(int(stream["nb_frames"]) for stream in streams)

    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = temp_output(output)
    try:
        with tempfile.TemporaryDirectory() as work:
            if problems:
                video_inputs = [arg for clip in clips for arg in ("-i", str(clip))]
                video_args, audio_index = reencode_args(len(clips)), len(clips)
            else:
                video_inputs = ["-i", str(clips[0])]
                if len(clips) > 1:
                    playlist = Path(work) / "clips.ffconcat"
                    playlist.write_text(_concat_list(clips, seconds), encoding="utf-8")
                    video_inputs = ["-f", "concat", "-safe", "0", "-i", str(playlist)]
                video_args, audio_index = ["-map", "0:v:0", "-c:v", "copy"], 1
            _run_tool(["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-y", *video_inputs,
                       "-i", str(narration), *video_args, "-map", f"{audio_index}:a:0", *AUDIO_ARGS,
                       "-movflags", "+faststart", str(tmp)])
        duration = _verify(tmp, sum(seconds), len(clips), frames)
        os.replace(tmp, output)
    finally:
        tmp.unlink(missing_ok=True)
    return {
        "inputs": [str(clip) for clip in clips],
        "audio": str(narration),
        "output": str(output),
        "video": "re-encode" if problems else "copy",
        "failed_checks": problems,
        "video_seconds": round(duration, 3),
    }


def _mux(argv) -> int:
    parser = ArgParser(prog="mux", description="Join rendered clips and add the narration. Copies the "
                                               "video; re-encodes only if it misses the spec.")
    parser.add_argument("clips", type=Path, nargs="+", metavar="VIDEO",
                        help="rendered clip(s), in playing order")
    parser.add_argument("--audio", type=Path, required=True, help="narration; muxed without processing")
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    args = parser.parse_args(argv)
    result = mux(args.clips, args.audio, args.output)
    if args.json:
        print(to_json(result))
    else:
        print(f"Muxed {len(args.clips)} clip(s) -> `{result['output']}` "
              f"(video: {result['video']}, {result['video_seconds']:.3f} s)")
    return EXIT_OK


def main(argv=None) -> int:
    return run_main(_mux, argv)
