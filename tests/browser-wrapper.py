"""The browser wrapper works through the PATH symlink with a minimal environment."""
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class WrapperTests(unittest.TestCase):
    def test_symlink_invocation_with_minimal_path(self):
        with tempfile.TemporaryDirectory(prefix="qwen browser ") as temporary:
            runtime = pathlib.Path(temporary)
            (runtime / "bin").mkdir()
            (runtime / "pi/bin").mkdir(parents=True)
            binary = runtime / "bin/lightpanda"
            binary.write_text("#!/bin/sh\n"
                              "test \"$1\" = version || exit 10\n"
                              "test \"$LIGHTPANDA_DISABLE_TELEMETRY\" = true || exit 11\n"
                              "test -z \"${BRAVE_API_KEY:-}\" || exit 12\n"
                              "printf '1.0.7\\n'\n")
            binary.chmod(0o755)
            link = runtime / "pi/bin/lightpanda"
            link.symlink_to(ROOT / "browser/lightpanda.sh")
            env = {"PATH": f"{runtime / 'pi/bin'}:/usr/bin:/bin", "QWEN_PI_HOME": str(runtime),
                   "BRAVE_API_KEY": "test-inherited-key"}
            result = subprocess.run(["lightpanda", "version"], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "1.0.7")


if __name__ == "__main__":
    unittest.main()
