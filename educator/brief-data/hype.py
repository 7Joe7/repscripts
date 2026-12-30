"""Hype signals: Wikipedia pageviews, YouTube velocity and (optional) Google Trends."""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from youtube import batches, describe, parse_time, to_int

USER_AGENT = "repscripts-brief-data/1.0 (daily topic pageview check; Python urllib)"
WIKI_API = "https://en.wikipedia.org/w/api.php"
PAGEVIEWS = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
             "en.wikipedia/all-access/user/{article}/daily/{start}/{end}")
HTTP_TIMEOUT = 15
REQUEST_GAP = 0.5       # seconds between requests; Wikimedia answers bursts with 429
MAX_BACKOFF = 120       # total seconds one run may spend waiting to retry
backoff_left = MAX_BACKOFF

RECENT_DAYS = 7
WINDOW_DAYS = 30        # the baseline is days 8-30, i.e. 23 days
SPIKE_FACTOR = 3        # spike: best of the last 3 days >= 3x the baseline daily average
MAX_LAG_DAYS = 3        # how far behind yesterday the newest Wikimedia data may be
MIN_RECENT, MIN_BASELINE = 5, 15  # days that must have data in each window

SMALL_CHANNEL_SUBS = 10_000
BREAKOUT_VIEWS = 10_000
TOP_VIDEOS = 5
VELOCITY_NOTE = "no numeric threshold in hype-scoring.md"


def http_get_json(url):
    """GET with pacing. Waits out rate limits and server errors, within MAX_BACKOFF per run."""
    global backoff_left
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    wait = 5
    while True:
        time.sleep(REQUEST_GAP)
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            asked = e.headers.get("Retry-After", "")
            wait = max(wait, int(asked) if asked.isdigit() else 0)
            if (e.code != 429 and e.code < 500) or wait > backoff_left:
                raise
        backoff_left -= wait
        time.sleep(wait)
        wait *= 2


# --- Wikipedia --------------------------------------------------------------

SENTENCE_STARTS = set("a an the how why what when who is are can could would do does did".split())


# Known topics the search gets wrong, by lower-case label or query. --wiki and --wiki-map win.
DEFAULT_WIKI = {
    "ces 2027": "Consumer Electronics Show",
    "honeypots": "Honeypot (computing)",
    "how do you catch a falling skyscraper?": "SpaceX Starship",
    "mean/median & variance": "Median",
    "motor holding current": "Electric motor",
    "starship booster and ship catch": "SpaceX Starship",
    "starship launch from florida": "SpaceX Starship",
    "why doing nothing can exhaust a robot": "Electric motor",
}
JOIN_RE = re.compile(r"\s+(?:vs\.?|versus|and|&)\s+|/", re.IGNORECASE)
MINOR_WORDS = SENTENCE_STARTS | set("of on in at to for and or vs versus with from by".split())


def sides(text):
    """The parts of 'A vs B', 'A and B' or 'A/B'; a single part for anything else."""
    return [p.strip() for p in JOIN_RE.split(text) if p.strip()]


def wiki_candidates(query, label):
    """Titles to try, best first: opensearch matches prefixes, so long queries often miss."""
    if len(sides(query)) > 1:
        return [query]  # anything shorter would cover only one side
    acronym_source = query if len(sides(label)) > 1 else f"{query} {label}"
    candidates = [query, *re.findall(r"\b[A-Z]{3,}\b", acronym_source)]
    words = query.split()
    if words[0].lower() not in SENTENCE_STARTS:
        for n in range(len(words) - 1, 0, -1):
            if n > 1 or words[0][0].isupper():  # a lone ordinary word is too vague
                candidates.append(" ".join(words[:n]))
    return list(dict.fromkeys(candidates))[:8]


def title_fits(title, candidate):
    """Whether the title shares a word with every side of the candidate, or spells out its acronym.

    Redirects can lead to loose synonyms: "Mean" resolves to "Average".
    """
    def words(text):
        return [w for w in re.findall(r"\w+", text.lower()) if w not in MINOR_WORDS]

    in_title = words(title)
    accepted = {w.rstrip("s") for w in in_title} | {"".join(w[0] for w in in_title).rstrip("s")}
    return all(any(w.rstrip("s") in accepted for w in words(side)) for side in sides(candidate))


def is_disambiguation(title):
    """Many of these pages have no '(disambiguation)' in the title, e.g. 'CES'."""
    params = urllib.parse.urlencode({"action": "query", "prop": "pageprops", "titles": title,
                                     "ppprop": "disambiguation", "format": "json", "formatversion": 2})
    page = http_get_json(f"{WIKI_API}?{params}")["query"]["pages"][0]
    return "disambiguation" in page.get("pageprops", {})


def resolve_article(query, label):
    """Return (article title, candidate that matched), or (None, None)."""
    for candidate in wiki_candidates(query, label):
        # The default profile forgives typos: "CPU vs GPU" then finds "Zero-player game".
        params = urllib.parse.urlencode({"action": "opensearch", "search": candidate, "limit": 1,
                                         "namespace": 0, "redirects": "resolve", "format": "json",
                                         "profile": "strict"})
        titles = http_get_json(f"{WIKI_API}?{params}")[1]
        # Only the best match counts; the ones after it merely start with the same letters.
        if titles and title_fits(titles[0], candidate) and not is_disambiguation(titles[0]):
            return titles[0], candidate
    return None, None


def fetch_pageviews(article, start, end):
    url = PAGEVIEWS.format(article=urllib.parse.quote(article.replace(" ", "_"), safe=""),
                           start=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"))
    return {dt.datetime.strptime(item["timestamp"][:8], "%Y%m%d").date(): item["views"]
            for item in http_get_json(url)["items"]}


def score_pageviews(daily, yesterday):
    """Score daily views 0-2. Day 1 is the newest day with data. Raises if data is too thin."""
    days = [d for d in daily if d <= yesterday]
    newest = max(days, default=None)
    if newest is None or (yesterday - newest).days > MAX_LAG_DAYS:
        raise ValueError(f"no recent pageview data (newest day: {newest})")

    def window(first, last):
        wanted = (newest - dt.timedelta(days=n - 1) for n in range(first, last + 1))
        return [daily[d] for d in wanted if d in daily]

    recent, baseline = window(1, RECENT_DAYS), window(RECENT_DAYS + 1, WINDOW_DAYS)
    if len(recent) < MIN_RECENT or len(baseline) < MIN_BASELINE:
        raise ValueError(f"too few days with data: {len(recent)} of 7 recent, "
                         f"{len(baseline)} of 23 baseline")
    recent_avg, base_avg = sum(recent) / len(recent), sum(baseline) / len(baseline)
    if base_avg == 0:
        raise ValueError("baseline is zero views")
    ratio, peak = recent_avg / base_avg, max(window(1, 3))
    spike = peak >= SPIKE_FACTOR * base_avg
    score = 2 if ratio > 3 or spike else 1 if ratio >= 1.3 else 0
    return {"status": "ok", "score": score, "ratio": round(ratio, 3), "spike": spike,
            "recent_daily_avg": round(recent_avg, 1), "baseline_daily_avg": round(base_avg, 1),
            "peak_last_3_days": peak, "data_through": newest.isoformat(),
            "days_with_data": {"recent": len(recent), "baseline": len(baseline)}}


def wikipedia_signal(topic, wiki_map, yesterday):
    names = (topic["label"].lower(), topic["query"].lower())
    article = matched = None
    for source, mapping in (("given", wiki_map), ("default map", DEFAULT_WIKI)):
        if not article:
            article = mapping.get(names[0]) or mapping.get(names[1])
            matched = source if article else None
    try:
        if not article:
            article, matched = resolve_article(topic["query"], topic["label"])
        if not article:
            raise ValueError("no fitting Wikipedia article found; pass one with --wiki")
        # Reach back far enough for a full 30-day window even if the data lags.
        start = yesterday - dt.timedelta(days=WINDOW_DAYS - 1 + MAX_LAG_DAYS)
        result = score_pageviews(fetch_pageviews(article, start, yesterday), yesterday)
    except Exception as e:
        result = {"status": "unavailable", "score": None, "error": describe(e)}
    return {**result, "article": article, "matched_on": matched}


# --- YouTube velocity -------------------------------------------------------

def velocity_signal(yt, quota, query, since, now):
    found = quota.run("search.list", yt.search().list(
        part="id", q=query, type="video", order="viewCount", maxResults=50,
        publishedAfter=since.strftime("%Y-%m-%dT%H:%M:%SZ")))
    ids = [i["id"]["videoId"] for i in found.get("items", []) if i["id"].get("videoId")]
    videos = []
    for batch in batches(ids):
        videos += quota.run("videos.list", yt.videos().list(
            part="snippet,statistics", id=",".join(batch))).get("items", [])
    channels = {}
    for batch in batches(sorted({v["snippet"]["channelId"] for v in videos})):
        for ch in quota.run("channels.list", yt.channels().list(
                part="statistics", id=",".join(batch), maxResults=50)).get("items", []):
            channels[ch["id"]] = ch.get("statistics", {})

    rows = []
    for v in videos:
        views = to_int(v.get("statistics", {}).get("viewCount"))
        if views is None:
            continue
        # Under an hour old counts as one hour, so a new upload is not extrapolated.
        age = max(1.0, (now - parse_time(v["snippet"]["publishedAt"])).total_seconds() / 3600)
        stats = channels.get(v["snippet"]["channelId"], {})
        hidden = bool(stats.get("hiddenSubscriberCount"))
        subs = None if hidden else to_int(stats.get("subscriberCount"))
        rows.append({"video_id": v["id"], "title": v["snippet"]["title"],
                     "channel": v["snippet"].get("channelTitle"),
                     "published_at": v["snippet"]["publishedAt"], "views": views,
                     "age_hours": round(age, 1), "views_per_hour": round(views / age, 1),
                     "subscribers": subs,
                     "subscribers_note": "hidden" if hidden else "unavailable" if subs is None else None})
    rows.sort(key=lambda r: r["views_per_hour"], reverse=True)
    big = [r for r in rows if r["views"] >= BREAKOUT_VIEWS]
    return {"status": "ok", "videos_checked": len(rows), "top_videos": rows[:TOP_VIDEOS],
            "small_channel_breakouts": [r for r in big if r["subscribers"] is not None
                                        and r["subscribers"] < SMALL_CHANNEL_SUBS],
            "breakout_unknown_subscribers": [r for r in big if r["subscribers"] is None]}


# --- Google Trends ----------------------------------------------------------

def trends_signal(query):
    """Raw direction numbers from pytrends, if it happens to be installed. Raises on failure."""
    from pytrends.request import TrendReq
    client = TrendReq(hl="en-US", tz=0, timeout=(5, 15))
    client.build_payload([query], timeframe="now 7-d")
    values = [int(v) for v in client.interest_over_time()[query]]
    half = len(values) // 2
    if not half:
        raise ValueError("no Trends data")
    return {"status": "ok", "first_half_avg": round(sum(values[:half]) / half, 1),
            "second_half_avg": round(sum(values[half:]) / (len(values) - half), 1),
            "latest": values[-1]}


# --- all topics -------------------------------------------------------------

def gather(topics, *, wiki_map, report_date, since, now, yt, yt_missing, quota, max_youtube, errors):
    """Fill in every signal. `yt` is None when YouTube is off; `yt_missing` then says why."""
    # Parked topics only get a YouTube search if the others leave room under the cap.
    order = sorted(range(len(topics)), key=lambda i: topics[i]["parked"])
    searched = set(order[:max_youtube])
    yesterday = report_date - dt.timedelta(days=1)
    trends_error = quota_error = None
    results = []
    for i, topic in enumerate(topics):
        source = f"hype:{topic['label']}"
        wiki = wikipedia_signal(topic, wiki_map, yesterday)
        if wiki["status"] != "ok":
            errors.append({"source": f"{source}:wikipedia", "error": wiki["error"]})

        if yt is None:
            velocity = {"status": yt_missing}
        elif i not in searched:
            velocity = {"status": "skipped: quota cap"}
        elif quota_error:
            velocity = {"status": "unavailable", "error": quota_error}
        else:
            try:
                velocity = velocity_signal(yt, quota, topic["query"], since, now)
            except Exception as e:
                velocity = {"status": "unavailable", "error": describe(e)}
                errors.append({"source": f"{source}:youtube", "error": velocity["error"]})
                if "quotaExceeded" in str(e):
                    quota_error = velocity["error"]  # every later search would fail too

        if trends_error is None:
            try:
                trends = trends_signal(topic["query"])
            except Exception as e:
                trends_error = describe(e)
                if not isinstance(e, ImportError):  # not installed is the normal case
                    errors.append({"source": "hype:google_trends", "error": trends_error})
        if trends_error is not None:
            trends = {"status": "unavailable", "error": trends_error}

        results.append({**topic, "wikipedia": wiki, "youtube_velocity": velocity,
                        "youtube_velocity_score": None, "youtube_velocity_note": VELOCITY_NOTE,
                        "google_trends": trends,
                        "x_volume": {"status": "unavailable",
                                     "error": "no free reliable unauthenticated API"},
                        "gap_score": None, "gap_note": "left for the model"})
    return results
