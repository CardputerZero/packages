"""Squash a validated submission, retrying only GitHub's base branch race."""
import subprocess
import sys
import time


def merge(pr, head, *options):
    if not head:
        raise ValueError("Missing validated head commit")
    command = ["gh", "pr", "merge", pr, "--squash", "--match-head-commit", head, *options]
    for delay in (0, 3, 6, 12):
        if delay:
            print(f"::notice::Base branch changed while merging {pr}. Retrying in {delay}s.", flush=True)
            time.sleep(delay)
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(result.stdout, end="", flush=True)
        if result.returncode == 0 or "Base branch was modified." not in result.stdout:
            return result.returncode
    return result.returncode


if __name__ == "__main__":
    sys.exit(merge(*sys.argv[1:]))
