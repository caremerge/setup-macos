import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
NODEJS_TASKS = REPO_ROOT / "roles" / "nodejs" / "tasks" / "main.yml"

# Node.js lines before this are end of life and no longer get security fixes,
# e.g. 12.16.2 still accepts URI subject alternative names as hostnames
# (CVE-2021-44531, CVE-2021-44532).
OLDEST_SUPPORTED_MAJOR = 22


def pinned_node_versions(tasks_text):
    return {
        tuple(int(part) for part in match.split("."))
        for match in re.findall(r"\b(\d+\.\d+\.\d+)\b", tasks_text)
    }


class NodejsRoleVersionTests(unittest.TestCase):
    def setUp(self):
        self.tasks_text = NODEJS_TASKS.read_text()
        self.versions = pinned_node_versions(self.tasks_text)

    def test_n_install_is_given_an_exact_release(self):
        match = re.search(r"n-install \| bash -s -- -y (\S+)", self.tasks_text)
        self.assertIsNotNone(match, "n-install is not given a Node.js version")
        self.assertRegex(match.group(1), r"^\d+\.\d+\.\d+$")

    def test_role_pins_a_single_release(self):
        self.assertEqual(len(self.versions), 1, self.versions)

    def test_pinned_release_is_on_a_supported_line(self):
        for version in self.versions:
            self.assertGreaterEqual(
                version[0],
                OLDEST_SUPPORTED_MAJOR,
                "Node.js %s is end of life" % ".".join(map(str, version)),
            )

    def test_existing_installs_are_moved_to_the_pinned_release(self):
        (version,) = self.versions
        self.assertIn(
            "/n/n/versions/node/%s" % ".".join(map(str, version)),
            self.tasks_text,
            "the install task is skipped on machines that already have ~/n",
        )


if __name__ == "__main__":
    unittest.main()
