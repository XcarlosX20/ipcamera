#!/usr/bin/env python3
"""Unit tests for portal_api.py security and recording management."""
import hashlib
import json
import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from urllib import error, request

import portal_api


class TestPortalAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "mediamtx"
        (self.root / "cam1" / "2026-12-12").mkdir(parents=True)
        (self.root / "cam1" / "2026-12-12" / "01-00-00.mp4").write_bytes(b"fake-mp4-data")
        (self.root / "cam1" / "2026-12-12" / "01-15-00.mp4").write_bytes(b"fake-mp4-data-2")
        (self.root / "cam2" / "2026-12-12").mkdir(parents=True)
        (self.root / "cam2" / "2026-12-12" / "02-00-00.mp4").write_bytes(b"cam2-data")

        salt = secrets.token_bytes(16)
        pw_hash = hashlib.scrypt(b"secret-test-pass", salt=salt, n=16384, r=8, p=1, dklen=32)
        self.cfg_path = Path(self.tmp.name) / "admin.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "salt_hex": salt.hex(),
                    "hash_hex": pw_hash.hex(),
                    "session_secret_hex": secrets.token_hex(32),
                    "scrypt_n": 16384,
                    "scrypt_r": 8,
                    "scrypt_p": 1,
                }
            )
        )

        portal_api.RECORDINGS_ROOT = self.root.resolve()
        portal_api.ADMIN_CONFIG_PATH = self.cfg_path
        portal_api.LOGIN_FAILURES.clear()

        self.httpd = portal_api.ThreadingHTTPServer(("127.0.0.1", 0), portal_api.PortalHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _req(self, method, path, data=None, headers=None):
        hdrs = dict(headers or {})
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = request.Request(f"http://127.0.0.1:{self.port}{path}", data=body, headers=hdrs, method=method)
        try:
            with request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers
        except error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8")), e.headers

    def test_public_read_endpoints(self):
        code, data, _ = self._req("GET", "/api/cameras")
        self.assertEqual(code, 200)
        self.assertEqual(len(data["cameras"]), 2)

        code, data, _ = self._req("GET", "/api/recordings/dates?cam=cam1")
        self.assertEqual(code, 200)
        self.assertEqual(data["dates"][0]["date"], "2026-12-12")
        self.assertEqual(data["dates"][0]["clips"], 2)

        code, data, _ = self._req("GET", "/api/recordings?cam=cam1&date=2026-12-12")
        self.assertEqual(code, 200)
        self.assertEqual(len(data["clips"]), 2)

    def test_delete_requires_csrf_and_admin_auth(self):
        # Missing CSRF header -> 403
        code, _, _ = self._req("DELETE", "/api/admin/recording", {"cam": "cam1", "date": "2026-12-12", "file": "01-00-00.mp4"})
        self.assertEqual(code, 403)

        # With CSRF but unauthenticated -> 401
        code, _, _ = self._req(
            "DELETE",
            "/api/admin/recording",
            {"cam": "cam1", "date": "2026-12-12", "file": "01-00-00.mp4"},
            {"X-Requested-With": "camaras-portal"},
        )
        self.assertEqual(code, 401)
        self.assertTrue((self.root / "cam1" / "2026-12-12" / "01-00-00.mp4").exists())

    def test_admin_login_delete_and_path_traversal_blocked(self):
        # Wrong password -> 401
        code, _, _ = self._req("POST", "/api/admin/login", {"password": "wrong"}, {"X-Requested-With": "camaras-portal"})
        self.assertEqual(code, 401)

        # Correct password -> 200 + HttpOnly cookie
        code, data, hdrs = self._req("POST", "/api/admin/login", {"password": "secret-test-pass"}, {"X-Requested-With": "camaras-portal"})
        self.assertEqual(code, 200)
        self.assertTrue(data["authenticated"])
        cookie = hdrs.get("Set-Cookie").split(";")[0]

        # Path traversal attempt -> 404
        code, _, _ = self._req(
            "DELETE",
            "/api/admin/recording",
            {"cam": "cam1", "date": "2026-12-12", "file": "../../../etc/passwd"},
            {"X-Requested-With": "camaras-portal", "Cookie": cookie},
        )
        self.assertEqual(code, 404)

        # Valid file delete -> 200
        code, data, _ = self._req(
            "DELETE",
            "/api/admin/recording",
            {"cam": "cam1", "date": "2026-12-12", "file": "01-00-00.mp4"},
            {"X-Requested-With": "camaras-portal", "Cookie": cookie},
        )
        self.assertEqual(code, 200)
        self.assertFalse((self.root / "cam1" / "2026-12-12" / "01-00-00.mp4").exists())

        # Valid day delete -> 200
        code, data, _ = self._req(
            "DELETE",
            "/api/admin/recording",
            {"cam": "cam2", "date": "2026-12-12"},
            {"X-Requested-With": "camaras-portal", "Cookie": cookie},
        )
        self.assertEqual(code, 200)
        self.assertFalse((self.root / "cam2" / "2026-12-12").exists())

    def test_login_rate_limiting(self):
        for _ in range(5):
            code, _, _ = self._req("POST", "/api/admin/login", {"password": "bad"}, {"X-Requested-With": "camaras-portal"})
            self.assertEqual(code, 401)
        code, _, _ = self._req("POST", "/api/admin/login", {"password": "secret-test-pass"}, {"X-Requested-With": "camaras-portal"})
        self.assertEqual(code, 429)


if __name__ == "__main__":
    unittest.main()
