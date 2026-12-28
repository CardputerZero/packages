"""Exercise the trusted validator in a temporary Git repository."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / ".github/scripts"


class SubmissionValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        # Isolate the manifest/ownership checks from unrelated store policies.
        for script in ("download.py", "store_meta_policy.py", "install_path_policy.py"):
            self.write(".github/scripts/" + script, "# fixture")
        self.write("pool/main/old/old.deb.release.json", json.dumps({"version": "1", "uploaded_by": "dev"}))
        self.write("pool/main/old/meta.json", "{}")
        self.write("pool/main/orphan/meta.json", "{}")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                                        "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True).strip()

    def write(self, path, value):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(value)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "test")
        return self.git("rev-parse", "HEAD")

    def validate(self, success, head_repo="org/packages", author="dev"):
        output = self.root / "outputs"
        output.write_text("")
        script = (SCRIPTS / "validate-package-pr.sh").read_text().replace("/tmp/", str(self.root) + "/")
        env = dict(os.environ, BASE_SHA=self.base, HEAD_SHA=self.git("rev-parse", "HEAD"),
                   GITHUB_OUTPUT=str(output), PR_AUTHOR=author, PR_HEAD_REPOSITORY=head_repo,
                   GITHUB_REPOSITORY="org/packages")
        result = subprocess.run(["bash", "-e", "-c", script], env=env, cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output.read_text().strip(), "status=" + ("success" if success else "failure"), result.stdout)
        return result.stdout

    def test_incomplete_first_release_on_either_channel(self):
        self.write("pool/main/cp0-tempo/meta.json", "{}")
        self.write("pool/main/cp0-tempo/icon.png", "icon")
        self.write("pool/main/orphan/icon.png", "icon")
        self.commit()
        for head in ("org/packages", "dev/packages"):
            message = self.validate(False, head)
            for pkg in ("cp0-tempo", "orphan"):
                self.assertIn("First release of `" + pkg + "` requires", message)

    def test_existing_listing_and_ownership(self):
        self.write("pool/main/old/meta.json", '{"title":"changed"}')
        self.commit()
        self.validate(True)
        self.assertIn("owned by @dev", self.validate(False, author="admin"))

    def test_mixed_infrastructure_and_listing_changes(self):
        self.write("pool/main/old/icon.png", "icon")
        self.write(".github/workflows/change.yml", "name: test")
        self.commit()
        self.assertIn("may only change files", self.validate(False))

    def test_manifest_is_checked_per_package(self):
        self.write("pool/main/one/one.deb.release.json", "not JSON")
        self.write("pool/main/two/icon.png", "icon")
        self.commit()
        message = self.validate(False)
        self.assertIn("JSON object", message)
        self.assertIn("First release of `two` requires", message)

    def test_owner_can_withdraw(self):
        self.git("rm", "-qr", "pool/main/old")
        self.commit()
        self.validate(True)
