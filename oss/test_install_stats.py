import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import sync_install_stats as sync
from test_registry_projection import app, fields, projector, registry


class InstallStatsTests(unittest.TestCase):
    def setUp(self):
        self.world = registry(app("blocked"), app("listed"))
        self.cn = projector.project_registry(self.world, {"listed": fields("listed")},
                                             {"blocked"}, "https://cn.test/packages")
        self.world["install_stats"] = {"schema_version": 1, "as_of": "2026-12-21T12:00:00Z",
                                       "scope": "since_rollout"}
        self.world["apps"][0]["install_count"] = 81
        self.world["apps"][1]["install_count"] = 12

    def test_changes_only_counts_and_snapshot(self):
        expected = copy.deepcopy(self.cn)
        expected["install_stats"] = self.world["install_stats"]
        expected["apps"][0]["install_count"] = 12
        self.assertTrue(sync.update_stats(self.world, self.cn))
        self.assertEqual(self.cn, expected)
        self.assertFalse(sync.update_stats(self.world, self.cn))
        self.world["install_stats"] = dict(self.world["install_stats"], as_of="2026-12-21T12:00:00.123Z")
        self.world["apps"][1]["install_count"] = 0
        self.assertTrue(sync.update_stats(self.world, self.cn))
        self.assertEqual(self.cn["apps"][0]["install_count"], 0)

    def test_older_sample_never_overwrites_newer_counts(self):
        self.cn["install_stats"] = dict(self.world["install_stats"], as_of="2026-12-21T12:01:00Z")
        self.cn["apps"][0]["install_count"] = 15
        self.assertFalse(sync.update_stats(self.world, self.cn))
        self.assertEqual(self.cn["apps"][0]["install_count"], 15)

    def test_rejects_incompatible_or_incomplete_data_before_upload(self):
        for change in (
            lambda w: w.update(generated_at="other"),
            lambda w: w.update(registry_id="mock"),
            lambda w: w.pop("install_stats"),
            lambda w: w["install_stats"].update(as_of="invalid"),
            lambda w: w["apps"].pop(),
            lambda w: w["apps"].append(w["apps"][1]),
            lambda w: w["apps"][1].update(version="2"),
            lambda w: w["apps"][1]["download"].update(sha256="other"),
            lambda w: w["apps"][1].pop("install_count"),
            lambda w: w["apps"][1].update(install_count=True),
            lambda w: w["apps"][1].update(install_count=-1),
        ):
            world = copy.deepcopy(self.world)
            change(world)
            with self.subTest(world=world), self.assertRaises(ValueError):
                sync.update_stats(world, self.cn)

    def test_verification_detects_stale_readback(self):
        def read_stale(op, flag, src, dst):
            if src == "remote":
                Path(dst).write_text(json.dumps(self.cn))
        with patch.object(sync, "command", side_effect=read_stale), self.assertRaisesRegex(RuntimeError, "verification"):
            sync.sync(self.world, "remote")
