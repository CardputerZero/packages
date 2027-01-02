"""Audit open package PRs. Only the three validation labels are managed here."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

GRACE = timedelta(minutes=10)
LABELS = {
    "validation:missing": ("d73a4a", "No check for the current head. Inspect conflicts and workflow triggers."),
    "validation:approval": ("fbca04", "Review changed files and approve the pending workflow if appropriate."),
    "validation:report": ("e99695", "Validation finished without feedback. Inspect Comment Package Validation."),
}
PORTAL = "Portal duplicate awaiting approval"
QUERY = """
query($owner:String!, $name:String!, $endCursor:String) {
  repository(owner:$owner, name:$name) {
    pullRequests(first:25, after:$endCursor, states:OPEN, baseRefName:"main") {
      pageInfo { hasNextPage endCursor }
      nodes {
        number createdAt updatedAt headRefOid headRefName headRepository { nameWithOwner }
        author { login }
        labels(first:100) { nodes { name } }
        files(first:50) { nodes { path } pageInfo { hasNextPage } }
        comments(last:15) { nodes { author { login } createdAt body } pageInfo { hasPreviousPage } }
        commits(last:1) { nodes { commit {
          oid checkSuites(last:20) { nodes {
            createdAt updatedAt status conclusion
            workflowRun { databaseId runAttempt event file { path } }
          } }
        } } }
      }
    }
  }
}
"""


def gh(*args):
    raw = subprocess.check_output(["gh", "api", *args])
    return json.loads(raw) if raw else None


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def reported(comments, sha, check):
    run = check["workflowRun"]
    marker = f"<!-- package-validation:{sha}:{run['databaseId']}:{run['runAttempt']} -->"
    for comment in comments:
        if (comment.get("author") or {}).get("login") != "github-actions":
            continue
        body = comment["body"].strip()
        if body.endswith(marker):
            return True
        # Pre-marker comments must still be from this attempt, not an older push.
        if ("<!-- package-validation:" not in body and comment["createdAt"] >= check["updatedAt"]
                and body.startswith(("## ✅ Package Validation Passed", "## ❌ Package Validation Failed"))):
            return True
    return False


def classify(pr, repo, now, api=gh):
    endpoint = f"repos/{repo}"
    number, sha = pr["number"], pr["headRefOid"]
    files = pr["files"]
    if not any(f["path"].startswith("pool/") for f in files["nodes"]):
        if not files["pageInfo"]["hasNextPage"]:
            return None
        pages = api(f"{endpoint}/pulls/{number}/files?per_page=100", "--paginate", "--slurp")
        if not any(f["filename"].startswith("pool/") for page in pages for f in page):
            return None
    commit = pr["commits"]["nodes"][-1]["commit"]
    if commit["oid"] != sha:
        raise ValueError(f"Inconsistent head on #{number}")
    checks = []
    for check in commit["checkSuites"]["nodes"]:
        run = check["workflowRun"]
        if (run and run["event"] == "pull_request" and check["createdAt"] >= pr["createdAt"]
                and (run["file"] or {}).get("path") == ".github/workflows/validate-pr.yml"):
            checks.append(check)
    if not checks:
        # A push can carry an old commit. Give recent PR activity a grace
        # period even if the commit's author date is days in the past.
        if now - timestamp(pr["updatedAt"]) < GRACE:
            return "grace"
        return "validation:missing"
    check = max(checks, key=lambda c: (c["createdAt"], c["workflowRun"]["databaseId"]))
    if check["conclusion"] == "ACTION_REQUIRED":
        # Portal submissions already ran the portal checks. Show duplicate
        # approval prompts separately rather than tagging every portal PR.
        if ((pr["author"] or {}).get("login") == "github-actions"
                and (pr["headRepository"] or {}).get("nameWithOwner") == repo
                and re.fullmatch(r"(publish|metadata|unpublish)/.+-web-[0-9]+", pr["headRefName"])):
            return PORTAL
        return "validation:approval"
    if check["status"] != "COMPLETED":
        return None
    if now - timestamp(check["updatedAt"]) < GRACE:
        return None
    comments = pr["comments"]
    if reported(comments["nodes"], sha, check):
        return None
    if comments["pageInfo"]["hasPreviousPage"]:
        since = quote(check["createdAt"], safe="")
        pages = api(f"{endpoint}/issues/{number}/comments?since={since}&per_page=100", "--paginate", "--slurp")
        older = [dict(c, author={"login": "github-actions"}, createdAt=c["created_at"])
                 for page in pages for c in page if (c.get("user") or {}).get("id") == 41898282]
        if reported(older, sha, check):
            return None
    return "validation:report"


def update_labels(repo, pr, state, known, api=gh):
    existing = {item["name"] for item in pr["labels"]["nodes"]} & LABELS.keys()
    desired = {state} if state in LABELS else set()
    if state == "grace" or existing == desired:
        return
    endpoint = f"repos/{repo}"
    current = api(f"{endpoint}/pulls/{pr['number']}")
    if current["state"] != "open" or current["head"]["sha"] != pr["headRefOid"]:
        return
    path = f"{endpoint}/issues/{pr['number']}/labels"
    for label in desired - existing:
        if label not in known:
            color, description = LABELS[label]
            api(f"{endpoint}/labels", "-f", f"name={label}", "-f", f"color={color}",
                "-f", f"description={description}")
            known.add(label)
        api(path, "-F", f"labels[]={label}")
    for label in existing - desired:
        api(f"{path}/{quote(label, safe='')}", "-X", "DELETE")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="sync only validation labels")
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    owner, name = repo.split("/")
    pages = gh("graphql", "--paginate", "--slurp", "-f", f"query={QUERY}",
               "-F", f"owner={owner}", "-F", f"name={name}")
    prs = [p for page in pages for p in page["data"]["repository"]["pullRequests"]["nodes"]]
    now = datetime.now(timezone.utc)
    results = [(pr, classify(pr, repo, now)) for pr in prs]
    lines = [f"### Validation audit · {len(prs)} open pull requests targeting main"]
    for state in [*LABELS, PORTAL]:
        numbers = [pr["number"] for pr, result in results if result == state]
        links = ", ".join(f"[#{n}](https://github.com/{repo}/pull/{n})" for n in numbers)
        lines.append(f"- **{state}** ({len(numbers)}) {links}")
        if numbers and state in LABELS:
            print(f"::warning::{state} {numbers}. {LABELS[state][1]}")
    summary = "\n".join(lines)
    print(summary)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(summary + "\n")
    if args.apply:
        known = {item["name"] for page in gh(f"repos/{repo}/labels?per_page=100", "--paginate", "--slurp")
                 for item in page}
        for pr, state in results:
            update_labels(repo, pr, state, known)


if __name__ == "__main__":
    main()
