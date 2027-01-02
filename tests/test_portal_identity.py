import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from portal_identity import BOT, VALIDATOR, resolve

REPO = "CardputerZero/packages"


class PortalIdentityTests(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "user": {"login": BOT, "id": 41898282}, "commits": 1, "base": {"ref": "main"},
            "created_at": "2026-12-28T19:51:46Z",
            "head": {"repo": {"full_name": REPO}, "sha": "df735f40",
                     "ref": "publish/travelrouter-zero-1.3.4-1-web-52372725004"},
        }
        self.subject = "publish: travelrouter-zero 1.3.4-1 (all) via developer portal by @bfeliberty"
        self.paths = ["pool/main/travelrouter-zero/meta.json"]
        self.opening = {
            "actor": {"id": 41898282}, "path": VALIDATOR, "head_repository": {"full_name": REPO},
            "head_sha": "df735f40", "head_branch": self.pr["head"]["ref"],
            "created_at": "2026-12-28T19:51:50Z",
        }
        self.run = {
            "repository": {"full_name": REPO}, "event": "repository_dispatch",
            "path": ".github/workflows/process-web-submission.yml", "head_branch": "main",
            "status": "completed", "conclusion": "success",
            "created_at": "2026-12-28T19:51:22Z", "updated_at": "2026-12-28T19:51:50Z",
        }

    def resolve(self):
        def get(path):
            if "/workflows/validate-pr.yml/runs?" in path:
                self.assertIn("head_sha=df735f40", path)
                return {"workflow_runs": [dict(self.opening, actor={"id": 42}), self.opening]}
            self.assertEqual(path, f"repos/{REPO}/actions/runs/52372725004")
            return self.run
        return resolve(self.pr, REPO, self.subject, self.paths, get)

    def test_reopened_2073_uses_original_commit_not_editable_text(self):
        self.pr["body"] = "Submitted by @someone-else via the developer portal."
        self.assertEqual(self.resolve(), "bfeliberty")

    def test_direct_pr_cannot_delegate(self):
        self.pr["user"] = {"login": "someone-else"}
        get = Mock(side_effect=AssertionError)
        self.assertEqual(resolve(self.pr, REPO, self.subject, self.paths, get), "someone-else")

    def test_listing_and_withdrawal(self):
        for kind, detail, suffix, workflow in [
                ("metadata", "store listing", "", "submission"),
                ("unpublish", "1.0~beta", "-1.0_beta", "unpublish")]:
            self.subject = f"{kind}: travelrouter-zero {detail} via developer portal by @bfeliberty"
            self.pr["head"]["ref"] = self.opening["head_branch"] = (
                f"{kind}/travelrouter-zero{suffix}-web-52372725004")
            self.run["path"] = f".github/workflows/process-web-{workflow}.yml"
            self.assertEqual(self.resolve(), "bfeliberty")

    def test_no_delegation_on_mismatch(self):
        for obj, key, value in [
                (self.pr, "commits", 2), (self.pr["head"], "repo", {"full_name": "fork/packages"}),
                (self.pr["user"], "id", 42), (self.opening, "head_sha", "replaced"),
                (self.opening, "actor", {"id": 42}), (self.opening, "head_branch", "other"),
                (self.run, "event", "push"), (self.run, "path", VALIDATOR),
                (self.run, "conclusion", "failure"), (self.run, "head_branch", "dev"),
                (self.run, "updated_at", "2026-12-27T00:00:00Z")]:
            with self.subTest(key=key):
                original, obj[key] = obj[key], value
                with self.assertRaises(ValueError):
                    self.resolve()
                obj[key] = original
        self.paths.append("pool/main/other/meta.json")
        with self.assertRaises(ValueError):
            self.resolve()
