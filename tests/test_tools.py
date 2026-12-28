"""工具层测试：用 FakeFileServerClient 验证参数转发与 ToolError 封装。"""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from tomcat_file_server_mcp import tools
from tomcat_file_server_mcp.client import FileServerError
from tomcat_file_server_mcp.tools import (
    download_file,
    get_file_info,
    list_files,
    read_text_file,
    search_files,
)


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def list_files(self, path="", ext="", name_contains="", limit=0):
        self.calls.append(("list_files", path, ext, name_contains, limit))
        return {"total_entries": 1, "count": 1, "files": [], "directories": []}

    def search_files(self, query="", ext="", path="", max_depth=3, limit=50):
        self.calls.append(("search_files", query, ext, path, max_depth, limit))
        return {"count": 0, "files": [], "errors": []}

    def get_file_info(self, path):
        self.calls.append(("get_file_info", path))
        if path == "missing.bin":
            raise FileServerError("目录里没有文件 'missing.bin'")
        return {"path": path}

    def read_text_file(self, path, max_chars=20000):
        self.calls.append(("read_text_file", path, max_chars))
        return {"path": path, "content": "ok"}

    def download_file(self, path, dest_dir=""):
        self.calls.append(("download_file", path, dest_dir))
        return {"status": "downloaded", "path": path}


@pytest.fixture()
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(tools, "_client", client)
    return client


def test_tools_delegate(fake):
    assert list_files(path="sub", ext="zip", name_contains="rel", limit=3)["count"] == 1
    assert search_files(query="log", ext="txt", path="logs", max_depth=2, limit=10)["count"] == 0
    assert get_file_info("a.bin")["path"] == "a.bin"
    assert read_text_file("a.txt", max_chars=500)["content"] == "ok"
    assert download_file("a.bin", dest_dir="tmp")["status"] == "downloaded"
    assert fake.calls == [
        ("list_files", "sub", "zip", "rel", 3),
        ("search_files", "log", "txt", "logs", 2, 10),
        ("get_file_info", "a.bin"),
        ("read_text_file", "a.txt", 500),
        ("download_file", "a.bin", "tmp"),
    ]


def test_business_error_becomes_tool_error(fake):
    with pytest.raises(ToolError, match="目录里没有文件"):
        get_file_info("missing.bin")
