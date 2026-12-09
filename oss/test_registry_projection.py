#!/usr/bin/env python3
"""Registry projection and exact-source handoff regression tests."""
import copy
import hashlib
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


projector = load("generate-registry")
wait = load("wait-canonical-registry")


def app(package):
    icon = f"{projector.RAW_POOL}main/{package}/icon.png"
    shots = [f"{projector.RAW_POOL}main/{package}/screenshots/a%20b.png"]
    return {
        "uuid": f"stable-{package}",
        "version": "1.0",
        "published_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-12-01T00:00:00Z",
        "risk_flags": ["illustrative-flag"],
        "future_field": {"preserve": True},
        "icon": icon, "screenshots": shots,
        "assets": {"icon": icon, "screenshots": shots},
        "download": {"package": package, "url": "https://global.test/a.deb",
                     "md5": "abc", "sha256": "def", "size": 10},
    }


def fields(package):
    return {"Package": package, "Version": "1.0", "MD5sum": "abc",
            "SHA256": "def", "Size": "10", "Filename": f"pool/main/{package}/a.deb"}


def registry(*apps):
    return {"schema_version": 2, "registry_id": "cardputerzero-appstore",
            "generated_at": "2026-12-01T00:00:00Z", "apps": list(apps)}


class ProjectionTests(unittest.TestCase):
    def test_projection_preserves_all_metadata_filters_and_rewrites_urls(self):
        source = registry(app("example"), app("blocked"))
        original = copy.deepcopy(source)
        cn = projector.project_registry(source, {"example": fields("example")},
                                        {"blocked"}, "https://cn.test/packages/")
        self.assertEqual(source, original)
        self.assertEqual(cn["registry_id"], "cardputerzero-appstore-cn")
        self.assertEqual(cn["region"], "CN")
        self.assertEqual(cn["generated_at"], source["generated_at"])
        self.assertEqual(len(cn["apps"]), 1)
        entry = cn["apps"][0]
        expected = copy.deepcopy(source["apps"][0])
        expected["download"]["url"] = "https://cn.test/packages/pool/main/example/a.deb"
        expected["icon"] = expected["assets"]["icon"] = "https://cn.test/packages/pool/main/example/icon.png"
        expected["screenshots"] = expected["assets"]["screenshots"] = [
            "https://cn.test/packages/pool/main/example/screenshots/a%20b.png"]
        self.assertEqual(entry, expected)

    def test_refuses_mismatched_binary_or_partial_catalog(self):
        source = registry(app("example"))
        bad = {**fields("example"), "SHA256": "incorrect"}
        with self.assertRaisesRegex(ValueError, "binary does not match"):
            projector.project_registry(source, {"example": bad}, set(), "https://cn.test")
        with self.assertRaisesRegex(ValueError, "missing"):
            projector.project_registry(source, {}, set(), "https://cn.test")
        with self.assertRaisesRegex(ValueError, "outside"):
            projector.project_registry(source, {"example": fields("example"), "extra": fields("extra")},
                                       set(), "https://cn.test")

    def test_empty_catalog_and_external_assets(self):
        result = projector.project_registry(registry(), {}, set(), "https://cn.test")
        self.assertEqual(result["apps"], [])
        self.assertEqual(projector.mirror_asset("https://external.test/icon.png", "https://cn.test"),
                         "https://external.test/icon.png")
        self.assertEqual(projector.mirror_asset("assets/icon.png", "https://cn.test"),
                         "https://cardputerzero.github.io/assets/icon.png")

    def test_duplicate_packages_refused(self):
        source = registry(app("example"), app("example"))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            projector.project_registry(source, {"example": fields("example")}, set(), "https://cn.test")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Packages"
            path.write_text("Package: example\nVersion: 1.0\n\nPackage: example\nVersion: 2.0\n")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                projector.parse_packages(path)


class ExactSourceTests(unittest.TestCase):
    def test_registry_must_match_dispatch_and_content_hash(self):
        body = b'{"apps":[]}'
        marker = {
            "schema_version": 1,
            "packages_sha": "commit",
            "index_sha256": "index",
            "deployment_id": "123-1",
            "registry_sha256": hashlib.sha256(body).hexdigest(),
        }
        with patch.object(wait, "fetch_head", return_value="a" * 40), \
             patch.object(wait, "fetch", side_effect=[json.dumps(marker).encode(), body]):
            self.assertEqual(wait.get_registry("commit", "index", "123-1", time.monotonic() + 5), body)
        with patch.object(wait, "fetch_head", return_value="a" * 40), \
             patch.object(wait, "fetch", return_value=json.dumps(marker).encode()) as mocked:
            with self.assertRaisesRegex(ValueError, "not yet"):
                wait.get_registry("commit", "index", "123-2", time.monotonic() + 5)
            self.assertEqual(mocked.call_count, 1)
        with patch.object(wait, "fetch_head", return_value="a" * 40), \
             patch.object(wait, "fetch", side_effect=[json.dumps(marker).encode(), b"wrong"]):
            with self.assertRaisesRegex(ValueError, "do not match"):
                wait.get_registry("commit", "index", "123-1", time.monotonic() + 5)

    def test_wait_retries_stale_snapshot(self):
        with patch.object(wait, "get_registry", side_effect=[ValueError("old snapshot"), b"new"]), \
             patch.object(wait.time, "sleep"):
            self.assertEqual(wait.wait_registry("commit", "index", "id", max_wait=5), b"new")


if __name__ == "__main__":
    unittest.main()
