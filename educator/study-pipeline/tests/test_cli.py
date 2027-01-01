"""Run the real entry points as separate processes."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def run(script, *args, cwd=None):
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, cwd=cwd, timeout=60)


class CliTests(unittest.TestCase):
    def test_help_for_every_command(self):
        overview = run(REPO / "study-pipeline", "--help")
        self.assertEqual(overview.returncode, 0)
        for command in ("review-round", "mux", "check-specs", "master-audio", "speed", "scale-chapters",
                        "sync-to-box", "publish", "state"):
            with self.subTest(command=command):
                self.assertIn(command, overview.stdout)
                self.assertEqual(run(REPO / "study-pipeline", command, "--help").returncode, 0)

    def test_bad_usage_exits_1(self):
        for args in (["nonsense"], ["publish"], ["check-specs", "/no/such/file.mp4"], ["state"]):
            with self.subTest(args=args):
                result = run(REPO / "study-pipeline", *args)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)

    def test_box_copy_works_from_another_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            box = Path(tmp) / "study_pipeline"
            shutil.copytree(REPO / "pipeline", box / "pipeline")
            for name in ("study-pipeline", "publish.py", "check_specs.py", "master_audio.py"):
                shutil.copy(REPO / name, box / name)
                result = run(box / name, "--help", cwd=tmp)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
