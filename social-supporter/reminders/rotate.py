#!/usr/bin/env python3
"""Morning reminder rotation and job-idea review.

Prints today's due reminders, the weekly social note (when dated today) and the job
tracks, then reschedules the reminders it printed. Safe to run twice on one day: the
second run says the reminders were already issued, does not list them again and
reschedules nothing. Never prints the
schedule itself.
"""
import argparse
import calendar
import json
import os
import random
import re
import sys
import tempfile
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

STORE = "/cursor/stores/store-a0f51740-bc20-4e22-a428-067bdc37935d/reminders"
ARES_URL = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty-rzp/07757859"
ARES_CHECK = "ares_rzp_velkoobchod"
ARES_NEEDLE = "Velkoobchod a maloobchod"
ARES_BLOCKER_HINT = re.compile(r"velkoobchod|maloobchod|\bares\b|\brzp\b|ržp|živnost|zivnost|trade licen[cs]e", re.IGNORECASE)
LOG_KEEP = 60
WEIGHTS = {"heavy": 2, "light": 1}
BODYPUMP_SKIP = "shower"


def load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_atomic(path, text):
    directory = os.path.dirname(os.path.abspath(path))
    handle, temp = tempfile.mkstemp(prefix=".rotate.", suffix=".tmp", dir=directory)
    try:
        os.chmod(temp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def is_oneoff(item):
    return bool(item.get("oneoff") or item.get("one_off"))


def next_monthly(today, day):
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return date(year, month, min(int(day), calendar.monthrange(year, month)[1]))


def pick_date(item_id, item, items, today, rng):
    """A least-loaded date in [today+min, today+max], counting the other items' next dates."""
    low, high = int(item.get("min", 1)), int(item.get("max", item.get("min", 1)))
    if high < low:
        high = low
    candidates = [(today + timedelta(days=offset)).isoformat() for offset in range(low, high + 1)]
    load = dict.fromkeys(candidates, 0)
    for other_id, other in items.items():
        if other_id != item_id and other.get("next") in load:
            load[other["next"]] += WEIGHTS.get(other.get("weight"), 1)
    lightest = min(load.values())
    return rng.choice([day for day in candidates if load[day] == lightest])


def rotate(state, today, bodypump, rng):
    """Reschedule today's due items in place. Returns the ids to print."""
    items = state["items"]
    today_iso = today.isoformat()
    due = [item_id for item_id, item in items.items() if str(item.get("next", "9999")) <= today_iso]
    shown = []
    for item_id in due:
        item = items[item_id]
        if bodypump and item_id == BODYPUMP_SKIP:
            item["next"] = (today + timedelta(days=1)).isoformat()
            continue
        shown.append(item_id)
        if is_oneoff(item):
            continue  # removed below, after every date has been picked
        if item.get("monthly_day"):
            item["next"] = next_monthly(today, item["monthly_day"]).isoformat()
        else:
            item["next"] = pick_date(item_id, item, items, today, rng)
    for item_id in shown:
        if is_oneoff(items[item_id]):
            del items[item_id]
    state.setdefault("log", []).append({"date": today_iso, "items": shown})
    state["log"] = state["log"][-LOG_KEEP:]
    state["last_run"] = today_iso
    return shown


def find_key(node, key):
    """Every value stored under `key` anywhere in a JSON document."""
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            yield from find_key(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from find_key(value, key)


def ares_has_trade():
    """True/False from the trade register, None when the check could not be completed."""
    try:
        request = urllib.request.Request(ARES_URL, headers={"Accept": "application/json", "User-Agent": "reminder-rotation"})
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    fields = list(find_key(data, "oboryCinnosti"))
    if not fields:
        return None
    return ARES_NEEDLE.lower() in json.dumps(fields, ensure_ascii=False).lower()


def check_names(auto_checks):
    if isinstance(auto_checks, dict):
        return list(auto_checks)
    if isinstance(auto_checks, list):
        return [(entry.get("id") or entry.get("check")) if isinstance(entry, dict) else entry for entry in auto_checks]
    return [auto_checks] if isinstance(auto_checks, str) else []


def drop_check(track):
    """Remove the ARES check and its blocker. Returns the removed blocker text, or None."""
    checks = track["auto_checks"]
    hint = None
    if isinstance(checks, dict):
        hint = checks.pop(ARES_CHECK, None)
    else:
        for entry in list(checks):
            if entry == ARES_CHECK or (isinstance(entry, dict) and ARES_CHECK in (entry.get("id"), entry.get("check"))):
                hint = entry.get("blocker") if isinstance(entry, dict) else None
                checks.remove(entry)
    if not checks:
        del track["auto_checks"]
    blockers = track.get("blockers") or []
    target = None
    if isinstance(hint, int) and not isinstance(hint, bool) and 0 <= hint < len(blockers):
        target = hint
    elif isinstance(hint, str) and hint in blockers:
        target = blockers.index(hint)
    else:
        matches = [index for index, text in enumerate(blockers) if ARES_BLOCKER_HINT.search(str(text))]
        target = matches[0] if len(matches) == 1 else None
    return blockers.pop(target) if target is not None else None


def review_jobs(path, today, dry_run):
    try:
        jobs = load_json(path)
    except FileNotFoundError:
        return [f"Job ideas: file not found ({path})"]
    except (OSError, ValueError) as error:
        return [f"Job ideas: cannot read {path} ({type(error).__name__})"]
    tracks = [track for track in jobs.get("tracks", []) if isinstance(track, dict)]
    flags = []
    pending = [track for track in tracks if ARES_CHECK in check_names(track.get("auto_checks"))]
    if pending:
        result = ares_has_trade()
        if result is None:
            flags.append("ARES trade-licence check could not be completed (request failed); nothing changed.")
        elif result:
            for track in pending:
                removed = drop_check(track)
                name = track.get("name") or track.get("id")
                if removed:
                    flags.append(f"ARES now lists \"{ARES_NEEDLE}\": blocker removed from {name}: {removed}")
                else:
                    flags.append(f"ARES now lists \"{ARES_NEEDLE}\" ({name}): check retired, but the matching blocker could not be identified; remove it by hand.")
            if dry_run:
                flags.append("(dry run: job ideas file not changed)")
            else:
                jobs["updated_at"] = today.isoformat()
                write_atomic(path, dump(jobs))
        else:
            flags.append(f"ARES does not list \"{ARES_NEEDLE}\" yet; blocker stays.")

    short = lambda text, limit=110: text if len(text) <= limit else text[: limit - 1] + "…"
    lines = ["Job tracks"]
    lines += [f"! {flag}" for flag in flags]
    by_status = lambda status: [track for track in tracks if str(track.get("status", "")).lower() == status]
    for track in by_status("active"):
        lines.append(f"- {track.get('name') or track.get('id')}")
        blockers = [str(text) for text in track.get("blockers") or []]
        if blockers:
            lines += [f"    blocker: {text}" for text in blockers]
        else:
            lines.append("    blockers: none")
        steps = track.get("next_steps") or []
        lines.append(f"    next: {steps[0]}" if steps else "    next: no next step recorded")
    for status in ("passive", "idea"):
        for track in by_status(status):
            steps = track.get("next_steps") or []
            lines.append(f"- ({status}) {track.get('name') or track.get('id')}" + (f": {short(str(steps[0]))}" if steps and status == "passive" else ""))
    known = {"active", "passive", "idea"}
    for track in tracks:
        if str(track.get("status", "")).lower() not in known:
            lines.append(f"- ({track.get('status') or 'no status'}) {track.get('name') or track.get('id')}")
    return lines


def weekly_social(path, today, dry_run):
    try:
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
    except OSError:
        return []
    first, _, rest = content.partition("\n")
    if first.strip().lstrip("# ").strip() != today.isoformat():
        return []
    if not dry_run:
        write_atomic(path, "")
    return ["Weekly social note", rest.strip() or "(empty)", ""]


def main():
    env = os.environ.get
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", default=env("REMINDERS_STATE", f"{STORE}/state.json"))
    parser.add_argument("--job-ideas", default=env("REMINDERS_JOB_IDEAS", f"{STORE}/job_ideas.json"))
    parser.add_argument("--weekly-social", default=env("REMINDERS_WEEKLY_SOCIAL", f"{STORE}/weekly_social.md"))
    parser.add_argument("--today", help="YYYY-MM-DD, for tests (default: today in Europe/Prague)")
    parser.add_argument("--bodypump", action="store_true", help="BodyPump day: leave the shower reminder out")
    parser.add_argument("--dry-run", action="store_true", help="print the same output, write nothing")
    parser.add_argument("--seed", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()

    try:
        today = date.fromisoformat(args.today) if args.today else datetime.now(ZoneInfo("Europe/Prague")).date()
    except ValueError:
        sys.exit("--today must be YYYY-MM-DD")
    try:
        state = load_json(args.state)
        items = state["items"]
        if not isinstance(items, dict):
            raise ValueError("items must be an object")
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"cannot read reminder state {args.state}: {type(error).__name__}: {error}")

    today_iso = today.isoformat()
    already_ran = state.get("last_run") == today_iso or any(
        isinstance(entry, dict) and entry.get("date") == today_iso for entry in state.get("log") or [])
    lines = [f"Reminders for {today:%a} {today.day} {today:%b %Y}"]
    if already_ran:
        lines = [f"Reminders for {today:%a} {today.day} {today:%b %Y} were already issued today; nothing rescheduled."]
    else:
        texts = {item_id: item.get("text", item_id) for item_id, item in items.items()}
        shown = rotate(state, today, args.bodypump, random.Random(args.seed))
        lines += [f"- {texts[item_id]}" for item_id in shown] or ["- nothing due today"]
        if not args.dry_run:
            write_atomic(args.state, dump(state))
    lines.append("")
    lines += weekly_social(args.weekly_social, today, args.dry_run)
    lines += review_jobs(args.job_ideas, today, args.dry_run)
    if args.dry_run:
        lines += ["", "(dry run: nothing written)"]
    print("\n".join(lines))


if __name__ == "__main__":
    main()
