#!/usr/bin/env python3
"""Wait for the canonical registry committed for this exact deployment."""
import argparse
import hashlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path

REPO = "CardputerZero/cardputerzero.github.io"
API = f"https://api.github.com/repos/{REPO}/commits/main"
BASE = f"https://raw.githubusercontent.com/{REPO}"


def fetch_head(timeout):
    headers = {
        "Accept": "application/vnd.github+json",
        "Cache-Control": "no-cache",
        "User-Agent": "cz-canonical-registry",
    }
    token = os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(API, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        sha = json.load(response).get("sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid canonical registry commit SHA")
    return sha


def fetch(commit_sha, name, timeout):
    request = urllib.request.Request(
        f"{BASE}/{commit_sha}/generated/{name}",
        headers={"User-Agent": "cz-canonical-registry"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def get_registry(packages_sha, index_sha256, deployment_id, deadline):
    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("canonical registry deadline reached")
        return min(15, seconds)
    commit_sha = fetch_head(remaining())
    marker = json.loads(fetch(commit_sha, "registry-source.json", remaining()))
    expected = {
        "schema_version": 1,
        "packages_sha": packages_sha,
        "index_sha256": index_sha256,
        "deployment_id": deployment_id,
    }
    if any(marker.get(key) != value for key, value in expected.items()):
        raise ValueError("canonical registry has not yet been generated for this deployment")
    data = fetch(commit_sha, "registry.json", remaining())
    if hashlib.sha256(data).hexdigest() != marker.get("registry_sha256"):
        raise ValueError("canonical registry and source marker do not match")
    return data


def wait_registry(packages_sha, index_sha256, deployment_id, max_wait=420, interval=5):
    deadline = time.monotonic() + max_wait
    while True:
        try:
            return get_registry(packages_sha, index_sha256, deployment_id, deadline)
        except (OSError, ValueError, AttributeError) as exc:
            print(f"Waiting for canonical registry: {exc}", flush=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("canonical registry did not become available; refusing OSS sync") from exc
            time.sleep(min(interval, remaining))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--packages-sha", required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = wait_registry(args.packages_sha, args.index_sha256, args.deployment_id)
    args.out.write_bytes(data)
    print("Verified canonical registry for exact package deployment")


if __name__ == "__main__":
    main()
