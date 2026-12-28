"""apk_file_server_mcp 客户端测试：本地 mock HTTP 服务器，完全离线。"""

from __future__ import annotations

import hashlib
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from apk_file_server_mcp.client import (
    ENV_BASE_URL,
    ApkFileClient,
    ApkFileError,
    parse_build_meta,
)

ROWS = [
    # (文件名, 大小文本, 日期文本, 实际内容长度)
    ("DemoApp_1.16.0_123_ServerT_release_202612281013.apk", "2.0 KiB", "Mon, 28 Dec 2026 02:20:41 GMT", 2048),
    ("DemoApp_1.15.0_122_Product_release_202612191839.apk", "1.0 KiB", "Sat, 19 Dec 2026 10:36:48 GMT", 1024),
    ("DemoApp_1.15.0_122_Product_release_202612191841.aab", "0.5 KiB", "Sat, 19 Dec 2026 10:44:00 GMT", 512),
    ("ChatApp-8.44.0-362-202612281153-Aptoide-release.apk", "3.0 KiB", "Mon, 28 Dec 2026 03:59:00 GMT", 3072),
    ("ChatApp-8.44.0-362-202612281153-Aptoide-release.png", "0.1 KiB", "Mon, 28 Dec 2026 03:59:00 GMT", 100),
    ("MediaApp1.21.0_27_Abroad_release_202612221000.apk", "1.0 KiB", "Tue, 22 Dec 2026 10:00:00 GMT", 1024),
    ("MediaApp-1.21.0-202612231733-Abroad-release.aab", "1.0 KiB", "Wed, 23 Dec 2026 09:36:00 GMT", 1024),
    ("1. Optimized the game interface for easier voice i.txt", "0.1 KiB", "Sat, 19 Dec 2026 11:06:47 GMT", 70),
    ("ip_config.html", "0.1 KiB", "Mon, 19 Oct 2026 09:43:19 GMT", 80),
    ("big.txt", "300.0 KiB", "Mon, 19 Oct 2026 09:43:19 GMT", 300 * 1024),
    ("bad.apk", "2.0 KiB", "Mon, 19 Oct 2026 09:43:19 GMT", 10),
    ("._DemoApp_1.16.0_123_ServerT_release_202612281013.apk", "4.0 KiB", "Mon, 28 Dec 2026 02:50:39 GMT", 4),
]

TEXT_CONTENT = b"1. Optimized the game.\n2. Added CP.\n"


def build_listing(files: dict[str, bytes]) -> bytes:
    rows = []
    for name, size_text, date_text, _ in ROWS:
        quoted = urllib.parse.quote(name)
        rows.append(
            "<tr>\n"
            f'<td align="left">&nbsp;&nbsp;\n'
            f'<a href="/apks/{quoted}"><tt>{name}</tt></a></td>\n'
            f'<td align="right"><tt>{size_text}</tt></td>\n'
            f'<td align="right"><tt>{date_text}</tt></td>\n'
            "</tr>"
        )
    body = (
        '<html><body><table width="100%">'
        "<tr><td>文件名</td><td>大小</td><td>最后修改</td></tr>"
        + "".join(rows)
        + "</table></body></html>"
    )
    return body.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - 静默测试日志
        return

    def do_GET(self):  # noqa: N802
        path = urllib.parse.unquote(self.path)
        if path in ("/apks/", "/apks"):
            body = self.server.listing
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        name = path.removeprefix("/apks/")
        data = self.server.payloads.get(name)
        if data is None:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def server():
    payloads = {}
    for name, _size, _date, length in ROWS:
        if name == "bad.apk":
            payloads[name] = b"short"
        elif name.endswith(".txt") and name.startswith("1. "):
            payloads[name] = TEXT_CONTENT
        elif name == "big.txt":
            payloads[name] = b"big" * 10
        elif name == "ip_config.html":
            payloads[name] = b"<html>ip</html>"
        else:
            payloads[name] = b"x" * length
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.listing = build_listing(payloads)
    httpd.payloads = payloads
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/apks/", payloads
    finally:
        httpd.shutdown()
        httpd.server_close()


def make_client(base_url, tmp_path):
    return ApkFileClient(base_url=base_url, download_root=str(tmp_path), timeout=5)


def test_list_files_parses_and_filters(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    res = client.list_files()
    names = [f["name"] for f in res["files"]]
    assert "._DemoApp_1.16.0_123_ServerT_release_202612281013.apk" not in names
    assert "1. Optimized the game interface for easier voice i.txt" in names
    assert res["total_files"] == len(ROWS) - 1
    assert res["files"][0]["mtime_utc"] == "2026-12-28 03:59 UTC"
    by_name = {f["name"]: f for f in res["files"]}
    assert by_name["ChatApp-8.44.0-362-202612281153-Aptoide-release.apk"]["url"].endswith(
        "/apks/ChatApp-8.44.0-362-202612281153-Aptoide-release.apk"
    )

    only_demo = client.list_files(app="demoApp", ext="apk")
    assert [f["name"] for f in only_demo["files"]] == [
        "DemoApp_1.16.0_123_ServerT_release_202612281013.apk",
        "DemoApp_1.15.0_122_Product_release_202612191839.apk",
    ]
    limited = client.list_files(limit=2)
    assert limited["count"] == 2 and len(limited["files"]) == 2


def test_latest_builds(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    res = client.latest_builds()
    by_app = {b["app"]: b for b in res["builds"]}
    assert by_app["DemoApp"]["name"] == "DemoApp_1.16.0_123_ServerT_release_202612281013.apk"
    assert by_app["DemoApp"]["version"] == "1.16.0"
    assert by_app["DemoApp"]["build"] == "123"
    assert by_app["DemoApp"]["channel"] == "ServerT"
    assert by_app["MediaApp"]["ext"] == "apk"
    assert by_app["ChatApp"]["channel"] == "Aptoide"

    with_aab = client.latest_builds(include_aab=True)
    by_app_aab = {b["app"]: b for b in with_aab["builds"]}
    assert by_app_aab["MediaApp"]["ext"] == "aab"

    one = client.latest_builds(apps="DemoApp,Nope")
    assert [b["app"] for b in one["builds"]] == ["DemoApp"]
    assert one["missing_apps"] == ["nope"]


def test_missing_base_url_env(monkeypatch):
    monkeypatch.delenv(ENV_BASE_URL, raising=False)
    with pytest.raises(ApkFileError, match=ENV_BASE_URL):
        ApkFileClient()


def test_parse_build_meta():
    assert parse_build_meta("Sample2.42.0_144_Abroad_release_202612251720.apk") == {
        "version": "2.42.0",
        "build": "144",
        "channel": "Abroad",
    }
    assert parse_build_meta("Mystery41.apk") == {"version": None, "build": None, "channel": None}


def test_get_file_info_and_related(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    info = client.get_file_info("ChatApp-8.44.0-362-202612281153-Aptoide-release.apk")
    assert info["size_bytes"] == 3072
    assert info["related"] == ["ChatApp-8.44.0-362-202612281153-Aptoide-release.png"]
    with pytest.raises(ApkFileError, match="没有文件"):
        client.get_file_info("nope.apk")
    with pytest.raises(ApkFileError, match="不合法"):
        client.get_file_info("../etc/passwd")


def test_read_text_file(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    res = client.read_text_file("1. Optimized the game interface for easier voice i.txt")
    assert "Added CP" in res["content"]
    assert res["truncated"] is False
    truncated = client.read_text_file(
        "1. Optimized the game interface for easier voice i.txt", max_chars=100
    )
    assert truncated["truncated"] is False  # 内容不足 100 字符
    with pytest.raises(ApkFileError, match="不是文本文件"):
        client.read_text_file("ChatApp-8.44.0-362-202612281153-Aptoide-release.png")
    with pytest.raises(ApkFileError, match="超过文本读取上限"):
        client.read_text_file("big.txt")


def test_download_file(server, tmp_path):
    base, payloads = server
    client = make_client(base, tmp_path)
    name = "DemoApp_1.15.0_122_Product_release_202612191839.apk"
    res = client.download_file(name)
    target = tmp_path / name
    assert res["status"] == "downloaded"
    assert res["path"] == str(target)
    assert res["bytes"] == 1024
    assert target.read_bytes() == payloads[name]
    assert res["sha256"] == hashlib.sha256(payloads[name]).hexdigest()

    again = client.download_file(name)
    assert again["status"] == "exists"
    assert again["sha256"] == res["sha256"]

    sub = client.download_file(name, dest_dir="sub")
    assert sub["status"] == "downloaded"
    assert (tmp_path / "sub" / name).exists()

    with pytest.raises(ApkFileError, match="不在允许的下载根目录"):
        client.download_file(name, dest_dir="../outside")
    with pytest.raises(ApkFileError, match="不在允许的下载根目录"):
        client.download_file(name, dest_dir="/etc")

    # 目标已存在但大小不符时拒绝覆盖
    other = tmp_path / "sub" / "DemoApp_1.16.0_123_ServerT_release_202612281013.apk"
    other.write_bytes(b"tiny")
    with pytest.raises(ApkFileError, match="大小不符"):
        client.download_file(other.name, dest_dir="sub")

    # 服务器内容与目录列表大小不符：中止并清理 .part 临时文件
    with pytest.raises(ApkFileError, match="下载大小与目录列表不符"):
        client.download_file("bad.apk")
    assert not (tmp_path / "bad.apk").exists()
    assert not list(tmp_path.glob(".*.part.*"))
