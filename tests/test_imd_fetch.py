#!/usr/bin/env python3
"""imd_fetch tests. No network: requests.get is mocked."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import imd_fetch as F
import requests


class FakeResp:
    def __init__(self, content=b"", headers=None, status=200):
        self.content = content
        self.headers = headers or {}
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")


def gif_validator(r):
    if r.content[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("not a gif")
    if len(r.content) < 100:
        raise ValueError("too small")


class TestImdFetch(unittest.TestCase):
    def setUp(self):
        F._PROXY_CACHE = None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_file = Path(tmp.name) / "imd_last_proxy"
        patcher = mock.patch.object(F, "LAST_PROXY_FILE", self.state_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_direct_success_skips_proxies(self):
        body = b"GIF89a" + b"x" * 200
        calls = []

        def fake_get(url, **kw):
            calls.append(kw)
            return FakeResp(body, {"Content-Type": "image/gif"})

        with mock.patch.object(F.requests, "get", side_effect=fake_get):
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(out, body)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("proxies", calls[0])

    def test_direct_failure_falls_back_to_indian_proxy(self):
        body = b"GIF89a" + b"x" * 200

        def fake_get(url, **kw):
            if "proxies" not in kw:
                raise requests.ConnectionError("timed out (geo blocked)")
            if kw["proxies"]["https"] == "socks5://dead:1080":
                raise requests.ConnectionError("dead proxy")
            return FakeResp(body)

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies", return_value=[]), \
             mock.patch.object(F, "discover_proxies",
                               return_value=["socks5://dead:1080",
                                             "https://good:443"]):
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(out, body)

    def test_priority_proxies_checked_before_discovered(self):
        body = b"GIF89a" + b"x" * 200

        def fake_get(url, **kw):
            if "proxies" not in kw:
                raise requests.ConnectionError("blocked")
            if kw["proxies"]["https"] == "https://priority-dead:443":
                raise requests.ConnectionError("dead")
            return FakeResp(body)

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies",
                               return_value=["https://priority-dead:443",
                                             "https://priority-good:443"]), \
             mock.patch.object(F, "discover_proxies") as discover:
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(out, body)
        discover.assert_not_called()

    def test_discovered_skips_priority_duplicates(self):
        seen = []

        def fake_get(url, **kw):
            if "proxies" not in kw:
                raise requests.ConnectionError("blocked")
            p = kw["proxies"]["https"]
            seen.append(p)
            if p == "https://good:443":
                return FakeResp(b"GIF89a" + b"x" * 200)
            raise requests.ConnectionError("dead")

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies",
                               return_value=["https://shared:443"]), \
             mock.patch.object(F, "discover_proxies",
                               return_value=["https://shared:443",
                                             "https://good:443"]):
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertTrue(out.startswith(b"GIF89a"))
        self.assertEqual(seen.count("https://shared:443"), 1)

    def test_priority_proxy_file_parsing(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         encoding="utf-8") as f:
            f.write("# comment\n\nhttps://good:443\nnot-a-proxy\n"
                    "https://good:443\nsocks4://s:1\n")
            path = Path(f.name)
        try:
            with mock.patch.object(F, "PROXY_PRIORITY_FILE", path):
                self.assertEqual(F.priority_proxies(),
                                 ["https://good:443", "socks4://s:1"])
        finally:
            path.unlink()

    def test_cached_proxy_tried_before_direct(self):
        body = b"GIF89a" + b"x" * 200
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("https://cached:443\n", encoding="utf-8")
        calls = []

        def fake_get(url, **kw):
            calls.append(kw)
            return FakeResp(body)

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies", return_value=["https://p:1"]), \
             mock.patch.object(F, "discover_proxies") as discover:
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(out, body)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["proxies"]["https"], "https://cached:443")
        discover.assert_not_called()

    def test_dead_cached_proxy_falls_back_and_updates_state(self):
        body = b"GIF89a" + b"x" * 200
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("https://dead:443\n", encoding="utf-8")

        def fake_get(url, **kw):
            if "proxies" in kw:
                p = kw["proxies"]["https"]
                if p == "https://dead:443":
                    raise requests.ConnectionError("dead cached")
                if p == "https://new:443":
                    return FakeResp(body)
            raise requests.ConnectionError("blocked")

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies",
                               return_value=["https://dead:443", "https://new:443"]):
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(out, body)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(),
                         "https://new:443")

    def test_direct_success_persists_direct_route(self):
        body = b"GIF89a" + b"x" * 200

        def fake_get(url, **kw):
            if "proxies" in kw:
                raise AssertionError("proxy should not be used")
            return FakeResp(body)

        with mock.patch.object(F.requests, "get", side_effect=fake_get):
            F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(),
                         "direct")

    def test_last_route_roundtrip(self):
        self.assertIsNone(F.load_last_route())
        F.save_last_route("https://good:443")
        self.assertEqual(F.load_last_route(), "https://good:443")
        F.save_last_route("direct")
        self.assertEqual(F.load_last_route(), "direct")
        self.state_file.write_text("garbage\n", encoding="utf-8")
        self.assertIsNone(F.load_last_route())

    def test_invalid_body_from_proxy_is_skipped(self):
        body = b"GIF89a" + b"x" * 200

        def fake_get(url, **kw):
            if "proxies" not in kw:
                raise requests.ConnectionError("blocked")
            if kw["proxies"]["https"] == "https://bad:443":
                return FakeResp(b"<html>blocked</html>")
            return FakeResp(body)

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies", return_value=[]), \
             mock.patch.object(F, "discover_proxies",
                               return_value=["https://bad:443", "https://good:443"]):
            out = F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)
        self.assertEqual(out, body)

    def test_all_fail_raises(self):
        def fake_get(url, **kw):
            raise requests.ConnectionError("dead")

        with mock.patch.object(F.requests, "get", side_effect=fake_get), \
             mock.patch.object(F, "priority_proxies", return_value=[]), \
             mock.patch.object(F, "discover_proxies", return_value=["https://dead:443"]):
            with self.assertRaises(RuntimeError):
                F.get_bytes("https://imd.example/a.gif", {}, validate=gif_validator)

    def test_parse_lines_filters_and_geonode(self):
        lines = F._parse_lines("socks5://1.2.3.4:1080\n\n  \nnot-a-proxy\nhttps://5.6.7.8:443\n")
        self.assertEqual(lines, ["socks5://1.2.3.4:1080", "https://5.6.7.8:443"])
        g = F._parse_geonode('{"data":[{"ip":"1.1.1.1","port":"80","protocols":["http","socks4"]}]}')
        self.assertEqual(g, ["http://1.1.1.1:80", "socks4://1.1.1.1:80"])

    def test_discover_proxies_dedupes_and_orders_by_scheme(self):
        with mock.patch.object(F, "_get_list", side_effect=[
            ["http://b:1", "socks5://c:2"],
            ["https://a:3", "http://b:1"],
            [],
        ]):
            out = F.discover_proxies()
        self.assertEqual(out, ["https://a:3", "socks5://c:2", "http://b:1"])


if __name__ == "__main__":
    unittest.main()
