"""Resolve only the original, bot-created portal commit. Never trust PR text."""
from datetime import datetime
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlencode

BOT = "github-actions[bot]"
VALIDATOR = ".github/workflows/validate-pr.yml"


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", path]))


def resolve(pr, repo, subject, paths, get=api):
    # An ordinary submitter cannot opt into delegation by copying a branch,
    # commit message, manifest, or PR body.
    if pr["user"]["login"] != BOT:
        return pr["user"]["login"]
    head = pr["head"]
    if not (pr["user"]["id"] == 41898282 and pr["base"]["ref"] == "main"
            and head["repo"]["full_name"] == repo and pr["commits"] == 1):
        raise ValueError("expected a single same-repository portal commit")

    match = re.fullmatch(r"(publish|metadata|unpublish)/(.+)-web-([0-9]+)", head["ref"])
    if not match:
        raise ValueError("unrecognized portal branch")
    kind, name, run_id = match.groups()
    identity = re.fullmatch(
        rf"{kind}: ([a-z0-9][a-z0-9.+-]+) (.+) via developer portal by @([a-zA-Z0-9-]{{1,39}})",
        subject)
    if not identity:
        raise ValueError("unrecognized portal commit")
    pkg, detail, login = identity.groups()
    if kind == "metadata":
        expected = pkg if detail == "store listing" else None
    else:
        version = detail.split(" ")[0]
        expected = pkg + "-" + re.sub(r"[~:]", "_", version)
    if name != expected or not paths or not all(p.startswith(f"pool/main/{pkg}/") for p in paths):
        raise ValueError("portal submission does not match the changed package")

    # GitHub records the originating actor even after a maintainer re-runs
    # the check. Require the bot's opening event on this exact SHA, not the
    # latest human-triggered check on a possibly replaced branch.
    root = f"repos/{repo}/actions"
    query = urlencode({"event": "pull_request", "head_sha": head["sha"], "per_page": 100})
    runs = get(f"{root}/workflows/validate-pr.yml/runs?{query}")["workflow_runs"]
    opened = datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))
    if not any(r["actor"]["id"] == 41898282 and r["path"] == VALIDATOR
               and r["head_repository"]["full_name"] == repo
               and r["head_branch"] == head["ref"] and r["head_sha"] == head["sha"]
               and 0 <= (datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
                         - opened).total_seconds() <= 300 for r in runs):
        raise ValueError("no original GitHub Actions check for this portal commit")

    workflow = "unpublish" if kind == "unpublish" else "submission"
    for attempt in range(4):
        run = get(f"{root}/runs/{run_id}")
        if run["status"] != "in_progress" or attempt == 3:
            break
        time.sleep(5)
    if not (run["path"] == f".github/workflows/process-web-{workflow}.yml"
            and run["event"] == "repository_dispatch" and run["head_branch"] == "main"
            and run["repository"]["full_name"] == repo and run["conclusion"] == "success"
            and run["created_at"] <= pr["created_at"] <= run["updated_at"]):
        raise ValueError("portal workflow did not confirm this submission")
    return login


if __name__ == "__main__":
    with open(os.environ["GITHUB_EVENT_PATH"]) as event:
        pr = json.load(event)["pull_request"]
    sha = pr["head"]["sha"]
    try:
        subject = subprocess.check_output(["git", "show", "-s", "--format=%s", sha], text=True).strip()
        paths = subprocess.check_output(
            ["git", "diff", "--no-renames", "--name-only", sha + "^", sha], text=True).splitlines()
        print(resolve(pr, os.environ["GITHUB_REPOSITORY"], subject, paths))
    except (KeyError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot verify portal identity: {exc}")
