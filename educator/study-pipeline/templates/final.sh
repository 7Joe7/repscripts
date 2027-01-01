#!/bin/zsh
# Canonical final.sh. Copy it from educator/study-pipeline/templates into the render folder (p2cN),
# edit only the project settings, and never replace the mux step with an ffmpeg command.
#
# usage: final.sh          -> render every scene (one at a time), mux, checks, contact sheets
#        final.sh mux      -> skip the render
#        final.sh preview  -> every scene at 5 fps, layout check only; contact sheets into preview/
#                             if there is a single scene
set -e
cd ${0:A:h}
export PATH=/opt/homebrew/bin:$PATH

# --- project settings ---
SCENE_FILE=scene.py
SCENES=(MyScene)                       # one scene, or several in playing order: (Beat1 Beat2 Beat3)
NARRATION=../p1c1/narration_p1c1.wav

# --- shared; do not edit ---
MANIM=/Users/jerneker/.study-videos-local/venv/bin/manim
PIPELINE=/Users/jerneker/repscripts/educator/study-pipeline/study-pipeline   # runs in place, not copied
idle() {  # wait (max 30 min) until no other manim/ffmpeg job runs on this Mac
  for i in {1..180}; do
    ps axo command= | grep -qE '^[^ ]*([Pp]ython[^ ]*) +([^ ]*/)?manim |^[^ ]*([Pp]ython[^ ]*) -m manim|^([^ ]*/)?(ffmpeg|manim) ' || return 0
    echo "waiting for another manim/ffmpeg job"; sleep 10
  done
  echo "other job still running"; exit 1
}
render() {  # render FPS
  for scene in $SCENES; do
    idle
    nice -n 10 $MANIM render -r 1280,720 --fps $1 --media_dir media --disable_caching --progress_bar none -v WARNING -o $scene.mp4 $SCENE_FILE $scene </dev/null
  done
}
if [[ $1 == preview ]]; then
  render 5
  # Sheets follow the whole video's timing, so they only work when one scene covers all of it.
  if [[ -f sheets.sh && $#SCENES == 1 ]]; then idle; zsh ./sheets.sh media/videos/${SCENE_FILE:t:r}/720p5/$SCENES.mp4 preview; fi
  exit
fi
[[ $1 == mux ]] || render 30
idle
# Copies Manim's video; re-encodes with a warning only if it misses the spec. Narration stays unprocessed.
nice -n 10 $PIPELINE mux media/videos/${SCENE_FILE:t:r}/720p30/${^SCENES}.mp4 --audio $NARRATION -o render.mp4
ffprobe -v error -show_entries stream=codec_name,profile,width,height,pix_fmt,avg_frame_rate,nb_frames,sample_rate,channels,duration:format=duration -of compact render.mp4
# Loudness before mastering, for information. master-audio sets the final level.
nice -n 10 ffmpeg -nostdin -hide_banner -i render.mp4 -map 0:a -af ebur128=peak=true -f null - 2>&1 | tail -14
# Contact sheets depend on the project's beat timing, so sheets.sh is written per project.
if [[ -f sheets.sh ]]; then zsh ./sheets.sh render.mp4 contact_sheets; else echo "no sheets.sh: contact sheets skipped"; fi
