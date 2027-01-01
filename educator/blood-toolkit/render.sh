#!/bin/bash
# Render through the sandbox wrapper.
#   ./render.sh still SEC out.png [runner args]   one frame as PNG
#   ./render.sh video out.mp4 [runner args]       H.264 video
# BIN=... picks the scene binary; W, H and FPS (default 1920x1080, 60) are passed to both programs.
set -eu
ROOT=/Users/jerneker/.study-review/blood_toolkit
BIN="${BIN:-$ROOT/toolkit/demo_bin}"; W="${W:-1920}"; H="${H:-1080}"; FPS="${FPS:-60}"
MODE="$1"; shift
RAW="-loglevel error -f rawvideo -pix_fmt rgba -s ${W}x${H}"
case "$MODE" in
still) AT="$1"; OUT="$2"; shift 2
    CMD='"$0" --width "$1" --height "$2" --at "$3" "${@:6}" | ffmpeg -y $5 -i - -frames:v 1 "$4"'
    exec "$ROOT/run_sandboxed.sh" "$ROOT/toolkit" "still_${AT}s_${W}x${H}" -- \
        /bin/bash -o pipefail -c "$CMD" "$BIN" "$W" "$H" "$AT" "$OUT" "$RAW" "$@" ;;
video) OUT="$1"; shift
    CMD='"$0" --width "$1" --height "$2" --fps "$3" "${@:6}" | ffmpeg -y $5 -r "$3" -i - -c:v libx264 -preset fast -crf 16 -pix_fmt yuv420p -movflags +faststart "$4"'
    exec "$ROOT/run_sandboxed.sh" "$ROOT/toolkit" "video_${W}x${H}_${FPS}fps" -- \
        /bin/bash -o pipefail -c "$CMD" "$BIN" "$W" "$H" "$FPS" "$OUT" "$RAW" "$@" ;;
*) echo "usage: $0 still SEC out.png | video out.mp4" >&2; exit 2 ;;
esac
