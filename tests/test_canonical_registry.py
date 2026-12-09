import hashlib
import importlib.util
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import io

spec = importlib.util.spec_from_file_location(
    "canonical_registry",
    Path(__file__).resolve().parents[1] / "oss/wait-canonical-registry.py",
)
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)


class CanonicalRegistryTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.data = b'{"apps":[]}'
        self.marker = {
            "schema_version": 1,
            "packages_sha": "packages",
            "index_sha256": "index",
            "deployment_id": "deployment",
            "registry_sha256": hashlib.sha256(self.data).hexdigest(),
        }

    def get(self):
        return registry.get_registry(
            "packages", "index", "deployment", time.monotonic() + 30
        )

    def test_both_files_use_same_immutable_commit(self):
        with patch.object(registry, "fetch_head", return_value=self.sha) as head, \
                patch.object(registry, "fetch", side_effect=[
                    json.dumps(self.marker).encode(), self.data
                ]) as fetch:
            self.assertEqual(self.get(), self.data)
            head.assert_called_once()
            self.assertEqual(
                [call.args[:2] for call in fetch.call_args_list],
                [(self.sha, "registry-source.json"), (self.sha, "registry.json")],
            )

    def test_wrong_snapshot_is_rejected(self):
        for key in ("packages_sha", "index_sha256", "deployment_id"):
            with self.subTest(key=key):
                marker = dict(self.marker, **{key: "stale"})
                with patch.object(registry, "fetch_head", return_value=self.sha), \
                        patch.object(registry, "fetch", return_value=json.dumps(marker).encode()) as fetch:
                    with self.assertRaises(ValueError):
                        self.get()
                    fetch.assert_called_once()

    def test_corrupt_registry_is_rejected(self):
        with patch.object(registry, "fetch_head", return_value=self.sha), \
                patch.object(registry, "fetch", side_effect=[
                    json.dumps(self.marker).encode(), b"wrong"
                ]):
            with self.assertRaises(ValueError):
                self.get()

    def test_api_auth_not_forwarded_to_raw(self):
        with patch.dict(registry.os.environ, {"GH_TOKEN": "test-token"}), \
                patch.object(registry.urllib.request, "urlopen") as urlopen:
            urlopen.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps({"sha": self.sha}).encode()),
                io.BytesIO(self.data),
            ]
            self.assertEqual(registry.fetch_head(10), self.sha)
            self.assertEqual(registry.fetch(self.sha, "registry.json", 10), self.data)
            api, raw = [call.args[0] for call in urlopen.call_args_list]
            self.assertEqual(api.get_header("Authorization"), "Bearer test-token")
            self.assertIsNone(raw.get_header("Authorization"))
            self.assertIn("/" + self.sha + "/generated/", raw.full_url)

    def test_retries_and_deadline(self):
        with patch.object(registry, "get_registry", side_effect=[ValueError("stale"), self.data]), \
                patch.object(registry.time, "sleep"):
            self.assertEqual(registry.wait_registry("p", "i", "d"), self.data)
        with patch.object(registry, "get_registry", side_effect=ValueError("stale")):
            with self.assertRaises(RuntimeError):
                registry.wait_registry("p", "i", "d", max_wait=0)
