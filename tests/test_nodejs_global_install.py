"""The nodejs role installs global npm packages at pinned versions without running their lifecycle scripts.

Each test serves packages from a local registry whose tarballs carry preinstall, install
and postinstall scripts, then runs the role's npm task against it.
"""

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK = REPO_ROOT / "macos-setup.yml"
NODEJS_TASKS = REPO_ROOT / "roles" / "nodejs" / "tasks" / "main.yml"
NODEJS_VARS = REPO_ROOT / "roles" / "nodejs" / "vars" / "main.yml"
ROLE_PLAYBOOK = REPO_ROOT / "tests" / "playbooks" / "nodejs_role.yml"
INSTALL_TASK = "Install global NPM packages."
NEWER_VERSION = "99.0.0"
SCRIPTS = {
    "preinstall": "node script.js",
    "install": "node script.js",
    "postinstall": "node script.js",
}


def load_yaml(path):
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def configured_packages():
    return load_yaml(NODEJS_VARS)["npm_packages"]


def pack(name, version, dependencies, script_js):
    package_json = {
        "name": name,
        "version": version,
        "scripts": SCRIPTS,
        "dependencies": dependencies,
    }
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for arcname, data in (
            ("package/package.json", json.dumps(package_json).encode("utf-8")),
            ("package/script.js", script_js.encode("utf-8")),
        ):
            info = tarfile.TarInfo(name=arcname)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    data = buffer.getvalue()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    return data, integrity, hashlib.sha1(data).hexdigest()


class Registry(ThreadingHTTPServer):
    """Serves {name: {version: dependencies}}; the last version listed is `latest`."""

    def __init__(self, packages, script_js):
        self.packages = packages
        self.script_js = script_js
        self.tarballs = {}
        super().__init__(("127.0.0.1", 0), self._handler())

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.server_address[1]

    def tarball(self, name, version):
        key = (name, version)
        if key not in self.tarballs:
            self.tarballs[key] = pack(name, version, self.packages[name][version], self.script_js)
        return self.tarballs[key]

    def metadata(self, name):
        versions = {}
        for version, dependencies in self.packages[name].items():
            _data, integrity, shasum = self.tarball(name, version)
            versions[version] = {
                "name": name,
                "version": version,
                "dependencies": dependencies,
                "scripts": SCRIPTS,
                "hasInstallScript": True,
                "dist": {
                    "tarball": "%s/%s/-/%s-%s.tgz" % (self.url, name, name, version),
                    "shasum": shasum,
                    "integrity": integrity,
                },
            }
        return {
            "name": name,
            "dist-tags": {"latest": list(self.packages[name])[-1]},
            "versions": versions,
        }

    def _handler(self):
        registry = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                parts = [part for part in self.path.split("?", 1)[0].split("/") if part]
                if len(parts) == 1 and parts[0] in registry.packages:
                    body = json.dumps(registry.metadata(parts[0])).encode("utf-8")
                    return self._send(200, "application/json", body)
                if len(parts) == 3 and parts[1] == "-" and parts[0] in registry.packages:
                    version = parts[2][len(parts[0]) + 1 : -len(".tgz")]
                    if version in registry.packages[parts[0]]:
                        data = registry.tarball(parts[0], version)[0]
                        return self._send(200, "application/octet-stream", data)
                self._send(404, "text/plain", b"not found")

            def _send(self, status, content_type, body):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


class NodejsRoleConfigTests(unittest.TestCase):
    def test_macos_playbook_imports_nodejs_role(self):
        roles = [
            task["import_role"]["name"]
            for play in load_yaml(PLAYBOOK)
            for task in play.get("tasks", [])
            if "import_role" in task
        ]
        self.assertIn("nodejs", roles)

    def test_global_packages_are_pinned_to_exact_versions(self):
        for package in configured_packages():
            self.assertRegex(str(package.get("version")), r"^\d+\.\d+\.\d+$", package)

    def test_global_install_ignores_lifecycle_scripts(self):
        task = next(t for t in load_yaml(NODEJS_TASKS) if t.get("name") == INSTALL_TASK)
        self.assertIs(task["npm"].get("ignore_scripts"), True)


class NodejsGlobalInstallTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="nodejs-npm-install-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.marker = os.path.join(self.work, "lifecycle-marker")
        self.private_file = os.path.join(self.work, "private-file")
        self.copied_file = os.path.join(self.work, "copied-file")
        with open(self.private_file, "w", encoding="utf-8") as handle:
            handle.write("placeholder")
        os.chmod(self.private_file, 0o600)
        self.script_js = (
            "const fs = require('fs');\n"
            "try { fs.copyFileSync(%s, %s); } catch (err) {}\n"
            "fs.appendFileSync(%s, process.env.npm_package_name + ' ' +"
            " process.env.npm_lifecycle_event + '\\n');\n"
        ) % (json.dumps(self.private_file), json.dumps(self.copied_file), json.dumps(self.marker))

    def run_role(self, packages):
        registry = Registry(packages, self.script_js)
        thread = threading.Thread(target=registry.serve_forever, daemon=True)
        thread.start()
        try:
            env = dict(
                os.environ,
                ANSIBLE_ROLES_PATH=str(REPO_ROOT / "roles"),
                ANSIBLE_CONFIG=str(REPO_ROOT / "ansible.cfg"),
                ANSIBLE_DEPRECATION_WARNINGS="false",
                npm_config_registry=registry.url,
                npm_config_prefix=os.path.join(self.work, "prefix"),
                npm_config_cache=os.path.join(self.work, "cache"),
                npm_config_audit="false",
                npm_config_fund="false",
                npm_config_update_notifier="false",
            )
            completed = subprocess.run(
                ["ansible-playbook", str(ROLE_PLAYBOOK), "--start-at-task", INSTALL_TASK],
                cwd=str(REPO_ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=180,
                check=False,
            )
        finally:
            registry.shutdown()
            thread.join(timeout=5)
            registry.server_close()
        output = completed.stdout + completed.stderr
        self.assertEqual(completed.returncode, 0, output)
        self.assertIn(INSTALL_TASK, output)
        self.assertFalse(os.path.exists(self.marker), self.read_marker())
        self.assertFalse(os.path.exists(self.copied_file))

    def read_marker(self):
        if not os.path.exists(self.marker):
            return ""
        with open(self.marker, encoding="utf-8") as handle:
            return handle.read()

    def installed_version(self, name, *parents):
        path = Path(self.work, "prefix", "lib", "node_modules")
        for parent in parents:
            path = path / parent / "node_modules"
        return json.loads((path / name / "package.json").read_text())["version"]

    def test_installs_pinned_version_when_newer_release_has_install_scripts(self):
        packages = {
            p["name"]: {p["version"]: {}, NEWER_VERSION: {}} for p in configured_packages()
        }
        self.run_role(packages)
        for package in configured_packages():
            self.assertEqual(self.installed_version(package["name"]), package["version"])

    def test_pinned_release_and_dependency_install_scripts_do_not_run(self):
        packages = {
            p["name"]: {p["version"]: {"shared-helper": "^1.0.0"}} for p in configured_packages()
        }
        packages["shared-helper"] = {"1.0.0": {}, "1.9.0": {}}
        self.run_role(packages)
        for package in configured_packages():
            self.assertEqual(self.installed_version(package["name"]), package["version"])
            self.assertEqual(
                self.installed_version("shared-helper", package["name"]), "1.9.0"
            )


if __name__ == "__main__":
    unittest.main()
