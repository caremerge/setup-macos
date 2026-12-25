import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
ROLE_TASKS = REPO / "roles" / "nodejs" / "tasks" / "main.yml"


def load_task(name):
    for task in yaml.safe_load(ROLE_TASKS.read_text()):
        if task.get("name") == name:
            return task
    raise AssertionError("nodejs role has no task named %r" % name)


class NodejsRoleTests(unittest.TestCase):
    def setUp(self):
        self.download = load_task("download n-install")["get_url"]
        self.install = load_task("install nodejs")

    def test_installer_download_is_pinned_and_checksummed(self):
        self.assertRegex(
            self.download["url"],
            r"^https://raw\.githubusercontent\.com/mklement0/n-install/[0-9a-f]{40}/bin/n-install$",
        )
        self.assertRegex(self.download["checksum"], r"^sha256:[0-9a-f]{64}$")

    def test_install_runs_the_verified_download(self):
        command = self.install.get("command")
        self.assertIsInstance(command, str, "install nodejs must use the command module")
        self.assertIn(self.download["dest"], command)
        self.assertNotRegex(command, r"https?://|\|")

    def test_installer_with_unexpected_content_is_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "n-install"
            source.write_text("#!/bin/bash\necho unexpected installer\n")
            dest = Path(work) / "dest" / "n-install"
            dest.parent.mkdir()
            playbook = Path(work) / "play.yml"
            args = dict(self.download, url=source.as_uri(), dest=str(dest))
            playbook.write_text(
                yaml.safe_dump(
                    [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [{"get_url": args}]}]
                )
            )
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook)],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(result.stdout, re.compile("checksum", re.IGNORECASE))
            self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
