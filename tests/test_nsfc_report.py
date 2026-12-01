#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地模拟官网接口的回归测试：不访问 kd.nsfc.cn，不触发滑块验证。"""
import os
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nsfc_report as nr  # noqa: E402

LAST_PAGE = 3
_LOCK = threading.Lock()
_ISSUED = set()
_USED_TRY_CODES = set()


def make_png(seed: int) -> bytes:
    """生成可被 parse_png 直接嵌入 PDF 的非交错 8bit RGB PNG。"""
    w = h = 32
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # PNG filter type 0
        for x in range(w):
            raw.extend([(x * 7 + y * 13 + seed) % 256,
                        (x * 3 + y * 5) % 256,
                        (x * y + seed) % 256])

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    padding = chunk(b"tEXt", b"pad\x00" + b"x" * 1500)  # 保证 >1000 字节
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + padding
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, obj):
        data = json_dumps(obj)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        fields = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"))
        if self.path == "/api/baseQuery/completeProjectReport":
            try_code = fields.get("tryCode", [None])[0]
            token = fields.get("reportToken", [None])[0]
            index = int(fields.get("index", ["1"])[0])
            with _LOCK:
                if try_code == "TEST-CODE":
                    if try_code in _USED_TRY_CODES:
                        self._json({"code": 460, "message": "验证码错误或已过期",
                                    "data": None})
                        return
                    _USED_TRY_CODES.add(try_code)
                    new_token = "T1"
                elif token == "T0":
                    new_token = "T1"
                elif token and token.startswith("T") and token[1:].isdigit() and token in _ISSUED:
                    new_token = "T" + str(int(token[1:]) + 1)
                else:
                    self._json({"code": 460, "message": "请完成滑块验证后查看报告",
                                "data": None})
                    return
                _ISSUED.add(new_token)
            url = "/report/U1/404" if index > LAST_PAGE else "/report/U1/p%d" % index
            self._json({"code": 200, "message": None,
                        "data": {"url": url, "reportToken": new_token}})
        elif self.path.startswith("/api/baseQuery/conclusionProjectInfo/"):
            self._json({"code": 200, "data": {"projectName": "模拟项目", "ratifyNo": "MOCK-1"}})
        else:
            self.send_error(404)

    def do_HEAD(self):
        if "404" in self.path:
            self.send_response(404)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
        self.end_headers()

    def do_GET(self):
        if self.path == "/verify":
            html = (b"<html><body><script>fetch('/api/baseQuery/completeProjectReport',"
                    b"{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},"
                    b"body:'id=mock&index=1&tryCode=TEST-CODE'});</script></body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if "404" in self.path:
            self.send_response(404)
            self.end_headers()
            return
        blob = make_png(7)
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)


def json_dumps(obj):
    import json
    return json.dumps(obj).encode("utf-8")


class NsfcReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.old = (nr.BASE, nr.REPORT_API, nr.INFO_API)
        base = "http://127.0.0.1:%d" % cls.port
        nr.BASE = base
        nr.REPORT_API = base + "/api/baseQuery/completeProjectReport"
        nr.INFO_API = base + "/api/baseQuery/conclusionProjectInfo"

    @classmethod
    def tearDownClass(cls):
        nr.BASE, nr.REPORT_API, nr.INFO_API = cls.old
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        with _LOCK:
            _ISSUED.clear()
            _USED_TRY_CODES.clear()

    def test_460_raises_verification_required(self):
        client = nr.NsfcClient("MOCKID", timeout=5)
        with self.assertRaises(nr.VerificationRequired):
            client.page_url(1, retries=1)

    def test_reused_try_code_is_rejected(self):
        """模拟真实官网：tryCode 单次有效，重复用会得到 460 验证码错误或已过期。"""
        client = nr.NsfcClient("MOCKID", timeout=5)
        client.try_code = "TEST-CODE"
        self.assertTrue(client.page_url(1, retries=1).endswith("/p1"))
        client.try_code = "TEST-CODE"
        client.report_token = None
        with self.assertRaisesRegex(nr.VerificationRequired, "验证码错误或已过期"):
            client.page_url(2, retries=1)

    def test_download_with_manual_report_token(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "report.pdf")
            args = nr.parse_args([
                "0123456789abcdef0123456789abcdef", "--report-token", "T0", "--no-browser",
                "-o", out, "-w", "1", "-q", "--timeout", "5"])
            # mock 把 T0 当作已验证种子令牌，模拟浏览器捕获到的 reportToken
            self.assertEqual(nr._run(args), 0)
            with open(out, "rb") as fh:
                pdf = fh.read()
            self.assertTrue(pdf.startswith(b"%PDF-1.4"))
            self.assertEqual(pdf.count(b"/Type /Page "), LAST_PAGE)

    def test_browser_captures_report_token(self):
        chrome = r"C:/Program Files/Google/Chrome/Application/chrome.exe"
        if not os.path.exists(chrome):
            self.skipTest("未找到 Chrome，跳过浏览器捕获测试")
        url = "http://127.0.0.1:%d/verify" % self.port
        try:
            code, token = nr.capture_verification_with_browser(
                url, timeout=20, browser=chrome, verbose=False, headless=True)
        except Exception as exc:
            self.skipTest("playwright 或浏览器不可用：%s" % exc)
        self.assertEqual(code, "TEST-CODE")
        self.assertEqual(token, "T1")
        # 用捕获到的 reportToken 直接请求，不应复用已消费的 tryCode
        client = nr.NsfcClient("MOCKID", timeout=5)
        client.report_token = token
        self.assertTrue(client.page_url(1, retries=1).endswith("/p1"))

    def test_full_browser_flow_uses_captured_token(self):
        """浏览器捕获到 reportToken 后，整个下载流程不应再复用已消费的 tryCode。"""
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "report.pdf")
            with mock.patch.object(nr, "capture_verification_with_browser",
                                   return_value=("TEST-CODE", "T0")):
                args = nr.parse_args([
                    "0123456789abcdef0123456789abcdef", "-o", out, "-w", "1",
                    "-q", "--timeout", "5", "--verify-timeout", "5"])
                self.assertEqual(nr._run(args), 0)
            with open(out, "rb") as fh:
                self.assertEqual(fh.read().count(b"/Type /Page "), LAST_PAGE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
