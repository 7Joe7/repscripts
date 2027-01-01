# study-pipeline

Command-line tools for producing study videos, plus a watcher that wakes Educator when something needs attention. The watcher makes no LLM calls. Everything uses the Python standard library (3.9 or newer). Only `publish` needs the Google packages, which are in the box venv.

The code lives in `/Users/jerneker/repscripts/educator/study-pipeline` on the Mac and `/workspace/repscripts/educator/study-pipeline` on the box. Run the commands below from that folder.

| Command | Runs on | Purpose |
| --- | --- | --- |
| `./study-pipeline review-round` | Mac | Run Claude and Neon as independent reviewers, collect verdicts |
| `./study-pipeline mux` | both | Join rendered clips and add the narration, copying the video |
| `./study-pipeline check-specs` | both | Check a video against the charter specs |
| `./study-pipeline master-audio` | both | Loudness-master the audio, then check specs |
| `./study-pipeline speed` | both | Make the 1.5x cut to publish from `final.mp4`, mastered to spec |
| `./study-pipeline scale-chapters` | both | Fit the description's chapter times to the 1.5x cut |
| `./study-pipeline sync-to-box` | both | MD5 manifest (Mac), verification (box) |
| `./study-pipeline publish` | box | Upload to YouTube, playlists, log |
| `./study-pipeline state` | Mac | Daily quotas and project statuses |
| `./watcher.py` | Mac | Find new events and POST them to Educator |

**Exit codes:** `0` success, `1` error (including bad arguments), `2` a check failed (REVISE, spec violation, mismatch). `publish` also uses `42` for YouTube's upload limit.

## Starting a render folder

**Every new project (English, Spanish or long) starts from `templates/final.sh` in this repo. Never copy `final.sh`, `build.sh` or an ffmpeg mux command from an older project:** those re-encode the video, which is slow, saturates the CPU and changes Manim's output.

```bash
cp /Users/jerneker/repscripts/educator/study-pipeline/templates/final.sh $P/p2c1/final.sh
```

Edit only the project settings at the top:

| Setting | Meaning |
| --- | --- |
| `SCENE_FILE` | The Manim file, e.g. `scene.py` |
| `SCENES` | One scene, `(Tobacco)`, or several in playing order, `(Beat1 Beat2 Beat3)` |
| `NARRATION` | The narration file, relative to the render folder |

| Command | Does |
| --- | --- |
| `./final.sh` | Renders each scene in turn, muxes to `render.mp4`, prints stream and loudness details, makes contact sheets |
| `./final.sh mux` | The same without rendering |
| `./final.sh preview` | Renders at 5 fps for a layout check; makes contact sheets if there is a single scene |

- The template calls this repo's `study-pipeline` by absolute path, so changes here reach every project. It is for the Mac only.
- It waits up to 30 minutes for other manim or ffmpeg jobs, and runs heavy steps one at a time under `nice -n 10`.
- Contact sheets depend on the project's beat timing. Put a `sheets.sh VIDEO OUTDIR` next to `final.sh`; without it they are skipped.

## Full video recipe

Reviews, specs and state run on the Mac. `B` is the box folder, e.g. `/workspace/study_videos/2026-12-30_ai_maths_demo`.

1. **Script review.** Exit 0 means continue. On 2, fix the script and repeat with the next `--round`.
   ```bash
   ./study-pipeline review-round --project demo --stage script --round 1 --subject ai_maths \
     --script script.md --audio p1c1/narration.wav --whisper p1c1/whisper.txt --timing p1c1/timing.json
   ```
2. **Render, master, review the video.** `final.sh` comes from the [template](#starting-a-render-folder).
   ```bash
   P=~/.study-review/demo
   $P/p2c1/final.sh &&
   ./study-pipeline master-audio $P/p2c1/render.mp4 -o $P/final.mp4 &&
   ./study-pipeline review-round --project demo --stage video --round 1 --subject ai_maths \
     --video final.mp4 --script script.md --scene p2c1/scene.py --contact-sheets p2c1/contact_sheets
   ```
3. **Make the 1.5x cut.** Since 1 Jan 2027 every new video is produced and reviewed at 1x and published at 1.5x. Add `--long` for a long video. Write `DESCRIPTION.md` with 1x chapter times; skip `scale-chapters` if it has none.
   ```bash
   nice -n 10 ./study-pipeline speed $P/final.mp4 &&          # writes final_1.5.mp4
   ./study-pipeline scale-chapters $P/DESCRIPTION.md          # writes DESCRIPTION_1.5.md
   ```
4. **Prepare the sync.** Put `thumbnail.png` and `script.md` in the same folder first. Without chapters, list `DESCRIPTION.md` instead of `DESCRIPTION_1.5.md`.
   ```bash
   ./study-pipeline sync-to-box prepare --project demo --project-dir $P --box-dir $B \
     --files final_1.5.mp4 thumbnail.png DESCRIPTION_1.5.md script.md
   ```
   Make the printed CopyToBox copies.
5. **On the box: verify, then dry run.** Read the dry-run summary before going live.
   ```bash
   cd /workspace/repscripts/educator/study-pipeline && PY=/workspace/study_videos/venv/bin/python
   $PY study-pipeline sync-to-box verify --manifest $B/sync_manifest.json --box-dir $B &&
   $PY publish.py --project-dir $B --lang en --subject ai_maths --kind fundamental --privacy public --dry-run
   ```
6. **Publish:** the same `publish.py` command without `--dry-run`.
7. **Record it on the Mac.**
   ```bash
   ./study-pipeline state mark-synced --project demo &&
   ./study-pipeline state record --project demo --kind en_short --url <url>
   ```

After acting on a review, run `./watcher.py --mark-picked-up <round dir>` so the watcher does not announce it.

## Copying to the box

Copy these into `/workspace/repscripts/educator/study-pipeline/`, keeping the layout: `study-pipeline`, `publish.py`, `check_specs.py`, `master_audio.py` and the `pipeline/` folder. The three `.py` files are thin wrappers and do not work without `pipeline/`.

## review-round

```
--project ID --stage script|video --round N --subject KEY    required
--review-dir PATH      default ~/.study-review/<project>
--lang en|es           default en
--long                 long-video rules (8-10 minutes)
--script --video --audio --whisper --timing --contact-sheets --scene PATH
--context TEXT  --context-file PATH    notes for the reviewers
--reviewers claude,neon                default both
--timeout SECONDS      default 600, for each reviewer
--dry-run              print the prompts; run and write nothing
--json                 print summary.json instead of summary.md
```

- Artifact paths can be relative to the current folder or the review dir. A script round needs `--script`; a video round needs `--video`.
- Output goes to `review_p1cN/` (script) or `review_p2cN/` (video): `<reviewer>_prompt.txt`, `.md`, `.err`, `.done`, plus `summary.json` and `summary.md`.
- `summary.md`, which is also printed, contains both verdicts and both full reviews.
- `.done` holds the exit code. `124` is a timeout, `127` means the reviewer could not start.
- **Exit:** `0` all APPROVE; `2` at least one REVISE; `1` any error, timeout or unclear verdict.
- A round that ended in an error can be run again. A round with finished reviews is never overwritten.
- From round 2, the previous cycle's reviews are listed for the reviewers automatically.

Reviewers run with exactly these commands, without any permission-skipping flag:

```
claude -p "<prompt>" --model claude-opus-5-6
~/.local/bin/agy --model gemini-4-neon-high -p "<prompt>"
```

## mux

```
./study-pipeline mux VIDEO [VIDEO ...] --audio NARRATION -o OUTPUT.mp4 [--json]
```

Joins the clips in the order given and adds the narration. `final.sh` calls it; to run it by hand, put `nice -n 10` in front.

- **Video:** copied (`-c:v copy`) if every clip is H.264, yuv420p, 1280x720 and 29.97-30.03 fps on average. Several clips must also have the same H.264 parameters and time base, which clips from the same Manim setup do.
- **Fallback:** if any check fails, all clips are re-encoded with `libx264 -preset medium -crf 16 -pix_fmt yuv420p -r 30`. They are converted to 30 fps and scaled to 1280x720, with black bars if the shape differs. A `WARNING` on stderr names the failed checks. Fix the render settings when you see it.
- **Audio:** AAC-LC, 192k, 48 kHz, mono, with no gain or limiting. `master-audio` sets the loudness later.
- **Length:** nothing is trimmed. If the narration and the video differ in length, the output keeps both lengths.
- **Safety:** the output may not be one of the inputs. The new file replaces an earlier one only after its video format, duration, faststart and (when copying) frame count have been checked.

Exit `0` muxed, by copy or fallback; `1` error, and any earlier output is unchanged. `--json` reports `video` (`copy` or `re-encode`) and `failed_checks`.

## check-specs

```
./study-pipeline check-specs FILE [--speed N] [--long] [--max-duration SEC] [--json] [--json-out PATH]
```

| Property | Required |
| --- | --- |
| Video | 1280x720 or 2560x1440, 29.97-30.03 or 59.94-60.03 fps, H.264, yuv420p, `moov` before `mdat` |
| Duration of the 1x cut | under 180 s; with `--long`, 360-720 s |
| Audio | AAC-LC, 48 kHz, mono |
| Loudness | -14.5 to -13.5 LUFS, true peak at most -1.0 dBFS |

`--speed` is the speed of the file being checked, default 1. Its duration is multiplied by that speed before the limits apply, so `--speed 1.5 --long` accepts a file of 240-480 s. Sped-up files may be two frames over a limit, for rounding. A file whose speed mark (see [speed](#speed)) differs from `--speed` fails.

`--max-duration` replaces the upper limit, also measured at 1x. Exit `0` pass, `2` violation, `1` error.

## master-audio

```
./study-pipeline master-audio INPUT -o OUTPUT [--true-peak-target DB] [--long] [--max-duration SEC] [--json]
```

Two-pass loudnorm (`I=-14:TP=-1.5:LRA=11`) to AAC-LC 48 kHz mono 128k. The video stream is copied; if it misses the video spec, it is re-encoded with the same warning and settings as in [mux](#mux). Audio-only input works too, and then only the audio checks run. Exit `0` mastered and passed, `2` mastered but the spec check failed, `1` error.

The -1.5 target leaves 0.5 dB of room under the -1.0 dBFS limit, because AAC encoding can raise peaks. `--true-peak-target` changes the target, not the limit that is checked.

Very peaky audio can still end up above -1.0 dBFS after AAC encoding, or below the loudness range. That gives exit `2`. Compress or limit the narration first, then master again.

## speed

```
./study-pipeline speed INPUT [-o OUTPUT] [--speed N] [--long] [--max-duration SEC] [--json]
```

Makes the cut to publish from the approved 1x cut. Default speed 1.5 (above 1, up to 2); default output `<name>_<speed>.mp4` next to the input, so `final.mp4` gives `final_1.5.mp4`.

- **Video:** 30 fps, H.264 (`-preset medium -crf 18`), yuv420p, faststart. **Audio:** same pitch, AAC-LC 48 kHz mono 128k.
- **Loudness:** gain plus a limiter, adjusted and repeated until `check-specs` passes, at most 8 times. The video is encoded only once.
- **Speed mark:** the file's `comment` tag is set to e.g. `speed=1.5`. `publish` needs it to tell a sped-up cut from a 1x cut.
- **Safety:** the input is never overwritten, and a file that is already sped up is refused. The output appears only after it passes every check; otherwise an earlier output stays as it was.

Exit `0` written and passed; `2` the 1x cut has the wrong length, is already sped up, or the specs could not be met; `1` other error.

## scale-chapters

```
./study-pipeline scale-chapters DESCRIPTION.md [-o OUTPUT] [--speed N]
```

Divides the chapter times by the speed, rounding down to whole seconds, and writes `DESCRIPTION_1.5.md`. Only times at the start of a line count (`1:30 Title`, `- 1:30 Title`, `(1:30) Title`); times inside the text and in the title stay as they are. It warns if a chapter gets shorter than 10 s, because YouTube then shows no chapters.

The first line of the result is `<!-- chapters: 1.5x -->`. `publish` checks it and removes it. A file with that line is never scaled again (exit `2`). Exit `2` also means there were no chapter times.

## sync-to-box

```
./study-pipeline sync-to-box prepare --project-dir DIR --box-dir DIR [--project ID] [--files NAME ...]
./study-pipeline sync-to-box verify --manifest FILE --box-dir DIR [--json]
```

`prepare` needs `final.mp4`, `thumbnail.png`, `DESCRIPTION.md` and `script.md` unless `--files` is given. It writes `sync_manifest.json`, then prints the copy pairs and the box command. Exit `2` means a file is missing or does not match.

## publish

```
--project-dir DIR      finds final_1.5.mp4, thumbnail.png, DESCRIPTION_1.5.md (else DESCRIPTION.md)
--speed N              speed of the cut to publish; default 1.5. --speed 1 publishes final.mp4
--file --thumbnail --description-file PATH    explicit files instead
--title TEXT           overrides the title in DESCRIPTION.md
--lang en|es           required; selects the channel
--subject KEY[,KEY]    required; English or Spanish keys. One upload, added to each playlist
--kind fundamental|trending    sets the place in the playlist; default end
--privacy public|private|unlisted    default private
--position N           0-based playlist position; overrides --kind
--position KEY=N[,KEY=N]    the same with several playlists; those not named follow --kind
--tags a,b  --log-note TEXT
--long                 use the long-video duration limits in the spec check
--skip-spec-check      the speed of the file and chapter times is still checked
--dry-run              check everything, including the live channel; change nothing
--offline-dry-run      the same without the YouTube API
--json                 print JSON only
```

| English key | Spanish key |
| --- | --- |
| `electronics` | `electronica` |
| `biology` | `biologia` |
| `statistics` | `estadistica` |
| `ai_maths` | `matematicas_de_la_ia` |
| `future_history` | `historias_del_futuro` |
| `law_policy` | none; `--lang es` stops before uploading |
| `physics` | none |
| `computing` | none |

Playlist IDs come from `playlists.json`. All requested playlists and positions are checked before uploading.

**Order.** A subject playlist has fundamentals in learning order, then a block of trending and applied videos.

- `--kind fundamental` inserts just before the block. To place it earlier in the learning order, give `--position`.
- `--kind trending` appends. So does leaving out `--kind`, but then a playlist without a block does not get one.
- `future_history` is a storytelling series: it always appends unless `--position` is given.
- The block starts at the title in the playlist's optional `trending_from` field in `playlists.json`. `publish` sets it when a trending video opens a block. Until then, `TRENDING_FROM` in `pipeline/publish.py` gives the start for the playlists that had a block on 1 Jan 2027. If you rename or remove that first video, update `trending_from`; otherwise `--kind fundamental` stops with exit `2`.

**Speed.** The file's speed mark must match `--speed`; a file without a mark counts as 1x. So a 1x cut is only published with `--speed 1`, and a 1.5x cut made by hand must be made again with [speed](#speed). Chapter times must match too. If they were scaled by hand, add `<!-- chapters: 1.5x -->` as the first line.

`DESCRIPTION.md`: the first non-empty line is the title, then a blank line, then the description. The thumbnail must be a PNG or JPEG.

Live order: playlist, speed and spec checks, channel check, upload, thumbnail, each playlist and `playlists.json`, log entry.

**Exit:** `0` success; `42` `uploadLimitExceeded` (nothing else changed); `2` validation, spec or channel failure; `1` other error.

If the output has a `video_id` and `failed_steps`, **the video is already uploaded**. Fix those steps by hand. Running `publish` again would upload a duplicate.

## state

```
./study-pipeline state show [--date YYYY-MM-DD] [--json]
./study-pipeline state record --project ID [--kind en_short|es_short|en_long] [--status TEXT]
                              [--date YYYY-MM-DD] [--url URL] [--video-id ID]
./study-pipeline state mark-synced --project ID
./study-pipeline state reset [--date YYYY-MM-DD]
```

Stored in `~/.study-pipeline/state.json`. Daily targets by Prague date: 5 `en_short`, 2 `es_short`, 1 `en_long`. The default status, `published`, counts towards the quota once per project per day and needs a kind. `reset` clears one day's counts and keeps the projects.

## Watcher

```
./watcher.py                        check once; POST only if there is something new
./watcher.py --dry-run              print the payload; send nothing, remember nothing
./watcher.py --mark-picked-up DIR   mark a review round as handled
./watcher.py --seed                 mark everything current as handled; send nothing
./watcher.py --test-post            send one signed test event, print the HTTP status
```

Use one option at a time.

| Event | When |
| --- | --- |
| `review_complete` | A `review_p*c*` folder has `summary.json` or both `.done` files, and no `.picked_up` |
| `stalled` | A started review or a `p2c*` render is unfinished, with no file changes for the stall time |
| `video_ready` | A recent `final.mp4` has no `.synced` file next to it and its current version was not marked by `mark-synced` or `--seed` |
| `quota_open` | It is 12:00 or later in Prague and there was no production activity that day; sent at most once per Prague date |

- Projects can be one or two levels deep (`demo` or `batch/demo`). For `mark-synced`, use the project name shown in the event, or any folder name in it. It records the size and mtime of the project's current `final.mp4` files, so run it after the final render. Only that version stays silent; a re-render is announced.
- A render counts as finished when it has `RENDER_NOTES.md`, `producer.done`, `../producer_<dir>.done`, or an `.mp4` in the folder or its `output/`.
- For `quota_open`, activity means any of: a file under `~/.study-review` or `~/.study-videos-local` modified that day, a running study-video process, or a project recorded in `state.json` that day. Being below the daily targets does not trigger it.
- Sent events are remembered in `watcher_seen.json`. If a POST fails (any status other than 2xx), they are sent again next time.
- `--seed` adds every event that would be reported now to `watcher_seen.json`, and records the size and mtime of every existing `final.mp4` under `handled_videos` in `state.json`. It writes nothing in the review or render folders. A later re-render of a seeded `final.mp4` is announced.
- `--test-post` does not change `watcher_seen.json`. It exits `1` if the status is not 2xx.
- Exit `0` for sent or nothing new, `1` for an error such as a missing URL or signing key.

### wake.env

`~/.study-pipeline/wake.env` is created on the first run, readable only by you.

| Variable | Default | Meaning |
| --- | --- | --- |
| `EDU_WAKE_URL` | empty | Webhook URL; required before anything can be sent |
| `EDU_WAKE_SECRET_FILE` | `~/.study-pipeline/wake_secret` | File holding the signing key; required before anything can be sent |
| `EDU_WATCHER_STALL_MINUTES` | 45 | Idle time before something counts as stalled |
| `EDU_WATCHER_LOOKBACK_HOURS` | 48 | Ignore anything older |

### Signing

Every POST has this header:

```
X-Edu-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">
```

The key is the text in `EDU_WAKE_SECRET_FILE` without leading or trailing whitespace, used as UTF-8 bytes. It is not decoded, even if it looks like hex. The file is read at each send. If it is missing or empty, the watcher reports an error and sends nothing. The receiver must check the signature against the raw body, before parsing the JSON.

### Webhook payload

JSON Schema:

```json
{
  "type": "object",
  "required": ["source", "version", "events", "status"],
  "properties": {
    "source": {"const": "study-pipeline-watcher"},
    "version": {"const": 1},
    "generated_at": {"type": "string", "format": "date-time", "description": "all except --test-post"},
    "events": {
      "type": "array",
      "minItems": 1,
      "items": {
        "type": "object",
        "required": ["type", "key"],
        "properties": {
          "type": {"enum": ["review_complete", "stalled", "video_ready", "quota_open", "test"]},
          "key": {"type": "string", "description": "unique event ID"},
          "project": {"type": "string", "description": "all except quota_open and test"},
          "dir": {"type": "string", "description": "review_complete, stalled"},
          "stage": {"enum": ["script", "video"], "description": "reviews"},
          "round": {"type": "integer", "description": "reviews"},
          "verdicts": {
            "type": "object",
            "description": "review_complete: reviewer -> verdict",
            "additionalProperties": {"enum": ["APPROVE", "REVISE", "ERROR", null]}
          },
          "kind": {"enum": ["review", "render"], "description": "stalled"},
          "waiting_for": {"type": "array", "items": {"type": "string"}, "description": "stalled reviews"},
          "idle_minutes": {"type": "integer", "description": "stalled"},
          "file": {"type": "string", "description": "video_ready"},
          "bytes": {"type": "integer", "description": "video_ready"},
          "date": {"type": "string", "description": "quota_open"},
          "remaining": {"type": "object", "description": "quota_open: kind -> videos left"},
          "note": {"type": "string", "description": "test"}
        }
      }
    },
    "status": {
      "type": "object",
      "properties": {
        "date": {"type": "string"},
        "quota": {"type": "object", "description": "kind -> {done, target, remaining}"},
        "running": {
          "type": "array",
          "description": "study-video processes: {pid, elapsed, program, kind}",
          "items": {"type": "object"}
        }
      }
    }
  }
}
```

### Schedule (launchd)

The job runs every 30 minutes from 08:00 to 22:30, Mac local time. `./install-watcher.sh` installs it **disabled** and never starts it, even if the source plist is not marked Disabled.

Before enabling it, set `EDU_WAKE_URL` and the signing key file, then:

1. Run `./watcher.py --seed`, so that old work is not announced.
2. Run `./watcher.py --dry-run`. It should print `no new events`.
3. Run `./watcher.py --test-post`. It should print a 2xx status.

Enable it:

```bash
L=com.jerneker.study-pipeline-watcher
launchctl enable gui/$(id -u)/$L
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$L.plist
```

Disable it:

```bash
launchctl bootout gui/$(id -u)/$L
launchctl disable gui/$(id -u)/$L
```

The log is `~/.study-pipeline/watcher.log`.

## Tests

```bash
cd /Users/jerneker/repscripts
python3 -m unittest discover -s educator/study-pipeline/tests -v
```

The tests use temporary folders, stand-in reviewers and a mock YouTube client. They contact no outside service. The mux, mastering and speed tests run ffmpeg on short generated clips, and are skipped if it is missing. Do not run them during a render.
