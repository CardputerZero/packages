#!/usr/bin/env python3
"""Project the canonical worldwide registry onto the China OSS mirror."""
from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path
from urllib.parse import quote

RAW_POOL = "https://raw.githubusercontent.com/CardputerZero/packages/main/pool/"
WEB_POOL = "https://github.com/CardputerZero/packages/raw/main/pool/"
SITE = "https://cardputerzero.github.io/"


def parse_packages(path: Path) -> dict:
    packages = {}
    for paragraph in re.split(r"\n\s*\n", path.read_text(encoding="utf-8").strip()):
        fields = {}
        for line in paragraph.splitlines():
            if not line.startswith(" ") and ": " in line:
                key, value = line.split(": ", 1)
                fields[key] = value
        if not fields:
            continue
        package = fields.get("Package", "")
        if not package or package in packages or not fields.get("Version"):
            raise ValueError(f"invalid or duplicate OSS Packages entry: {package!r}")
        packages[package] = fields
    return packages


def mirror_asset(url: str, base: str) -> str:
    for prefix in (RAW_POOL, WEB_POOL):
        if url.startswith(prefix):
            return f"{base}/pool/{url[len(prefix):]}"
    if url.startswith("assets/"):
        return SITE + url
    return url


def project_registry(canonical: dict, packages: dict, excluded: set[str], base: str) -> dict:
    if (canonical.get("schema_version") != 2
            or canonical.get("registry_id") != "cardputerzero-appstore"
            or not isinstance(canonical.get("apps"), list)):
        raise ValueError("invalid canonical worldwide registry")
    base = base.rstrip("/")
    result = copy.deepcopy(canonical)
    result["registry_id"] = "cardputerzero-appstore-cn"
    result["region"] = "CN"
    result["apps"] = []
    seen = set()
    for app in canonical["apps"]:
        package = app["download"]["package"]
        if package in seen:
            raise ValueError(f"duplicate canonical package: {package}")
        seen.add(package)
        if package in excluded:
            continue
        fields = packages.get(package)
        if fields is None:
            raise ValueError(f"canonical package missing in OSS index: {package}")
        download = app["download"]
        expected = (app["version"], download["md5"], download["sha256"], download["size"])
        actual = (fields["Version"], fields["MD5sum"], fields["SHA256"], int(fields["Size"]))
        if expected != actual:
            raise ValueError(f"canonical binary does not match OSS index: {package}")
        filename = fields["Filename"].removeprefix("./")
        if (not filename.startswith(f"pool/main/{package}/")
                or not filename.endswith(".deb") or ".." in filename.split("/")):
            raise ValueError(f"invalid OSS package filename: {filename}")
        entry = copy.deepcopy(app)
        entry["download"]["url"] = f"{base}/{quote(filename, safe='/._+-')}"
        entry["assets"]["icon"] = mirror_asset(entry["assets"]["icon"], base)
        entry["assets"]["screenshots"] = [mirror_asset(url, base) for url in entry["assets"]["screenshots"]]
        entry["icon"] = mirror_asset(entry["icon"], base)
        entry["screenshots"] = [mirror_asset(url, base) for url in entry["screenshots"]]
        result["apps"].append(entry)
    if set(packages) != seen - excluded:
        raise ValueError("OSS index contains packages outside the canonical regional catalog")
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--canonical", type=Path, required=True)
    parser.add_argument("--packages", type=Path, required=True)
    parser.add_argument("--excluded", type=Path, required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = project_registry(
        json.loads(args.canonical.read_text(encoding="utf-8")),
        parse_packages(args.packages),
        set(args.excluded.read_text(encoding="utf-8").splitlines()),
        args.base_url,
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "registry.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Projected canonical registry: {len(result['apps'])} app(s)")


if __name__ == "__main__":
    main()
