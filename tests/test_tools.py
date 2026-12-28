"""工具层测试：用 FakeApkFileClient 验证参数转发与 ToolError 封装。"""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from apk_file_server_mcp import tools
from apk_file_server_mcp.client import ApkFileError
from apk_file_server_mcp.tools import (
    download_file,
    get_file_info,
    latest_builds,
    list_files,
    read_text_file,
)


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def list_files(self, app="", ext="", limit=0):
        self.calls.append(("list_files", app, ext, limit))
        return {"total_files": 1, "count": 1, "files": []}

    def latest_builds(self, apps="", include_aab=False):
        self.calls.append(("latest_builds", apps, include_aab))
        return {"count": 0, "builds": [], "missing_apps": []}

    def get_file_info(self, name):
        self.calls.append(("get_file_info", name))
        if name == "missing.apk":
            raise ApkFileError("目录里没有文件 'missing.apk'")
        return {"name": name}

    def read_text_file(self, name, max_chars=20000):
        self.calls.append(("read_text_file", name, max_chars))
        return {"name": name, "content": "ok"}

    def download_file(self, name, dest_dir=""):
        self.calls.append(("download_file", name, dest_dir))
        return {"status": "downloaded", "name": name}


@pytest.fixture()
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(tools, "_client", client)
    return client


def test_tools_delegate(fake):
    assert list_files(app="DemoApp", ext="apk", limit=3)["count"] == 1
    assert latest_builds(apps="DemoApp", include_aab=True)["count"] == 0
    assert get_file_info("a.apk")["name"] == "a.apk"
    assert read_text_file("a.txt", max_chars=500)["content"] == "ok"
    assert download_file("a.apk", dest_dir="tmp")["status"] == "downloaded"
    assert fake.calls == [
        ("list_files", "DemoApp", "apk", 3),
        ("latest_builds", "DemoApp", True),
        ("get_file_info", "a.apk"),
        ("read_text_file", "a.txt", 500),
        ("download_file", "a.apk", "tmp"),
    ]


def test_business_error_becomes_tool_error(fake):
    with pytest.raises(ToolError, match="目录里没有文件"):
        get_file_info("missing.apk")
