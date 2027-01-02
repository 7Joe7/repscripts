# metrics: hourly social, YouTube and website metrics on smurf

A dependency-free Python collector (stdlib only, Python 3.10+; smurf has 3.14) that a systemd **user**
timer runs every hour. It keeps `~/metrics/latest.json`, a small history database and a live dashboard
fresh, and `metrics-summary` turns the latest snapshot into text for the 07:00 morning brief. The
dashboard has a second view, Projects, fed by `board-sync` from the private board repository.

No secrets live in this repo. The collector never prints tokens or keys and scrubs them from every error.

| File | Installed as | Purpose |
|---|---|---|
| `metrics_collect.py` | `~/bin/metrics-collect` | the collector |
| `metrics_summary.py` | `~/bin/metrics-summary` | compact text (or `--json`) summary of `latest.json` |
| `metrics-dashboard-serve` | `~/bin/metrics-dashboard-serve` | static server for the dashboard, home network only (`192.168.0.15:8090` and `127.0.0.1:8090`) |
| `board_sync.py` | `~/bin/board-sync` | pulls `~/board` and copies the board data into the dashboard directory |
| `systemd/*.service`, `systemd/*.timer` | `~/.config/systemd/user/` | hourly collector timer, 5-minute board sync timer, dashboard server |
| `config.example.json` | `~/.config/metrics/config.json` (optional) | non-secret configuration |

## Install on smurf

```sh
install -m 755 metrics_collect.py ~/bin/metrics-collect
install -m 755 metrics_summary.py ~/bin/metrics-summary
install -m 755 metrics-dashboard-serve ~/bin/metrics-dashboard-serve
install -m 755 board_sync.py ~/bin/board-sync

mkdir -p ~/.config/metrics && chmod 700 ~/.config/metrics
cp config.example.json ~/.config/metrics/config.json      # optional: the built-in defaults are identical
# secrets, created by hand, never in the repo:
#   ~/.config/metrics/meta.json          (chmod 600)
#   ~/.config/metrics/youtube_api_key    (chmod 600, optional)

mkdir -p ~/.config/systemd/user
cp systemd/*.service systemd/*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now metrics-collect.timer board-sync.timer metrics-dashboard.service
loginctl enable-linger "$USER"        # once, so user timers run without a login session

systemctl --user start metrics-collect.service && journalctl --user -u metrics-collect.service -n 20
```

The timer fires at minute 5 of every hour (up to 2 min random delay, `Persistent=true`). The service is a
oneshot with a 10 min timeout; the collector itself stops starting HTTP requests after 8 min. Each
brand and YouTube gets an equal share of the time that is left when it starts, so one slow source
cannot use up the time of the ones after it. A brand whose token is rejected or rate limited
(#190, #4, #17, #32, #613) stops asking after that one answer.

## Configuration and secrets

`~/.config/metrics/config.json` (or `--config PATH` / `METRICS_CONFIG`) is optional. Missing file means the
built-in defaults, which equal `config.example.json`. Each top-level section (`meta`, `youtube`,
`websites`) is overridden key by key, so a file may hold only what differs.

`~/.config/metrics/meta.json` (chmod 600) holds the never-expiring **page** tokens:

```json
{"pages": {"sealedbox":   {"page_id": "...", "ig_id": "...", "access_token": "..."},
           "dailylethal": {"page_id": "...", "ig_id": "...", "access_token": "..."}}}
```

The keys under `pages` must match `meta.brands[].key` in the config. A brand without an entry is reported
as an error for that brand only. If the file is readable by other users the dashboard shows a note.

`~/.config/metrics/youtube_api_key` (chmod 600) holds a YouTube Data API key. If the file is missing,
YouTube is shown as "disabled (no API key)", which is a note and not an error. The key is sent in the
`X-Goog-Api-Key` header, never in the URL. This collector does not use the Educator bot's OAuth tokens.

## Outputs (`~/metrics/`)

| Path | Content |
|---|---|
| `latest.json` | the full snapshot of the last run (see below) |
| `history.sqlite` | `runs` (one row of key counters per run), `comments` (every comment seen, with `first_seen`), `state` (cached YouTube channel ids); rows older than 90 days are pruned |
| `www/index.html` | the dashboard page (inline CSS and JavaScript, no external resources) with the last run rendered into it |
| `www/latest.json` | a copy of `latest.json`, polled by the open dashboard page |
| `www/board.json`, `www/board-readme.md` | written by `board-sync`, not by the collector |
| `.lock` | `flock` lock; an overlapping run prints a line and exits 0 without doing anything |

Files are written atomically (temp file + rename). New directories are created `700` and new files `600`,
because the outputs contain comment text. Existing files and directories keep whatever mode they have.
The dashboard server runs as the same user, so it can read them.

Exit code: `0` when the outputs were written, even if sources failed (their errors are in `latest.json`,
on the dashboard and in the journal); `1` when the outputs could not be written; `2` for an unreadable
config file.

### `latest.json`

- `generated_at`: `{utc, prague}`.
- `sources`: per source (`meta.<brand>`, `youtube`, `web.<site>`) a `status` (`ok`, `partial` = some data
  with errors, `error` = no data, `disabled`), `errors` and `notes`.
- `meta.<brand>`: `facebook` (followers, fans, `insights_day`, `posts`, `totals`, `comments_scanned`),
  `instagram` (username, followers, media_count, `insights_day`, `media`, `totals`, `comments_scanned`),
  `messages`.
- `youtube.channels[]`: subscribers, views, video_count, `videos[]`.
- `websites.<site>`: `windows.{last_hour,today,last_24h,last_7d}`, plus `export` for the analytics sites.
- A source with status `error` has **no entry** under `meta` or `websites` (`youtube` is then `null`) and
  no counters: the dashboard and `metrics-summary` say "no data" and show the error instead of zeros or
  dashes. A post or media list that was read successfully is data even when it is empty (0 posts).
- `comments`: the 300 most recently seen comments with `brand`, `network`, `author`, `text`,
  `created_time`, `first_seen`, `parent` (set for replies).
- `counters`: flat `{name: number}` of the key numbers, for example `meta.sealedbox.fb.followers`,
  `youtube.<channel id>.subscribers`, `web.sealedbox.last_24h.visitors`. This is what history stores.
- `deltas.previous` and `deltas.day`: `{at, values}` with the change of each counter against the previous
  run and against the run nearest to 24 h ago (within 2 h), or `null` when there is no such run.

## What the metrics mean

### Meta (Graph API v27.0)

- **Followers / page likes**: `followers_count` and `fan_count` of the page; `followers_count` of the IG account.
- **Posts and media**: everything published in the last 30 days (at most 10 pages of 50).
  The `(30 d)` totals sum over those posts, so a total can drop when an old post leaves the window.
- **Facebook post**: reactions, comments (all levels, `filter=stream`), shares, views (`post_media_view`,
  lifetime), reach (`post_total_media_view_unique`, lifetime), clicks (`post_clicks`). They are requested
  with `period=lifetime`.
  `shares` is `null` when Meta leaves the field out; that means unknown, not zero.
- **Facebook page insights** (`insights_day`): the latest daily value of `page_media_view`,
  `page_post_engagements`, `page_follows`, `page_views_total`, `page_video_views`.
- **Instagram media**: likes, comments, and the insights reach, views, shares, saved, total_interactions.
- **Instagram account insights** (`insights_day`): reach, views, profile_views, accounts_engaged,
  total_interactions for the default `period=day` window.
- **Comments**: every comment and reply id is stored with the time the collector first saw it, so "new
  comments since X" works. Until a brand and network has had its first complete comment scan, its
  comments are backfilled with their own creation time, so a fresh install does not report a month of
  old comments as new. A complete scan that finds no comments also ends the backfill, so the first
  comment on a quiet page counts as new. A failed comment request skips that post only; a permission,
  token or rate-limit error stops the comment requests of that network for the run.
- **Messages**: number of conversations, unread and total messages, when the token allows it.

### YouTube (Data API v3, API key, public data only)

Per channel: subscribers (or "hidden"), total views, video count, and the last 15 uploads with views,
likes, comments. `@dailylethal` is resolved to a channel id once (`channels.list?forHandle=`) and cached
in `history.sqlite`. Cost is about 7 quota units per run.

### Websites

**sealedbox.cz and zerooverhead.dev** come from the cookieless analytics export
`/var/lib/sealedbox-stats/stats.sqlite`. The collector first runs `sudo -n
/usr/local/sbin/sealedbox-stats-export` and then opens the copy read-only. It refuses any path under
`/var/lib/sealedbox/`. If the refresh fails the existing copy is used and a note says so; a copy older
than 2 h is flagged. Definitions match `sealedbox-stats-report`:

- visitors = distinct `visitor_hash` among `pageview` events (a 7-day figure therefore counts a returning
  visitor once per day, as in the report); pageviews = `pageview` events;
- referrers and top pages from pageviews (empty referrer = `direct`), top 10 each;
- 404s = `not_found` events, JS errors = `js_error` events;
- sealedbox funnel: `product_view` count, `add_to_cart` actions and units (`qty`, at least 1),
  `checkout_start`, orders = distinct `(ts, visitor_hash)` of `order_placed`, restock signups = per
  product the larger of `restock_alert` events and `stock_alerts` rows in the window, summed.

**dailylethal.com** comes from `/var/log/nginx/dailylethal/access.log` and its rotated files (`.1`,
`.N.gz`; group `adm`). Files last written before the 7-day window are skipped. A file that cannot be
read (including a damaged `.gz`) is an error for that file only; if no file could be read at all, the
site has no data for that run. Reported per window:
requests, page loads (GET, status 200, path without a file extension or ending `.html`/`.htm`, not under
`page_exclude_prefixes`), status counts, 401s (blocked by basic auth, pre-launch), 404s, top paths and
top 404 paths (query strings dropped).

**Windows**: `last_hour` is the last 60 minutes before the run (not the previous clock hour), `today` is
since 00:00 Europe/Prague, `last_24h` and `last_7d` are rolling.

## Known limitations

- **Impressions are gone.** `post_impressions*` and `page_impressions*` are rejected by v27.0 and IG
  `impressions` since v22; views and reach are used instead.
- **Several periods for one metric.** Meta can answer one metric with several entries, one per period
  (a post's reach comes as `lifetime` and as `day`). The entry of the requested period is used: `day`
  for page and account insights, `lifetime` for posts and media. If that period is missing, the longest
  one returned is used (lifetime, total_over_range, days_28, month, week, day; then any other), and of
  two entries with the same period the first.
- **Rejected insight metrics.** When Meta rejects a set of metrics (#100), each one is asked separately;
  an invalid one becomes a note ("... not available") and is skipped for that kind of object for the rest
  of the run. Some IG metrics do not apply to every media type, so for Instagram the kind is the
  product type plus the media type (for example "instagram feed image").
- **Visitor posts** (`/{page}/visitor_posts`) need a permission the tokens do not have (#200). The
  collector does not request them.
- **Messages** need `pages_messaging` (Facebook) and `instagram_manage_messages` (Instagram); neither is
  granted. The collector tries once per run and records "unavailable" with the reason as a note. The
  counts start working when the permission is added.
- **Pagination caps.** Lists stop after 10 pages (conversations after 3). Nothing warns when a cap is hit.
- **YouTube** shows public data only; subscriber counts are rounded by YouTube and may be hidden.
- **dailylethal.com has no visitors or referrers.** The log format is privacy-limited (no IP, referrer
  or user agent), so only request-level numbers exist. Timestamps are parsed with English month names.
- **A failed source has no numbers for that run**, so its deltas are missing for that run and the next.
- **Deltas on rolling windows** compare, for example, the last 24 h now with the last 24 h as of a day ago.

## metrics-summary

```sh
metrics-summary                       # new comments since yesterday 07:00 Europe/Prague
metrics-summary --since-hours 12
metrics-summary --since "2027-01-01 18:00"     # Europe/Prague unless a zone is given
metrics-summary --json
metrics-summary --file /path/to/latest.json    # default ~/metrics/latest.json, or METRICS_LATEST
```

Prints the last update time, per brand followers and 30-day engagement with the change against 24 h ago
in brackets, the top post, new comments, YouTube per channel, websites (today / 24 h / 7 d, the sealedbox
funnel) and all source errors and notes. It always exits 0: a missing or unreadable `latest.json` is
reported in the output, and data older than 2 h gets a `WARN` line.

## Dashboard

The dashboard is for the **home network only**: <http://192.168.0.15:8090/> from any device on the LAN
(phone, laptop), or `http://127.0.0.1:8090/` on smurf itself. It is not on the internet: it has no public
hostname, no tunnel route and no reverse proxy, and none may be added. **There is no login: anyone on the
home network can open it**, including the comment text and project notes it shows.

`metrics-dashboard.service` runs `metrics-dashboard-serve`, which serves `~/metrics/www` on smurf's LAN
address `192.168.0.15` and on `127.0.0.1`, port `8090` (`--bind ADDRESS`, `--port N`). It never listens
on all interfaces: `--bind 0.0.0.0` is refused. It sends `.json` as `application/json` and everything
with `Cache-Control: no-cache`.

If the LAN address cannot be bound when the service starts (the network is not up yet after boot), the
server keeps serving on `127.0.0.1` and retries the LAN bind every 30 s, logging one line when it fails
and one when it succeeds. This was chosen over exiting and letting systemd restart it because a user
unit cannot wait for `network-online.target`, systemd gives up after repeated quick failures
(`StartLimitBurst`), and the local address stays usable for checks in the meantime. Only when
`127.0.0.1:8090` itself cannot be bound does the server exit nonzero, and `Restart=on-failure` starts
it again after 5 s.

The firewall rule that lets the home network in (run once by Josef, with sudo):

```sh
sudo ufw allow from 192.168.0.0/24 to any port 8090 proto tcp comment 'metrics dashboard (LAN only)'
```

Check on smurf: `curl -sI http://127.0.0.1:8090/ | head -1` and `curl -sI http://192.168.0.15:8090/ | head -1`.

The page has two views, switched by the tabs or the URL hash:

- `#metrics` (default): everything the collector gathers.
- `#projects`: the project board.

It updates in place. Every 60 s it fetches `latest.json`, `board.json` (and `board-readme.md` when
there is no usable `board.json`) with relative URLs, so from whatever address the page was opened at,
and rebuilds both views; there is no page reload. The header shows the time of the last collector run in Europe/Prague and "updated X min ago",
recomputed every 5 s (amber once it is over 2 h). If a fetch fails, the last good render stays and a
"could not refresh (...)" line says what failed. A hidden tab does not poll; it refreshes at once when
it is shown again.

The collector still renders its last run into `index.html`. That copy is what you see without
JavaScript (no live updates, no Projects view) and until the first refresh has succeeded.

All data goes into the page as text (DOM text nodes, and `html.escape` in the server-rendered copy),
so comment text, paths, referrers and project text cannot inject markup. Only `https://` URLs become
links (to the posts, videos and board URLs in the data; they are only followed when clicked). The page
loads nothing from any other host: no external scripts, styles, fonts or images.

### Projects view

- `board.json` may be a list of projects or an object with a `projects` list. Per project the page
  shows the name (`title`, `name`, ...), `owner`, `status`, who it is waiting on (`waiting_on` or
  `waiting`; a name or a list), next steps (`next_steps` or `next`; a list or lines of text), the
  `updated` date and a `stale` flag. Projects are grouped by status, with a "Waiting on" list per
  person above them. Unknown fields are ignored; the board's `generated_at` is shown when present.
  The format is not final: adjust `drawProjects` in the inline script when it settles.
- Without a usable `board.json` the page renders `board-readme.md` with a small markdown renderer
  (headings, lists, tables, bold, code, links).
- With neither file: "board not synced yet".

### board-sync

`board-sync.timer` runs `~/bin/board-sync` every 5 minutes (`OnCalendar=*:0/5`, up to 30 s random delay,
`Persistent=true`):

1. If `~/board` is a git checkout: `git -C ~/board pull --ff-only` with `GIT_TERMINAL_PROMPT=0`, ssh in
   `BatchMode` and a 60 s timeout (`--timeout N`). It never resets or discards anything; if local
   changes block the fast-forward, the pull fails and the checkout stays as it is.
2. `~/board/board.json` is copied to `~/metrics/www/board.json` and `~/board/README.md` to
   `~/metrics/www/board-readme.md` (temp file + rename, only when the content changed, mode `600` unless
   the target already exists with another mode; the dashboard server runs as the same user, so it can
   read them). A `board.json` that is not valid JSON is not copied.
3. One log line, for example `board-sync: ok; board.json updated, board-readme.md unchanged`. Remote
   URLs in git errors have their credentials removed.

Exit code `0` when there was nothing to do (no `~/board`, or no files in it) or all went well; `1` when
the pull or a copy failed (what the checkout has is still copied). `--board DIR` and `--www DIR` change
the paths.

Getting the private repository `7Joe7/board` onto smurf (placeholder steps, to be done by Josef):

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/board_deploy -C "smurf board-sync"
# add ~/.ssh/board_deploy.pub as a read-only deploy key of 7Joe7/board on GitHub
git clone git@github.com:7Joe7/board.git ~/board
git -C ~/board config core.sshCommand "ssh -i ~/.ssh/board_deploy -o IdentitiesOnly=yes"
systemctl --user start board-sync.service && journalctl --user -u board-sync.service -n 5
```

`board-sync` keeps the checkout's `core.sshCommand` (or `GIT_SSH_COMMAND`) and only adds the no-prompt
options to it.

## Tests

```sh
python3 -m unittest discover -s tests
```

The tests use fake HTTP responses, temporary directories and local git repositories; they make no
network requests. `tests/test_review_fixes.py` has one class per finding of the first review. When
`node` is installed, the dashboard's inline script is syntax-checked and run against a small fake DOM
(`tests/dom_harness.js`); without `node` those tests are skipped.
