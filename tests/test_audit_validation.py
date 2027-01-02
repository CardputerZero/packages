from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from audit_validation import PORTAL, classify, update_labels

REPO = "CardputerZero/packages"
NOW = datetime(2027, 1, 3, 1, 30, tzinfo=timezone.utc)
START = "2027-01-03T01:00:00Z"
END = "2027-01-03T01:01:00Z"


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.check = {
            "createdAt": START, "updatedAt": END, "status": "COMPLETED", "conclusion": "FAILURE",
            "workflowRun": {"event": "pull_request", "databaseId": 123, "runAttempt": 2,
                            "file": {"path": ".github/workflows/validate-pr.yml"}},
        }
        self.suites = [self.check]
        self.comments = []
        self.pr = {
            "number": 2066, "headRefOid": "abcd", "createdAt": START, "updatedAt": END,
            "headRefName": "feature", "headRepository": {"nameWithOwner": "dev/packages"},
            "author": {"login": "dev"}, "labels": {"nodes": [{"name": "review"}]},
            "files": {"nodes": [{"path": "pool/main/gamepad-mapper/meta.json"}],
                      "pageInfo": {"hasNextPage": False}},
            "commits": {"nodes": [{"commit": {"oid": "abcd", "checkSuites": {"nodes": self.suites}}}]},
            "comments": {"nodes": self.comments, "pageInfo": {"hasPreviousPage": False}},
        }

    def state(self):
        return classify(self.pr, REPO, NOW)

    def test_missing_2066_after_grace_and_only_for_pool_changes(self):
        self.suites.clear()
        self.assertEqual(self.state(), "validation:missing")
        self.pr["updatedAt"] = "2027-01-03T01:21:00Z"
        self.assertEqual(self.state(), "grace")
        self.pr["files"]["nodes"][0]["path"] = ".github/scripts/foo.py"
        self.assertIsNone(self.state())

    def test_approval_2162_is_not_missing_and_portal_is_separate(self):
        self.check["conclusion"] = "ACTION_REQUIRED"
        self.assertEqual(self.state(), "validation:approval")
        self.pr.update(author={"login": "github-actions"}, headRefName="publish/aa-1-web-10")
        self.assertEqual(self.state(), "validation:approval")
        self.pr["headRepository"]["nameWithOwner"] = REPO
        self.assertEqual(self.state(), PORTAL)

    def test_comment_must_match_head_run_attempt_and_bot(self):
        self.assertEqual(self.state(), "validation:report")
        comment = {"author": {"login": "github-actions"}, "createdAt": END}
        for tag in ("old:123:2", "abcd:122:2", "abcd:123:1", "abcd:123:2"):
            comment["body"] = f"## ❌ Package Validation Failed\n<!-- package-validation:{tag} -->"
            self.comments[:] = [comment]
            self.assertEqual(self.state(), None if tag == "abcd:123:2" else "validation:report")
        comment["author"]["login"] = "dev"
        self.assertEqual(self.state(), "validation:report")

    def test_legacy_feedback_must_not_predate_check(self):
        self.comments.append({"author": {"login": "github-actions"}, "createdAt": START,
                              "body": "## ✅ Package Validation Passed"})
        self.assertEqual(self.state(), "validation:report")
        self.comments[0]["createdAt"] = END
        self.assertIsNone(self.state())

    def test_unrelated_suites_recent_completion_and_live_runs(self):
        self.suites.append(dict(self.check, createdAt=END, status="IN_PROGRESS", conclusion=None))
        self.assertIsNone(self.state())
        self.suites.pop()
        self.check["updatedAt"] = "2027-01-03T01:23:00Z"
        self.assertIsNone(self.state())
        self.check["workflowRun"]["file"]["path"] = "other.yml"
        self.assertEqual(self.state(), "validation:missing")

    def test_label_writes_are_scoped_idempotent_and_head_guarded(self):
        api = Mock(return_value={"state": "open", "head": {"sha": "other"}})
        label = "validation:missing"
        update_labels(REPO, self.pr, label, set(), api)
        self.assertEqual(api.call_count, 1)
        api.return_value["head"]["sha"] = "abcd"
        api.reset_mock()
        update_labels(REPO, self.pr, label, {label}, api)
        self.assertEqual(api.call_count, 2)
        self.assertIn(f"labels[]={label}", api.call_args.args)
        self.pr["labels"]["nodes"].append({"name": label})
        api.reset_mock()
        update_labels(REPO, self.pr, label, {label}, api)
        api.assert_not_called()
        update_labels(REPO, self.pr, None, {label}, api)
        api.assert_called_with(f"repos/{REPO}/issues/2066/labels/validation%3Amissing", "-X", "DELETE")
