import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape


SCRIPT = Path(__file__).with_name("sync-apt-repo.sh")


def crc64(data):
    value = 0xFFFFFFFFFFFFFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xC96C5795D7870F42 if value & 1 else 0)
    return value ^ 0xFFFFFFFFFFFFFFFF


class ObjectHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def object_key(self):
        return unquote(urlsplit(self.path).path).removeprefix("/test-bucket/")

    def error(self, status, code):
        body = f"<Error><Code>{code}</Code><Message>Test failure</Message></Error>".encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("x-oss-request-id", "test-request")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        with self.server.head_lock:
            self.server.head_requests += 1
            self.server.active_heads += 1
            self.server.max_heads = max(self.server.max_heads, self.server.active_heads)
        try:
            time.sleep(self.server.head_delay)
            self.head_object()
        finally:
            with self.server.head_lock:
                self.server.active_heads -= 1

    def head_object(self):
        key = self.object_key()
        if self.server.stat_status or key in self.server.fail_keys:
            self.error(self.server.stat_status or 403, "AccessDenied")
            return
        if key not in self.server.objects:
            self.error(404, "NoSuchKey")
            return
        body = self.server.objects[key]
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", "Thu, 01 Jan 2026 00:00:00 GMT")
        self.send_header("ETag", '"' + hashlib.md5(body).hexdigest().upper() + '"')
        if key not in self.server.without_crc:
            self.send_header("x-oss-hash-crc64ecma", str(crc64(body)))
        self.send_header("x-oss-object-type", "Normal")
        self.end_headers()

    def do_GET(self):
        key = self.object_key()
        if urlsplit(self.path).path == "/test-bucket/":
            if self.server.list_status:
                self.error(self.server.list_status, "AccessDenied")
                return
            query = parse_qs(urlsplit(self.path).query)
            prefix = query.get("prefix", [""])[0]
            marker = query.get("marker", [""])[0]
            keys = sorted(k for k in self.server.objects if k.startswith(prefix) and k > marker)
            page = keys[:self.server.page_size]
            truncated = len(page) < len(keys)
            contents = "".join(f"<Contents><Key>{escape(k)}</Key><Size>{len(self.server.objects[k])}</Size>"
                               f'<ETag>"{hashlib.md5(self.server.objects[k]).hexdigest().upper()}"</ETag>'
                               "<LastModified>2026-01-01T00:00:00.000Z</LastModified>"
                               "<StorageClass>Standard</StorageClass></Contents>" for k in page)
            body = (f"<ListBucketResult><Name>test-bucket</Name><Prefix>{escape(prefix)}</Prefix>"
                    f"<Marker>{escape(marker)}</Marker><NextMarker>{escape(page[-1] if truncated else '')}</NextMarker>"
                    f"<IsTruncated>{str(truncated).lower()}</IsTruncated>{contents}</ListBucketResult>").encode()
            self.server.list_requests += 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.server.stat_status:
            self.error(self.server.stat_status, "AccessDenied")
        elif key not in self.server.objects:
            self.error(404, "NoSuchKey")
        elif urlsplit(self.path).query == "acl":
            body = (b"<AccessControlPolicy><Owner><ID>test-owner</ID></Owner>"
                    b"<AccessControlList><Grant>private</Grant></AccessControlList>"
                    b"</AccessControlPolicy>")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif not urlsplit(self.path).query:
            body = self.server.objects[key]
            self.head_object()
            self.wfile.write(body)
        else:
            self.error(400, "InvalidArgument")

    def do_DELETE(self):
        key = self.object_key()
        if self.server.delete_status:
            self.error(self.server.delete_status, "AccessDenied")
            return
        self.server.objects.pop(key, None)
        self.server.deletes.append(key)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_PUT(self):
        key = self.object_key()
        if self.headers.get("Transfer-Encoding") == "chunked":
            chunks = []
            while size := int(self.rfile.readline().split(b";")[0], 16):
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            self.rfile.readline()
            body = b"".join(chunks)
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.server.fail_after == len(self.server.uploads):
            self.error(403, "AccessDenied")
            return
        self.server.objects[key] = body
        self.server.uploads.append(key)
        self.server.without_crc.discard(key)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.send_header("ETag", '"' + hashlib.md5(body).hexdigest().upper() + '"')
        self.send_header("x-oss-hash-crc64ecma", str(crc64(body)))
        self.end_headers()


class SyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binary = os.environ.get("OSSUTIL_TEST_BINARY") or shutil.which("ossutil")
        if not binary:
            raise RuntimeError("Set OSSUTIL_TEST_BINARY to an ossutil 1.7.7 executable")
        cls.binary = str(Path(binary).resolve())

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "public"
        self.write("dists/stable/Release", b"Release fixture\n")
        self.write("dists/stable/main/binary-arm64/Packages", b"")
        self.write("pool/main/example/example_1.0_arm64.deb", b"package-v1")
        self.write("pool/main/example/meta.json", b'{"title": "Example"}\n')
        self.write("pool/main/example/screenshots/with space.png", b"image-v1")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ObjectHandler)
        self.server.objects = {}
        self.server.uploads = []
        self.server.without_crc = set()
        self.server.stat_status = None
        self.server.fail_keys = set()
        self.server.head_lock = threading.Lock()
        self.server.active_heads = 0
        self.server.head_requests = 0
        self.server.max_heads = 0
        self.server.head_delay = 0
        self.server.fail_after = None
        self.server.list_status = None
        self.server.delete_status = None
        self.server.deletes = []
        self.server.page_size = 1000
        self.server.list_requests = 0
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        config = self.root / "ossutil.config"
        config.write_text(
            "[Credentials]\n"
            "language=EN\n"
            f"endpoint=http://127.0.0.1:{self.server.server_port}\n"
            "accessKeyID=test-key\n"
            "accessKeySecret=test-secret\n"
        )
        wrapper = self.root / "bin/ossutil"
        wrapper.parent.mkdir()
        wrapper.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = hash ]; then\n'
            '  exec "$OSSUTIL_TEST_BINARY" "$@"\n'
            'fi\n'
            'exec "$OSSUTIL_TEST_BINARY" -c "$OSSUTIL_TEST_CONFIG" "$@"\n'
        )
        wrapper.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{wrapper.parent}:{os.environ['PATH']}",
            "OSSUTIL_TEST_BINARY": self.binary,
            "OSSUTIL_TEST_CONFIG": str(config),
            "OSS_SYNC_ENABLED": "true",
            "OSS_PUBLIC_DIR": str(self.source),
            "OSS_BUCKET": "test-bucket",
            "OSS_PREFIX": "packages",
            "OSS_ENDPOINT": "oss-eu-central-1.aliyuncs.com",
        }

    def write(self, relative, content):
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def run_sync(self, success=True):
        result = subprocess.run(
            ["bash", str(SCRIPT)], env=self.env, cwd=self.root,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def test_stats_only_sync_downloads_updates_and_verifies_one_object(self):
        key = "packages/cn/registry.json"
        cn = {"schema_version": 2, "registry_id": "cardputerzero-appstore-cn", "region": "CN",
              "generated_at": "2026-12-21T12:00:00Z", "apps": []}
        self.server.objects[key] = json.dumps(cn).encode()
        stats = {"schema_version": 1, "scope": "since_rollout", "as_of": "2026-12-21T13:00:00Z"}
        world = dict(cn, registry_id="cardputerzero-appstore", install_stats=stats)
        world.pop("region")
        path = self.root / "worldwide.json"
        path.write_text(json.dumps(world))
        for _ in range(2):
            result = subprocess.run(
                ["python3", str(SCRIPT.with_name("sync_install_stats.py").resolve()), str(path)],
                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.uploads, [key])
        self.assertEqual(json.loads(self.server.objects[key]), dict(cn, install_stats=stats))

    def test_parallel_checks_respect_worker_limit_and_publish_metadata_last(self):
        for i in range(8):
            self.write(f"pool/main/example/extra-{i}.png", b"image")
        for path in self.source.rglob("*"):
            if path.is_file():
                self.server.objects["packages/" + path.relative_to(self.source).as_posix()] = b"previous content"
        self.server.head_delay = 0.05
        self.env["OSS_SYNC_WORKERS"] = "3"
        self.run_sync()
        self.assertGreater(self.server.max_heads, 1)
        self.assertLessEqual(self.server.max_heads, 3)
        uploads = self.server.uploads
        pool_positions = [i for i, key in enumerate(uploads) if "/pool/" in key]
        metadata_positions = [i for i, key in enumerate(uploads) if "/pool/" not in key]
        self.assertLess(max(pool_positions), min(metadata_positions))
        self.assertLess(uploads.index("packages/dists/stable/main/binary-arm64/Packages"),
                        uploads.index("packages/dists/stable/Release"))

    def test_one_pool_failure_prevents_all_catalog_publication(self):
        self.server.objects["packages/pool/main/example/meta.json"] = b"previous content"
        self.server.fail_keys.add("packages/pool/main/example/meta.json")
        self.run_sync(success=False)
        self.assertFalse(any("/pool/" not in key for key in self.server.uploads))

    def test_invalid_worker_limit_uploads_nothing(self):
        self.env["OSS_SYNC_WORKERS"] = "0"
        self.run_sync(success=False)
        self.assertEqual(self.server.uploads, [])

    def test_unchanged_content_is_skipped_after_mtime_changes(self):
        self.assertEqual(crc64(b"123456789"), 0x995DC9BBDF1939FA)
        self.run_sync()
        self.assertEqual(len(self.server.uploads), 5)
        self.server.uploads.clear()
        for path in self.source.rglob("*"):
            if path.is_file():
                os.utime(path, (2000000000, 2000000000))
        self.run_sync()
        self.assertEqual(self.server.uploads, [])

    def test_same_size_content_change_is_uploaded(self):
        self.run_sync()
        self.server.uploads.clear()
        self.write("pool/main/example/example_1.0_arm64.deb", b"package-v2")
        self.run_sync()
        key = "packages/pool/main/example/example_1.0_arm64.deb"
        self.assertEqual(self.server.uploads, [key])
        self.assertEqual(self.server.objects[key], b"package-v2")

    def test_verified_inventory_avoids_pool_head_requests_and_detects_remote_drift(self):
        self.env["OSS_SYNC_STATE"] = str(self.root / "cache.json")
        self.run_sync()  # upload
        self.run_sync()  # CRC-verify newly uploaded objects
        self.server.uploads.clear()
        self.server.head_requests = 0
        result = self.run_sync()
        self.assertIn("OSS pool verified cache hits: 3/3", result.stdout)
        self.assertEqual(self.server.head_requests, 2)  # only catalog metadata
        self.assertEqual(self.server.uploads, [])

        key = "packages/pool/main/example/example_1.0_arm64.deb"
        self.server.objects[key] = b"package-X"  # same size, different ETag
        self.server.head_requests = 0
        self.run_sync()
        self.assertEqual(self.server.uploads, [key])
        self.assertEqual(self.server.objects[key], b"package-v1")
        self.assertGreater(self.server.head_requests, 2)

    def test_new_file_and_missing_remote_object_are_uploaded(self):
        self.run_sync()
        self.server.uploads.clear()
        missing = "packages/pool/main/example/meta.json"
        del self.server.objects[missing]
        self.write("pool/main/example/new.png", b"new image")
        self.run_sync()
        self.assertCountEqual(self.server.uploads, [missing, "packages/pool/main/example/new.png"])

    def test_remote_stat_failure_stops_sync(self):
        self.server.stat_status = 403
        self.run_sync(success=False)
        self.assertEqual(self.server.uploads, [])

    def test_retry_skips_files_uploaded_before_failure(self):
        self.server.fail_after = 1
        self.run_sync(success=False)
        completed = set(self.server.objects)
        self.assertEqual(len(completed), 1)
        self.server.fail_after = None
        self.server.uploads.clear()
        self.run_sync()
        self.assertEqual(len(self.server.objects), 5)
        self.assertEqual(len(self.server.uploads), 4)
        self.assertTrue(completed.isdisjoint(self.server.uploads))

    def test_object_without_crc_is_uploaded_once(self):
        self.run_sync()
        self.server.uploads.clear()
        key = "packages/pool/main/example/example_1.0_arm64.deb"
        self.server.without_crc.add(key)
        self.run_sync()
        self.assertEqual(self.server.uploads, [key])
        self.server.uploads.clear()
        self.run_sync()
        self.assertEqual(self.server.uploads, [])

    def test_empty_prefix_uses_default_and_empty_file_is_skipped(self):
        self.env["OSS_PREFIX"] = ""
        self.run_sync()
        key = "packages/dists/stable/main/binary-arm64/Packages"
        self.assertIn(key, self.server.objects)
        self.assertEqual(self.server.objects[key], b"")
        self.server.uploads.clear()
        self.run_sync()
        self.assertEqual(self.server.uploads, [])

    def test_disabled_sync_uploads_nothing(self):
        self.env["OSS_SYNC_ENABLED"] = "false"
        self.run_sync()
        self.assertEqual(self.server.objects, {})

    def test_withdrawal_removes_only_stale_pool_objects_without_reupload(self):
        self.run_sync()
        self.server.uploads.clear()
        self.server.objects["os-list.json"] = b"outside repository"
        self.server.objects["packages/pool-backup/keep.deb"] = b"outside managed pool"
        self.server.objects["packages/other-repository/keep.deb"] = b"outside managed pool"
        stale = "packages/pool/main/retired/old with space.deb"
        self.server.objects[stale] = b"withdrawn"
        self.run_sync()
        self.assertEqual(self.server.deletes, [stale])
        self.assertEqual(self.server.uploads, [])
        self.assertIn("os-list.json", self.server.objects)
        self.assertIn("packages/pool-backup/keep.deb", self.server.objects)
        self.assertIn("packages/other-repository/keep.deb", self.server.objects)

    def test_empty_pool_clears_managed_objects_only(self):
        self.run_sync()
        self.server.objects["os-list.json"] = b"keep"
        shutil.rmtree(self.source / "pool")
        self.server.uploads.clear()
        self.run_sync()
        self.assertFalse(any(k.startswith("packages/pool/") for k in self.server.objects))
        self.assertEqual(self.server.uploads, [])
        self.assertIn("os-list.json", self.server.objects)

    def test_listing_failure_stops_before_upload_or_delete(self):
        self.server.list_status = 403
        self.run_sync(success=False)
        self.assertEqual(self.server.uploads, [])
        self.assertEqual(self.server.deletes, [])

    def test_deletion_failure_stops_before_catalog_publication_and_can_retry(self):
        stale = "packages/pool/main/retired/old.deb"
        self.server.objects[stale] = b"withdrawn"
        self.server.delete_status = 403
        self.run_sync(success=False)
        self.assertEqual(self.server.uploads, [])
        self.assertIn(stale, self.server.objects)
        self.server.delete_status = None
        self.run_sync()
        self.assertNotIn(stale, self.server.objects)
        self.assertEqual(len(self.server.uploads), 5)

    def test_paginated_listing_keeps_current_and_removes_stale_objects(self):
        self.run_sync()
        self.server.uploads.clear()
        stale = [f"packages/pool/main/retired/{i}.deb" for i in range(3)]
        self.server.objects.update(dict.fromkeys(stale, b"withdrawn"))
        self.server.page_size = 2
        self.server.list_requests = 0
        self.run_sync()
        self.assertCountEqual(self.server.deletes, stale)
        self.assertEqual(self.server.uploads, [])
        self.assertEqual(self.server.list_requests, 3)

    def test_cn_filter_preserves_source_and_excludes_blocked_package(self):
        self.env["OSS_ENDPOINT"] = "https://oss-cn-shenzhen.aliyuncs.com"
        for package, allowed in (("example", True), ("blocked", False)):
            staging = self.root / f"deb-{package}"
            (staging / "DEBIAN").mkdir(parents=True)
            (staging / "DEBIAN/control").write_text(
                f"Package: {package}\nVersion: 1.0\nArchitecture: arm64\n"
                "Maintainer: Test <test@example.org>\nDescription: Test package\n"
            )
            destination = self.source / f"pool/main/{package}/{package}_1.0_arm64.deb"
            destination.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["dpkg-deb", "--build", str(staging), str(destination)],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.write(f"pool/main/{package}/meta.json",
                       json.dumps({"title": package, "region": {"CN": allowed}}).encode())
        apps = []
        for package in ("example", "blocked"):
            data = (self.source / f"pool/main/{package}/{package}_1.0_arm64.deb").read_bytes()
            apps.append({
                "uuid": f"stable-{package}",
                "version": "1.0",
                "published_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-02T00:00:00Z",
                "risk_flags": [],
                "download": {
                    "package": package, "url": "https://global.test/example.deb",
                    "md5": hashlib.md5(data).hexdigest(),
                    "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                },
                "icon": "", "screenshots": [],
                "assets": {"icon": "", "screenshots": []},
            })
        canonical = self.root / "canonical.json"
        canonical.write_text(json.dumps({
            "schema_version": 2, "registry_id": "cardputerzero-appstore", "apps": apps,
        }))
        self.env["OSS_CANONICAL_REGISTRY"] = str(canonical)
        self.run_sync()
        self.assertTrue((self.source / "pool/main/blocked/meta.json").is_file())
        self.assertFalse(any("/blocked/" in key for key in self.server.objects))
        packages = self.server.objects["packages/dists/stable/main/binary-arm64/Packages"]
        self.assertIn(b"Package: example", packages)
        self.assertNotIn(b"Package: blocked", packages)
        registry = json.loads(self.server.objects["packages/cn/registry.json"])
        self.assertEqual([app["download"]["package"] for app in registry["apps"]], ["example"])
        self.assertEqual(registry["apps"][0]["uuid"], "stable-example")
        self.assertEqual(registry["apps"][0]["published_at"], apps[0]["published_at"])


if __name__ == "__main__":
    unittest.main()
