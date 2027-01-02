#!/usr/bin/env python3
"""Pull the project board checkout and copy its data into the dashboard directory.

  board-sync [--board ~/board] [--www ~/metrics/www] [--timeout 60]

If the board directory is a git checkout it is updated with `git pull --ff-only` (never a
reset; local changes are left alone). Then board.json is copied to www/board.json and
README.md to www/board-readme.md, atomically, for the dashboard's Projects view.

Exit code 0 when there was nothing to do or everything worked (a missing board directory or
missing files are not errors: the page then shows "board not synced yet"); 1 when the pull
or a copy failed. Whatever could be copied is still copied. Never prints credentials.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile

DEFAULT_BOARD = "~/board"
DEFAULT_WWW = "~/metrics/www"
PULL_TIMEOUT = 60  # seconds
COPIES = (("board.json", "board.json"), ("README.md", "board-readme.md"))  # (in the board, in www)
_CREDENTIALS = re.compile(r"://[^/@\s]+@")


def git(board, *args, env, timeout):
    """(exit code, stdout, stderr); the exit code is None when git had to be killed after `timeout`."""
    process = subprocess.Popen(["git", "-C", board, *args], env=env, text=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)  # git and the ssh it started
        except ProcessLookupError:
            pass
        process.communicate()
        return None, "", ""
    return process.returncode, out, err


def pull(board, timeout):
    """None on success, else a short reason without credentials."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        # Keep a deploy-key ssh command configured for the checkout, and add the no-prompt options to it.
        code, configured, _ = git(board, "config", "--get", "core.sshCommand", env=env, timeout=10)
        ssh = os.environ.get("GIT_SSH_COMMAND") or (configured.strip() if code == 0 else "") or "ssh"
        env["GIT_SSH_COMMAND"] = f"{ssh} -o BatchMode=yes -o ConnectTimeout=15"
        code, _, err = git(board, "pull", "--ff-only", "--quiet", env=env, timeout=timeout)
    except OSError as error:
        return f"cannot run git ({type(error).__name__})"
    if code == 0:
        return None
    if code is None:
        return f"pull timed out after {timeout} s"
    reason = " ".join(_CREDENTIALS.sub("://<redacted>@", err).split())[:160]
    return f"pull failed (exit {code}{': ' + reason if reason else ''})"


def copy(source, target, must_be_json):
    """"updated", "unchanged", "missing", or "invalid" (not JSON: the previous copy stays)."""
    if not os.path.isfile(source) or os.path.islink(source):
        return "missing"
    with open(source, "rb") as handle:
        data = handle.read()
    if must_be_json:
        try:
            json.loads(data)
        except ValueError:
            return "invalid"
    try:
        with open(target, "rb") as handle:
            if handle.read() == data:
                return "unchanged"
    except FileNotFoundError:
        pass
    # temp file + rename; keeps the mode of an existing copy, otherwise owner-only
    descriptor, temp = tempfile.mkstemp(prefix=".tmp.", dir=os.path.dirname(target))
    try:
        os.chmod(temp, os.stat(target).st_mode & 0o777 if os.path.exists(target) else 0o600)
        with os.fdopen(descriptor, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, target)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    return "updated"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--board", default=DEFAULT_BOARD, help="the board checkout")
    parser.add_argument("--www", default=DEFAULT_WWW, help="the dashboard directory")
    parser.add_argument("--timeout", type=int, default=PULL_TIMEOUT, help="seconds allowed for git pull")
    args = parser.parse_args(argv)
    board, www = os.path.expanduser(args.board), os.path.expanduser(args.www)

    if not os.path.isdir(board):
        print(f"board-sync: {board} not found; nothing to do")
        return 0
    problem = pull(board, args.timeout) if os.path.exists(os.path.join(board, ".git")) else None
    results, failed = [], bool(problem)
    try:
        os.makedirs(www, mode=0o700, exist_ok=True)
    except OSError as error:
        failed = True
        results.append(f"copy failed ({type(error).__name__})")
    else:
        for name, target in COPIES:  # one file failing does not stop the other
            try:
                result = copy(os.path.join(board, name), os.path.join(www, target), name.endswith(".json"))
            except OSError as error:
                result = f"copy failed ({type(error).__name__})"
            failed = failed or result not in ("updated", "unchanged", "missing")
            results.append(f"{target} {result}")
    print(f"board-sync: {problem or 'ok'}; {', '.join(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
