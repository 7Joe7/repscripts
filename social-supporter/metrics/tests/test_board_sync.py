"""board-sync against local git repositories and plain directories; no network."""
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import board_sync  # noqa: E402

GIT = shutil.which("git")


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_TERMINAL_PROMPT="0")
    subprocess.run([GIT, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                    "-c", "init.defaultBranch=main", *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=60)


class BoardSyncCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.board = os.path.join(self.root, "board")
        self.www = os.path.join(self.root, "metrics", "www")

    def sync(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = board_sync.main(["--board", self.board, "--www", self.www, *extra])
        return code, out.getvalue()

    def write(self, directory, name, content):
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            handle.write(content)

    def read(self, name):
        with open(os.path.join(self.www, name), encoding="utf-8") as handle:
            return handle.read()


class PlainDirectory(BoardSyncCase):
    def test_missing_board_is_not_an_error_and_touches_nothing(self):
        code, text = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("not found; nothing to do", text)
        self.assertFalse(os.path.exists(self.www))

    def test_empty_board_leaves_existing_copies_alone(self):
        os.makedirs(self.board)
        self.write(self.www, "board.json", '{"projects": ["old"]}')
        code, text = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("board.json missing, board-readme.md missing", text)
        self.assertEqual(self.read("board.json"), '{"projects": ["old"]}')

    def test_files_are_copied_atomically_and_owner_only(self):
        self.write(self.board, "board.json", '{"projects": []}')
        self.write(self.board, "README.md", "# Board\n")
        code, text = self.sync()
        self.assertEqual(code, 0)
        self.assertEqual(text, "board-sync: ok; board.json updated, board-readme.md updated\n")
        self.assertEqual(json.loads(self.read("board.json")), {"projects": []})
        self.assertEqual(self.read("board-readme.md"), "# Board\n")
        for name in ("board.json", "board-readme.md"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.www, name)).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.www).st_mode), 0o700)
        self.assertEqual(sorted(os.listdir(self.www)), ["board-readme.md", "board.json"])  # no temp files left

        os.chmod(os.path.join(self.www, "board.json"), 0o644)  # an existing file keeps its mode
        before = os.stat(os.path.join(self.www, "board-readme.md")).st_mtime_ns
        self.write(self.board, "board.json", '{"projects": [1]}')
        code, text = self.sync()
        self.assertEqual(text, "board-sync: ok; board.json updated, board-readme.md unchanged\n")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.www, "board.json")).st_mode), 0o644)
        self.assertEqual(os.stat(os.path.join(self.www, "board-readme.md")).st_mtime_ns, before)

    def test_broken_json_keeps_the_previous_copy_and_fails(self):
        self.write(self.board, "board.json", '{"projects": []}')
        self.sync()
        self.write(self.board, "board.json", '{"projects": [')
        code, text = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("board.json invalid", text)
        self.assertEqual(self.read("board.json"), '{"projects": []}')

    def test_one_failing_copy_does_not_stop_the_other(self):
        self.write(self.board, "board.json", '{"projects": []}')
        self.write(self.board, "README.md", "# Board\n")
        os.makedirs(os.path.join(self.www, "board.json"))  # a directory in the way of the first copy
        code, text = self.sync()
        self.assertEqual(code, 1)
        self.assertEqual(text, "board-sync: ok; board.json copy failed (IsADirectoryError), board-readme.md updated\n")
        self.assertEqual(self.read("board-readme.md"), "# Board\n")
        self.assertEqual(sorted(os.listdir(self.www)), ["board-readme.md", "board.json"])  # no temp files left

    def test_unusable_www_directory_fails_cleanly(self):
        self.write(self.board, "board.json", '{"projects": []}')
        self.write(os.path.dirname(self.www), "www", "a file, not a directory")
        code, text = self.sync()
        self.assertEqual((code, text), (1, "board-sync: ok; copy failed (FileExistsError)\n"))

    def test_symlinks_are_not_followed(self):
        self.write(self.root, "private.json", '{"secret": 1}')
        os.makedirs(self.board)
        os.symlink(os.path.join(self.root, "private.json"), os.path.join(self.board, "board.json"))
        code, text = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("board.json missing", text)
        self.assertFalse(os.path.exists(os.path.join(self.www, "board.json")))


@unittest.skipUnless(GIT, "git is not installed")
class GitCheckout(BoardSyncCase):
    def setUp(self):
        super().setUp()
        self.origin = os.path.join(self.root, "origin.git")
        self.author = os.path.join(self.root, "author")
        git(self.root, "init", "--bare", self.origin)
        git(self.root, "clone", self.origin, self.author)
        git(self.author, "checkout", "-B", "main")
        self.publish('{"projects": [{"name": "one"}]}', "# Board v1\n")
        git(self.root, "clone", "--branch", "main", self.origin, self.board)

    def publish(self, board_json, readme):
        self.write(self.author, "board.json", board_json)
        self.write(self.author, "README.md", readme)
        git(self.author, "add", "-A")
        git(self.author, "commit", "-m", "update")
        git(self.author, "push", "origin", "main")

    def test_pull_fast_forwards_and_copies_the_new_board(self):
        code, text = self.sync()
        self.assertEqual((code, text), (0, "board-sync: ok; board.json updated, board-readme.md updated\n"))
        self.publish('{"projects": [{"name": "two"}]}', "# Board v2\n")
        code, text = self.sync()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.read("board.json")), {"projects": [{"name": "two"}]})
        self.assertEqual(self.read("board-readme.md"), "# Board v2\n")

    def test_local_changes_are_never_discarded(self):
        self.write(self.board, "README.md", "# my local edit\n")
        self.write(self.board, "notes.txt", "untracked\n")
        self.publish('{"projects": [{"name": "two"}]}', "# Board v2\n")
        code, text = self.sync()
        self.assertEqual(code, 1)  # the fast-forward would overwrite the edit, so git refuses
        self.assertIn("pull failed (exit ", text)
        with open(os.path.join(self.board, "README.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "# my local edit\n")
        self.assertTrue(os.path.exists(os.path.join(self.board, "notes.txt")))
        # What the checkout has is still copied.
        self.assertEqual(json.loads(self.read("board.json")), {"projects": [{"name": "one"}]})

    def test_unreachable_remote_fails_without_leaking_credentials(self):
        git(self.board, "remote", "set-url", "origin", "https://user:s3cr3t-token@127.0.0.1:9/board.git")
        code, text = self.sync("--timeout", "20")
        self.assertEqual(code, 1)
        self.assertRegex(text, r"pull (failed|timed out)")
        self.assertNotIn("s3cr3t-token", text)
        self.assertIn("board.json updated", text)


class PullEnvironment(unittest.TestCase):
    def test_pull_never_prompts_and_keeps_a_configured_ssh_command(self):
        calls = []

        def fake_git(board, *args, env, timeout):
            calls.append((args, env, timeout))
            return (0, "ssh -i ~/.ssh/board_deploy -o IdentitiesOnly=yes\n", "") if args[0] == "config" else (0, "", "")

        original, board_sync.git = board_sync.git, fake_git
        self.addCleanup(setattr, board_sync, "git", original)
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("GIT_SSH_COMMAND", None)
            self.assertIsNone(board_sync.pull("/somewhere", 45))
        args, env, timeout = calls[-1]
        self.assertEqual((args, timeout), (("pull", "--ff-only", "--quiet"), 45))
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(env["GIT_SSH_COMMAND"],
                         "ssh -i ~/.ssh/board_deploy -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15")

    def test_failure_reasons_are_scrubbed_and_short(self):
        def fake_git(board, *args, env, timeout):
            if args[0] == "config":
                return 1, "", ""
            return (None, "", "") if timeout == 1 else (128, "", "fatal: unable to access 'https://me:tok@host/x.git/'\n" + "x" * 500)

        original, board_sync.git = board_sync.git, fake_git
        self.addCleanup(setattr, board_sync, "git", original)
        reason = board_sync.pull("/somewhere", 30)
        self.assertTrue(reason.startswith("pull failed (exit 128: fatal: unable to access 'https://<redacted>@host/x.git/'"))
        self.assertLess(len(reason), 200)
        self.assertEqual(board_sync.pull("/somewhere", 1), "pull timed out after 1 s")


if __name__ == "__main__":
    unittest.main()
