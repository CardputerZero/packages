"""Copy a newer install snapshot into the already published China catalog."""
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from oss_command import command


def timestamp(stats):
    if (not isinstance(stats, dict) or stats.get("schema_version") != 1
            or stats.get("scope") != "since_rollout"
            or not isinstance(stats.get("as_of"), str) or not stats["as_of"].endswith("Z")):
        raise ValueError("invalid install_stats")
    return datetime.fromisoformat(stats["as_of"][:-1] + "+00:00")


def index_apps(registry, registry_id):
    if (registry.get("schema_version") != 2 or registry.get("registry_id") != registry_id
            or not isinstance(registry.get("apps"), list)):
        raise ValueError(f"invalid {registry_id} registry")
    apps = {}
    for app in registry["apps"]:
        package = app["download"]["package"]
        if not package or package in apps:
            raise ValueError(f"missing or duplicate package: {package}")
        apps[package] = app
    return apps


def update_stats(worldwide, cn):
    source = index_apps(worldwide, "cardputerzero-appstore")
    target = index_apps(cn, "cardputerzero-appstore-cn")
    if cn.get("region") != "CN" or not cn.get("generated_at") or cn["generated_at"] != worldwide["generated_at"]:
        raise ValueError("different catalogs, wait for a full package deployment")

    stats = worldwide.get("install_stats")
    as_of = timestamp(stats)
    if "install_stats" in cn and timestamp(cn["install_stats"]) >= as_of:
        return False

    # Only iterate existing CN listings. Region exclusions and local URLs stay authoritative.
    counts = {}
    for package, app in target.items():
        original = source.get(package)
        if (not original or original["version"] != app["version"]
                or original["download"]["sha256"] != app["download"]["sha256"]):
            raise ValueError(f"mismatched package: {package}")
        count = original.get("install_count")
        if type(count) is not int or count < 0:
            raise ValueError(f"invalid install count for {package}")
        counts[package] = count

    cn["install_stats"] = stats
    for package, app in target.items():
        app["install_count"] = counts[package]
    return True


def sync(worldwide, remote):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "registry.json"
        command("cp", "-f", remote, str(path))
        cn = json.loads(path.read_bytes())
        if not update_stats(worldwide, cn):
            print("CN install stats already current or newer")
            return
        data = (json.dumps(cn, indent=2, ensure_ascii=False) + "\n").encode()
        path.write_bytes(data)
        command("cp", "-f", str(path), remote)
        check = Path(directory) / "verified.json"
        command("cp", "-f", remote, str(check))
        if check.read_bytes() != data:
            raise RuntimeError("CN registry verification failed after upload")
        print(f"Verified {len(cn['apps'])} CN apps as of {cn['install_stats']['as_of']}")


if __name__ == "__main__":
    bucket = os.environ["OSS_BUCKET"]
    prefix = os.environ["OSS_PREFIX"].strip("/")
    sync(json.loads(Path(sys.argv[1]).read_bytes()), f"oss://{bucket}/{prefix}/cn/registry.json")
