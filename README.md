# repscripts

Small deterministic scripts for recurring routines. No state or secrets live here; scripts read them from paths given as arguments or environment variables.

- `social-supporter/` — scripts used by Social Supporter's daily morning brief and evening report.
- `social-supporter/smurf/` — read-only site analytics summary and smurf health check, installed to `~/bin` on smurf.
- `social-supporter/social/` — Facebook/Instagram engagement snapshot.
- `social-supporter/metrics/` — hourly social, YouTube and website metrics collector, dashboard and summary for smurf ([README](social-supporter/metrics/README.md)).
- `social-supporter/reminders/` — morning reminder rotation and job-idea review.
- `educator/study-pipeline/` — study-video production commands and the free production watcher.
- `educator/brief-data/` — morning-brief data gathering (YouTube stats, comments, hype signals, upcoming events).
- `social-supporter/sealedbox/` — Najáda supplier stock/price check for the sealedbox shop ([README](social-supporter/sealedbox/README.md)).
