"""Exercise the actual container entry point without needing a live switch."""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class StartupTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = root / "config.yaml"
        self.data = root / "saved state"
        self.data.mkdir()

    def startup_log(self):
        # No valid trap community, so the listener must exit before launching snmptrapd.
        result = subprocess.run(
            [sys.executable, "-m", "jwatch.runner", "listen"],
            env={**os.environ, "JWATCH_CONFIG": str(self.config), "JWATCH_DATA": str(self.data)},
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Listener startup failed", result.stderr)
        return result.stderr

    def assert_metadata(self, output, kind, path):
        info = path.stat()
        expected = (
            f"{kind} path={path} uid={info.st_uid} gid={info.st_gid} "
            f"mode={stat.S_IMODE(info.st_mode):04o}"
        )
        self.assertIn(expected, output)

    def test_logs_identity_and_mounts_before_bad_config_without_secrets(self):
        self.config.write_text("host: 192.0.2.1\nslack_token: must-never-appear\n")
        self.config.chmod(0o640)
        self.data.chmod(0o750)
        output = self.startup_log()
        self.assertNotIn("must-never-appear", output)
        self.assert_metadata(output, "config", self.config)
        self.assert_metadata(output, "data", self.data)
        if os.name == "posix":
            self.assertIn(f"effective uid={os.geteuid()} gid={os.getegid()}", output)

    def test_missing_config_still_reports_data_and_original_failure(self):
        output = self.startup_log()
        self.assertIn(f"config path={self.config} stat failed", output)
        self.assert_metadata(output, "data", self.data)
        self.assertLess(output.index("stat failed"), output.index("Listener startup failed"))
