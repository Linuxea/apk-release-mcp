"""tomcat_file_server_mcp 客户端测试：本地 mock HTTP 服务器，完全离线。"""

from __future__ import annotations

import hashlib
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tomcat_file_server_mcp.client import (
    ENV_BASE_URL,
    FileServerClient,
    FileServerError,
    parse_size_bytes,
)

# 每个目录的行：name / size_text / date_text / kind / payload_len
DIRS = {
    "": [
        ("release-2.0.0.zip", "1.0 KiB", "Tue, 29 Dec 2026 03:00:00 GMT", "file", 1024),
        ("release-1.0.0.zip", "2.0 KiB", "Mon, 28 Dec 2026 03:00:00 GMT", "file", 2048),
        ("release-1.0.0.png", "0.1 KiB", "Mon, 28 Dec 2026 03:00:00 GMT", "file", 100),
        ("notes.txt", "0.1 KiB", "Sun, 27 Dec 2026 03:00:00 GMT", "file", 40),
        ("data.json", "0.1 KiB", "Sat, 26 Dec 2026 03:00:00 GMT", "file", 20),
        ("big.txt", "300.0 KiB", "Fri, 25 Dec 2026 03:00:00 GMT", "file", 300 * 1024),
        ("bad.bin", "2.0 KiB", "Thu, 24 Dec 2026 03:00:00 GMT", "file", 10),
        ("binary.txt", "0.1 KiB", "Wed, 23 Dec 2026 03:00:00 GMT", "file", 7),
        ("sub", "-", "Mon, 28 Dec 2026 04:00:00 GMT", "dir", 0),
        ("._junk.zip", "4.0 KiB", "Mon, 28 Dec 2026 05:00:00 GMT", "file", 4),
    ],
    "sub": [
        ("nested.txt", "0.1 KiB", "Tue, 22 Dec 2026 03:00:00 GMT", "file", 30),
        ("archive.tar.gz", "1.0 KiB", "Mon, 21 Dec 2026 03:00:00 GMT", "file", 1024),
        ("deep", "-", "Tue, 22 Dec 2026 04:00:00 GMT", "dir", 0),
    ],
    "sub/deep": [
        ("leaf.txt", "0.1 KiB", "Sun, 20 Dec 2026 03:00:00 GMT", "file", 12),
    ],
}

TEXT_PAYLOADS = {
    "notes.txt": b"hello notes from mock server\n",
    "data.json": b'{"ok": true}',
    "binary.txt": b"abc\x00def",
    "sub/nested.txt": (b"nested note content\n" * 5)[:100],
    "sub/deep/leaf.txt": b"leaf content",
}


def build_listing(rel_dir: str) -> bytes:
    base = "/files/" + (f"{rel_dir}/" if rel_dir else "")
    rows = [
        # 父目录链接（Tomcat 子目录里会出现），解析时应跳过
        '<tr><td align="left">&nbsp;&nbsp;\n'
        f'<a href="{base}../"><tt>../</tt></a></td>'
        '<td align="right"><tt>-</tt></td>'
        '<td align="right"><tt>Mon, 28 Dec 2026 04:00:00 GMT</tt></td></tr>'
    ]
    for name, size_text, date_text, kind, _ in DIRS[rel_dir]:
        display = name + ("/" if kind == "dir" else "")
        href = urllib.parse.quote(base + display)
        rows.append(
            "<tr>\n"
            f'<td align="left">&nbsp;&nbsp;\n'
            f'<a href="{href}"><tt>{display}</tt></a></td>\n'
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
        if path.startswith("/files/"):
            rel = path[len("/files/") :].rstrip("/")
            if rel in self.server.listings and (path.endswith("/") or rel in self.server.listings):
                if not path.endswith("/") and rel != "":
                    # 文件或未带斜杠目录：优先匹配文件
                    pass
                else:
                    body = self.server.listings[rel]
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html;charset=UTF-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
            data = self.server.payloads.get(rel)
            if data is not None:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"not found")


@pytest.fixture()
def server():
    payloads = {}
    for rel_dir, rows in DIRS.items():
        for name, _size, _date, kind, length in rows:
            if kind != "file":
                continue
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name == "bad.bin":
                payloads[rel] = b"short"
            elif rel in TEXT_PAYLOADS:
                payloads[rel] = TEXT_PAYLOADS[rel]
            elif name == "big.txt":
                payloads[rel] = b"big" * 10  # 目录列表声明 300 KiB，读取前就会被大小拦截
            else:
                payloads[rel] = b"x" * length
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.listings = {rel: build_listing(rel) for rel in DIRS}
    httpd.payloads = payloads
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/files/", payloads
    finally:
        httpd.shutdown()
        httpd.server_close()


def make_client(base_url, tmp_path):
    return FileServerClient(base_url=base_url, download_root=str(tmp_path), timeout=5)


def test_parse_size_bytes():
    assert parse_size_bytes("206845.0 KiB") == 206845 * 1024
    assert parse_size_bytes("-") == 0


def test_list_files_parses_and_filters(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    res = client.list_files()
    names = [f["name"] for f in res["files"]]
    assert "._junk.zip" not in names
    assert names[0] == "release-2.0.0.zip"
    assert [d["name"] for d in res["directories"]] == ["sub"]
    assert res["total_entries"] == len(DIRS[""]) - 1
    by_name = {f["name"]: f for f in res["files"]}
    assert by_name["release-2.0.0.zip"]["url"] == base + "release-2.0.0.zip"

    zips = client.list_files(ext="zip")
    assert [f["name"] for f in zips["files"]] == [
        "release-2.0.0.zip",
        "release-1.0.0.zip",
    ]
    filtered = client.list_files(name_contains="NOTES")
    assert [f["name"] for f in filtered["files"]] == ["notes.txt"]
    assert filtered["directories"] == []
    dirs = client.list_files(name_contains="sub")
    assert [d["name"] for d in dirs["directories"]] == ["sub"]
    assert client.list_files(limit=2)["count"] == 2


def test_list_subdirectory_and_reject_traversal(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    sub = client.list_files(path="/sub/")
    assert sub["path"] == "sub"
    assert [f["name"] for f in sub["files"]] == ["nested.txt", "archive.tar.gz"]
    assert [d["path"] for d in sub["directories"]] == ["sub/deep"]

    with pytest.raises(FileServerError, match="不能包含 .."):
        client.list_files(path="../outside")
    with pytest.raises(FileServerError, match="不能包含 .."):
        client.list_files(path="sub/../../etc")
    with pytest.raises(FileServerError, match="请使用 / 分隔"):
        client.list_files(path="sub\\deep")


def test_search_files(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    found = client.search_files(query="leaf", max_depth=2)
    assert [f["path"] for f in found["files"]] == ["sub/deep/leaf.txt"]
    shallow = client.search_files(query="leaf", max_depth=1)
    assert shallow["files"] == []
    nested = client.search_files(query="nested")
    assert [f["path"] for f in nested["files"]] == ["sub/nested.txt"]
    zips = client.search_files(ext="zip", max_depth=0, limit=1)
    assert zips["truncated"] is True
    assert zips["count"] == 1 and zips["files"][0]["name"] == "release-2.0.0.zip"


def test_get_file_info_and_related(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    info = client.get_file_info("release-1.0.0.zip")
    assert info["size_bytes"] == 2048
    assert info["related"] == ["release-1.0.0.png"]
    sub_info = client.get_file_info("sub/nested.txt")
    assert sub_info["path"] == "sub/nested.txt"
    with pytest.raises(FileServerError, match="没有文件"):
        client.get_file_info("nope.txt")
    with pytest.raises(FileServerError, match="是目录"):
        client.get_file_info("sub")
    with pytest.raises(FileServerError, match="不能包含 .."):
        client.get_file_info("../etc/passwd")


def test_read_text_file(server, tmp_path):
    base, _ = server
    client = make_client(base, tmp_path)
    res = client.read_text_file("notes.txt")
    assert "hello notes" in res["content"]
    assert res["truncated"] is False
    nested = client.read_text_file("sub/nested.txt", max_chars=100)
    assert "nested note" in nested["content"]
    with pytest.raises(FileServerError, match="不是支持的文本类型"):
        client.read_text_file("release-2.0.0.zip")
    with pytest.raises(FileServerError, match="超过文本读取上限"):
        client.read_text_file("big.txt")
    with pytest.raises(FileServerError, match="NUL"):
        client.read_text_file("binary.txt")


def test_download_file(server, tmp_path):
    base, payloads = server
    client = make_client(base, tmp_path)
    name = "release-1.0.0.zip"
    res = client.download_file(name)
    target = tmp_path / name
    assert res["status"] == "downloaded"
    assert res["path"] == str(target)
    assert res["bytes"] == 2048
    assert target.read_bytes() == payloads[name]
    assert res["sha256"] == hashlib.sha256(payloads[name]).hexdigest()

    again = client.download_file(name)
    assert again["status"] == "exists"
    assert again["sha256"] == res["sha256"]

    nested = client.download_file("sub/nested.txt", dest_dir="out")
    assert nested["status"] == "downloaded"
    assert nested["remote_path"] == "sub/nested.txt"
    assert (tmp_path / "out" / "nested.txt").exists()

    with pytest.raises(FileServerError, match="不在允许的下载根目录"):
        client.download_file(name, dest_dir="../outside")
    with pytest.raises(FileServerError, match="不在允许的下载根目录"):
        client.download_file(name, dest_dir="/etc")

    other = tmp_path / "out" / "release-2.0.0.zip"
    other.write_bytes(b"tiny")
    with pytest.raises(FileServerError, match="大小不符"):
        client.download_file("release-2.0.0.zip", dest_dir="out")

    with pytest.raises(FileServerError, match="下载大小与目录列表不符"):
        client.download_file("bad.bin")
    assert not (tmp_path / "bad.bin").exists()
    assert not list(tmp_path.glob(".*.part.*"))


def test_missing_base_url_env(monkeypatch):
    monkeypatch.delenv(ENV_BASE_URL, raising=False)
    with pytest.raises(FileServerError, match=ENV_BASE_URL):
        FileServerClient()
