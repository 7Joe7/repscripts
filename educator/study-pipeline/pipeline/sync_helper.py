"""sync-to-box: build an MD5 manifest on the Mac and verify it on the box."""

from __future__ import annotations

import shlex
from pathlib import Path, PurePosixPath

from .common import (EXIT_FAILED_CHECK, EXIT_OK, ArgParser, PipelineError, md5_file, now_prague,
                     read_json, run_main, to_json, write_json)

REQUIRED_FILES = ["final.mp4", "thumbnail.png", "DESCRIPTION.md", "script.md"]
MANIFEST_NAME = "sync_manifest.json"
BOX_CLI = "/workspace/repscripts/educator/study-pipeline/study-pipeline"
BOX_PYTHON = "/workspace/study_videos/venv/bin/python"


def _safe_name(name: str) -> str:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise PipelineError(f"file names must be relative to the project dir: {name}")
    return str(path)


def prepare(project_dir: Path, box_dir: str, project=None, files=None) -> dict:
    """Write sync_manifest.json into project_dir and return it."""
    if not project_dir.is_dir():
        raise PipelineError(f"project dir not found: {project_dir}")
    names = [_safe_name(n) for n in files or REQUIRED_FILES]
    missing = [n for n in names if not (project_dir / n).is_file()]
    if missing:
        raise PipelineError(f"missing in {project_dir}: {', '.join(missing)}", EXIT_FAILED_CHECK)
    manifest = {
        "project": project or project_dir.resolve().name,
        "created_at": now_prague().isoformat(timespec="seconds"),
        "box_dir": box_dir,
        "files": [{"name": n, "bytes": (project_dir / n).stat().st_size,
                   "md5": md5_file(project_dir / n)} for n in names],
    }
    write_json(project_dir / MANIFEST_NAME, manifest)
    return manifest


def verify(manifest: dict, box_dir: Path) -> dict:
    results = []
    for entry in manifest["files"]:
        path = box_dir / _safe_name(entry["name"])
        if not path.is_file():
            status = "missing"
        else:
            status = "ok" if md5_file(path) == entry["md5"] else "mismatch"
        results.append({"name": entry["name"], "status": status})
    # An empty manifest proves nothing, so it does not pass.
    return {"project": manifest.get("project"), "box_dir": str(box_dir),
            "ok": bool(results) and all(r["status"] == "ok" for r in results), "files": results}


def _main(argv) -> int:
    parser = ArgParser(prog="sync-to-box", description="Prepare or verify a Mac -> box file sync.")
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare", help="on the Mac: write the manifest, print CopyToBox pairs")
    p.add_argument("--project-dir", type=Path, required=True)
    p.add_argument("--box-dir", required=True)
    p.add_argument("--project")
    p.add_argument("--files", nargs="+", help=f"default: {' '.join(REQUIRED_FILES)}")
    v = sub.add_parser("verify", help="on the box: check files against the manifest")
    v.add_argument("--manifest", type=Path, required=True)
    v.add_argument("--box-dir", type=Path, required=True)
    v.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.action == "verify":
        result = verify(read_json(args.manifest), args.box_dir)
        if args.json:
            print(to_json(result))
        else:
            print(f"**Sync: {'OK' if result['ok'] else 'FAILED'}** `{result['box_dir']}`")
            for r in result["files"]:
                print(f"- {r['name']}: {r['status']}")
        return EXIT_OK if result["ok"] else EXIT_FAILED_CHECK

    project_dir = args.project_dir.expanduser().absolute()
    box_dir = args.box_dir.rstrip("/")
    manifest = prepare(project_dir, box_dir, args.project, args.files)
    print("CopyToBox pairs:")
    for entry in manifest["files"]:
        print(f"{project_dir / entry['name']} -> {box_dir}/{entry['name']}"
              f"  ({entry['bytes']} bytes, md5 {entry['md5']})")
    print(f"{project_dir / MANIFEST_NAME} -> {box_dir}/{MANIFEST_NAME}")
    print("\nThen verify on the box:")
    print(shlex.join([BOX_PYTHON, BOX_CLI, "sync-to-box", "verify", "--manifest",
                      f"{box_dir}/{MANIFEST_NAME}", "--box-dir", box_dir]))
    return EXIT_OK


def main(argv=None) -> int:
    return run_main(_main, argv)
