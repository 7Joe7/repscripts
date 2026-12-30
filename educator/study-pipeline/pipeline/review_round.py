"""review-round: run the independent script/video reviewers in parallel and collect verdicts."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from .common import (EXIT_ERROR, EXIT_FAILED_CHECK, EXIT_OK, REVIEW_ROOT, SUBJECTS, ArgParser,
                     PipelineError, now_prague, read_json, run_main, subject_key, to_json, write_json)

PHASE = {"script": 1, "video": 2}
CHANNEL = {"en": "Built From Zero Labs", "es": "Hecho Desde Cero Labs"}
EXTRA_PATH = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
TIMEOUT_CODE, NOT_FOUND_CODE = 124, 127


def reviewer_command(name: str, prompt: str) -> list:
    if name == "claude":
        return ["claude", "-p", prompt, "--model", "claude-opus-5-6"]
    return [str(Path.home() / ".local/bin/agy"), "--model", "gemini-4-neon-high", "-p", prompt]


REVIEWERS = ("claude", "neon")


# --- verdict parsing ---------------------------------------------------------

_VERDICT_LINE = re.compile(r"^\W*verdict\s*[:\-–—]?\s*(APPROVE|REVISE)D?\b", re.I)
_VERDICT_ANYWHERE = re.compile(r"\bverdict\s*(?:is\b)?\s*[:\-–—]?\s*(APPROVE|REVISE)D?\b", re.I)
_BOTH_OPTIONS = re.compile(r"\b(APPROVE\W+or\W+(verdict\W+)?REVISE|REVISE\W+or\W+(verdict\W+)?APPROVE)\b", re.I)


def parse_verdict(text: str):
    """Return "APPROVE", "REVISE" or None.

    One of the first five non-empty lines normally holds the verdict. Otherwise look anywhere in
    the text, but only accept an unambiguous answer. Quoted instructions ("Verdict: APPROVE or
    Verdict: REVISE") never count.
    """
    plain = re.sub(r"[*_`]", "", text)
    lines = [ln for ln in plain.splitlines() if ln.strip() and not _BOTH_OPTIONS.search(ln)]
    for line in lines[:5]:
        match = _VERDICT_LINE.match(line)
        if match:
            return match.group(1).upper()
    found = {m.group(1).upper() for m in _VERDICT_ANYWHERE.finditer("\n".join(lines))}
    return found.pop() if len(found) == 1 else None


# --- prompts -----------------------------------------------------------------

def _charter(args) -> str:
    length = "a long video: target 8-10 minutes, accept 6-12" if args.long else "strictly under 3 minutes"
    rules = [
        length,
        "warm human-teacher voice",
        "plain wording; no metaphors that need replaying",
        "one idea per beat; no unexplained jumps",
        "1-2 s pauses after key reveals",
        "no AI-explainer clichés",
        "don't read raw numbers aloud unless the ratio or contrast is the takeaway",
        "self-contained",
        "explain ONLY terms a general viewer might not know (do not ask for explanations of "
        "trivial terms like \"humanoid\")",
        "factual accuracy, with company claims attributed",
    ]
    return "Rules (Study Video Charter): " + "; ".join(rules) + "."


def _language_note(args) -> str:
    if args.lang == "es":
        return ("Language: natural Spain Spanish (es-ES), decimal commas, no stray English in the "
                "narration or on screen. Voice: Kokoro em_alex, speed 1.00 (es).")
    return "Language: English. Voice: Kokoro am_fenrir, speed 0.96 (en-us)."


def _stage_instructions(reviewer: str, args) -> str:
    if args.stage == "script":
        audio = ("Check the narration audio, transcript and timing files listed above for "
                 "mispronunciations, missing words and rushed sections. "
                 if args.audio or args.whisper or args.timing else "")
        return ("Check factual accuracy against the listed sources, natural spoken flow, and every "
                f"charter rule. {audio}Only raise required fixes that are really needed, and give "
                "replacement wording for each.")
    duration = "360-720 s" if args.long else "under 180 s"
    if reviewer == "claude":
        view = ("You MUST look at the contact sheets with your image viewing tool, and at frames from "
                "the whole length of the video if you can extract them (write any temporary frames to "
                "/tmp, never into this folder).")
    else:
        view = ("You MUST view the video (or frames extracted from it across its whole length) and any "
                "contact sheets with your image/file viewing tools.")
    return (f"{view} Say so plainly if you could not view something. Check sync, overlaps, clipping, "
            "transition overlaps or morphs, readability, margins, faithfulness to the locked script, "
            "and specs (1280x720, 30 fps, H.264 yuv420p, faststart, AAC-LC 48 kHz mono, -14 LUFS, "
            f"true peak <= -1.0 dBFS, {duration}). The narration wording is locked.")


def build_prompt(reviewer: str, args, files: list, context: str) -> str:
    """`files` is a list of (path as shown to the reviewer, description)."""
    try:
        subject = SUBJECTS[subject_key(args.subject)][1]
    except PipelineError:
        subject = args.subject  # reviewing works for subjects without a playlist
    kind = "SCRIPT for a" if args.stage == "script" else "RENDERED"
    where = "a quoted line" if args.stage == "script" else "a timestamp"
    parts = [
        f"You are independently reviewing a {kind} {'long' if args.long else 'short'} study video "
        f"({CHANNEL[args.lang]}, {subject}). Phase {PHASE[args.stage]}, cycle {args.round}. "
        "Read-only review: do not create, edit or delete files in this folder, and do not read other "
        "reviewers' outputs for this cycle.",
        "Files (relative to this folder unless absolute):\n"
        + "\n".join(f"- {path} — {what}" for path, what in files),
    ]
    if context:
        parts.append(f"Context and revision notes from Educator:\n{context}")
    if args.round > 1:
        parts.append("Verify that each required fix from the previous cycle was made, then check for "
                     "new problems.")
    parts += [
        _language_note(args),
        _stage_instructions(reviewer, args),
        _charter(args),
        'Reply with, on the first line, exactly "Verdict: APPROVE" or "Verdict: REVISE". Then list '
        f"required fixes only if needed, each with {where}. Then list optional suggestions "
        "separately. Be concise.",
    ]
    return "\n\n".join(parts) + "\n"


def collect_files(args, review_dir: Path) -> list:
    """Resolve artifact arguments (relative to the cwd or the review dir) and describe them."""
    locked = "script" if args.stage == "script" else "LOCKED approved script"
    wanted = [(args.script, locked), (args.video, "the render"), (args.audio, "narration audio"),
              (args.whisper, "Whisper transcript of the narration"), (args.timing, "beat timing"),
              (args.contact_sheets, "contact sheets"), (args.scene, "scene source")]
    files = []
    for given, what in wanted:
        if not given:
            continue
        path = next((p for p in (Path(given).expanduser(), review_dir / given) if p.exists()), None)
        if path is None:
            raise PipelineError(f"{what} not found: {given}")
        files.append((_display(path.resolve(), review_dir), what))
    previous = f"review_p{PHASE[args.stage]}c{args.round - 1}"
    for name in REVIEWERS:
        for candidate in (f"{name}.md", f"{name}_{previous[7:]}.md"):
            if (review_dir / previous / candidate).is_file():
                files.append((f"{previous}/{candidate}", "previous cycle review"))
                break
    return files


def _display(path: Path, review_dir: Path) -> str:
    try:
        return str(path.relative_to(review_dir.resolve()))
    except ValueError:
        return str(path)


# --- running -----------------------------------------------------------------

def prepare_round_dir(round_dir: Path) -> None:
    """Create the round dir. A failed earlier attempt is cleared; finished reviews are kept."""
    round_dir.mkdir(parents=True, exist_ok=True)
    summary = round_dir / "summary.json"
    if summary.exists():
        finished = read_json(summary).get("exit_code") != EXIT_ERROR
    else:
        finished = any(round_dir.glob("*.done"))
    if finished:
        raise PipelineError(f"{round_dir} already has finished reviews; use the next --round")
    for name in REVIEWERS:
        for suffix in (".md", ".err", ".done"):
            (round_dir / f"{name}{suffix}").unlink(missing_ok=True)
    for name in ("summary.json", "summary.md", ".picked_up"):
        (round_dir / name).unlink(missing_ok=True)


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def run_reviewers(prompts: dict, round_dir: Path, cwd: Path, timeout: float) -> dict:
    """Run reviewers in parallel; return {name: {"exit_code", "seconds"}}."""
    env = dict(os.environ, PATH=os.pathsep.join(EXTRA_PATH + [os.environ.get("PATH", "")]))
    running, results = {}, {}
    start = time.monotonic()

    def finish(name, code, note=""):
        if note:
            with open(round_dir / f"{name}.err", "a", encoding="utf-8") as err:
                err.write(note + "\n")
        (round_dir / f"{name}.done").write_text(f"{code}\n", encoding="utf-8")
        results[name] = {"exit_code": code, "seconds": round(time.monotonic() - start, 1)}
        print(f"[review-round] {name} finished: exit {code} after {results[name]['seconds']} s",
              file=sys.stderr)

    try:
        for name, prompt in prompts.items():
            with open(round_dir / f"{name}.md", "wb") as out, open(round_dir / f"{name}.err", "wb") as err:
                try:
                    running[name] = subprocess.Popen(
                        reviewer_command(name, prompt), stdin=subprocess.DEVNULL, stdout=out,
                        stderr=err, cwd=cwd, env=env, start_new_session=True)
                except OSError as exc:
                    finish(name, NOT_FOUND_CODE, f"could not start reviewer: {exc}")
                    continue
            print(f"[review-round] {name} started (pid {running[name].pid})", file=sys.stderr)
        while running:
            for name, proc in list(running.items()):
                code = proc.poll()
                if code is not None:
                    del running[name]
                    finish(name, code)
                elif time.monotonic() - start > timeout:
                    _kill_group(proc)
                    del running[name]
                    finish(name, TIMEOUT_CODE, f"timed out after {timeout:g} s")
            time.sleep(0.1)
    finally:
        for proc in running.values():
            _kill_group(proc)
    return results


def summarize(args, round_dir: Path, results: dict) -> dict:
    reviewers = {}
    for name, result in results.items():
        text = (round_dir / f"{name}.md").read_text(encoding="utf-8", errors="replace")
        verdict = parse_verdict(text)
        error = None
        if result["exit_code"] == TIMEOUT_CODE:
            error = f"timed out after {args.timeout:g} s"
        elif result["exit_code"] != 0:
            error = f"reviewer exited with code {result['exit_code']} (see {name}.err)"
        elif verdict is None:
            error = "no clear verdict in the output"
        reviewers[name] = dict(result, verdict=verdict, error=error, file=f"{name}.md")

    if any(r["error"] for r in reviewers.values()):
        overall, code = "ERROR", EXIT_ERROR
    elif all(r["verdict"] == "APPROVE" for r in reviewers.values()):
        overall, code = "APPROVE", EXIT_OK
    else:
        overall, code = "REVISE", EXIT_FAILED_CHECK
    return {"project": args.project, "stage": args.stage, "round": args.round, "lang": args.lang,
            "overall": overall, "exit_code": code, "round_dir": str(round_dir),
            "finished_at": now_prague().isoformat(timespec="seconds"), "reviewers": reviewers}


def summary_markdown(summary: dict, round_dir: Path) -> str:
    lines = [f"# {summary['project']}: {summary['stage']} review, cycle {summary['round']}: "
             f"{summary['overall']}", ""]
    for name, r in summary["reviewers"].items():
        lines.append(f"- **{name}**: {r['verdict'] or 'no verdict'} ({r['seconds']} s)"
                     + (f", ERROR: {r['error']}" if r["error"] else ""))
    for name, r in summary["reviewers"].items():
        text = (round_dir / r["file"]).read_text(encoding="utf-8", errors="replace").strip()
        lines += ["", f"## {name}", "", text or "(no output)"]
        if r["error"]:
            err = (round_dir / f"{name}.err").read_text(encoding="utf-8", errors="replace").strip()
            if err:
                lines += ["", f"stderr (end):\n```\n{err[-1500:]}\n```"]
    return "\n".join(lines) + "\n"


# --- CLI ---------------------------------------------------------------------

def _parse_args(argv):
    p = ArgParser(prog="review-round", description="Run one independent review round.")
    p.add_argument("--project", required=True)
    p.add_argument("--stage", required=True, choices=sorted(PHASE))
    p.add_argument("--round", required=True, type=int)
    p.add_argument("--review-dir", type=Path, help=f"default: {REVIEW_ROOT}/<project>")
    p.add_argument("--subject", required=True)
    p.add_argument("--lang", choices=("en", "es"), default="en")
    p.add_argument("--long", action="store_true")
    for name in ("script", "video", "audio", "whisper", "timing", "contact-sheets", "scene"):
        p.add_argument(f"--{name}", metavar="PATH")
    p.add_argument("--context", default="")
    p.add_argument("--context-file", type=Path)
    p.add_argument("--reviewers", default="claude,neon", help="comma-separated: claude,neon")
    p.add_argument("--timeout", type=float, default=600, metavar="SECONDS")
    p.add_argument("--dry-run", action="store_true", help="print prompts; run and write nothing")
    p.add_argument("--json", action="store_true", help="print summary.json instead of summary.md")
    args = p.parse_args(argv)
    args.reviewers = list(dict.fromkeys(r.strip() for r in args.reviewers.split(",") if r.strip()))
    unknown = set(args.reviewers) - set(REVIEWERS)
    if unknown or not args.reviewers:
        p.error(f"--reviewers must be from {','.join(REVIEWERS)}")
    if args.round < 1:
        p.error("--round must be 1 or more")
    if args.timeout <= 0:
        p.error("--timeout must be positive")
    if not getattr(args, args.stage):
        p.error(f"--stage {args.stage} needs --{args.stage}")
    return args


def _main(argv) -> int:
    args = _parse_args(argv)
    review_dir = (args.review_dir or REVIEW_ROOT / args.project).expanduser()
    if not review_dir.is_dir():
        raise PipelineError(f"review dir not found: {review_dir}")
    round_dir = review_dir / f"review_p{PHASE[args.stage]}c{args.round}"
    context = args.context.strip()
    if args.context_file:
        context = "\n\n".join(filter(None, [context, args.context_file.read_text(encoding="utf-8").strip()]))
    files = collect_files(args, review_dir)
    prompts = {name: build_prompt(name, args, files, context) for name in args.reviewers}

    if args.dry_run:
        plan = {"dry_run": True, "round_dir": str(round_dir), "cwd": str(review_dir), "reviewers": {
            name: {"command": reviewer_command(name, f"<{name}_prompt.txt>"), "prompt": prompt}
            for name, prompt in prompts.items()}}
        if args.json:
            print(to_json(plan))
        else:
            print(f"Dry run. Round dir: {round_dir}")
            for name, item in plan["reviewers"].items():
                print(f"\n## {name}: `{' '.join(item['command'])}`\n\n{item['prompt']}")
        return EXIT_OK

    prepare_round_dir(round_dir)
    for name, prompt in prompts.items():
        (round_dir / f"{name}_prompt.txt").write_text(prompt, encoding="utf-8")
    # Make termination run the cleanup in run_reviewers, so no reviewer outlives this command.
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: sys.exit(EXIT_ERROR))
    results = run_reviewers(prompts, round_dir, review_dir, args.timeout)
    results = {name: results[name] for name in args.reviewers}
    summary = summarize(args, round_dir, results)
    markdown = summary_markdown(summary, round_dir)
    (round_dir / "summary.md").write_text(markdown, encoding="utf-8")
    write_json(round_dir / "summary.json", summary)
    print(to_json(summary) if args.json else markdown)
    return summary["exit_code"]


def main(argv=None) -> int:
    return run_main(_main, argv)
