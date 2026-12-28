"""协议层离线自测：不出进程、不打真实 APK 文件服务器。

用 SDK v2 的内存 Client 直连 MCPServer，分别以两种协议模式验证：
- auto（默认）：2026-07-28 新协议（server/discover 路径）
- legacy：initialize 握手（老客户端路径）

验证点：工具清单（apkfile_ 前缀）、风险注解、参数描述、业务错误转 isError。
用法：uv run python scripts/protocol_test.py
"""

from __future__ import annotations

import asyncio
import sys

from mcp import Client

from apk_file_server_mcp import tools
from apk_file_server_mcp.client import ApkFileError
from apk_file_server_mcp.tools import mcp

EXPECTED_TOOLS = {
    "apkfile_list_files",
    "apkfile_latest_builds",
    "apkfile_get_file_info",
    "apkfile_read_text_file",
    "apkfile_download_file",
}

fails: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (f"  | {detail[:200]}" if not cond else ""))
    if not cond:
        fails.append(name)


class _ErrClient:
    def list_files(self, **kwargs):
        raise ApkFileError("模拟目录页面结构异常")

    def latest_builds(self, **kwargs):
        raise ApkFileError("模拟目录页面结构异常")

    def get_file_info(self, name):
        raise ApkFileError("模拟目录里没有文件")

    def read_text_file(self, name, max_chars=20000):
        raise ApkFileError("模拟不是文本文件")

    def download_file(self, name, dest_dir=""):
        raise ApkFileError("模拟下载失败")


class _OkClient:
    def list_files(self, app="", ext="", limit=0):
        return {"base_url": "http://example/apks/", "total_files": 1, "count": 1, "files": []}

    def latest_builds(self, apps="", include_aab=False):
        return {"count": 0, "builds": [], "missing_apps": []}

    def get_file_info(self, name):
        return {"name": name, "size_bytes": 1024, "mtime_utc": "2026-12-28 02:20 UTC"}

    def read_text_file(self, name, max_chars=20000):
        return {"name": name, "content": "ok", "truncated": False}

    def download_file(self, name, dest_dir=""):
        return {"status": "downloaded", "name": name}


async def check_mode(mode: str) -> None:
    async with Client(mcp, mode=mode) as client:
        listed = await client.list_tools()
        names = {t.name for t in listed.tools}
        check(f"[{mode}] 5 个工具且带 apkfile_ 前缀", names == EXPECTED_TOOLS, f"差集: {names ^ EXPECTED_TOOLS}")

        by_name = {t.name: t for t in listed.tools}
        read_ann = by_name["apkfile_list_files"].annotations
        check(
            f"[{mode}] 读工具注解 readOnly/openWorld=false",
            bool(read_ann and read_ann.read_only_hint and read_ann.open_world_hint is False),
            str(read_ann),
        )
        dl_ann = by_name["apkfile_download_file"].annotations
        check(
            f"[{mode}] 下载工具非只读且非破坏性",
            bool(
                dl_ann
                and dl_ann.read_only_hint is False
                and dl_ann.destructive_hint is False
                and dl_ann.open_world_hint is False
            ),
            str(dl_ann),
        )
        name_param = by_name["apkfile_get_file_info"].input_schema.get("properties", {}).get("name", {})
        check(
            f"[{mode}] get_file_info 的 name 参数必填且有描述",
            by_name["apkfile_get_file_info"].input_schema.get("required") == ["name"]
            and "完整文件名" in name_param.get("description", ""),
            str(name_param)[:160],
        )
        dest_param = by_name["apkfile_download_file"].input_schema.get("properties", {}).get("dest_dir", {})
        check(
            f"[{mode}] download_file 的 dest_dir 参数有描述",
            "/tmp/opencode" in dest_param.get("description", ""),
            str(dest_param)[:160],
        )

        # 业务错误必须转成干净的 isError，而不是协议错误
        tools._client = _ErrClient()
        result = await client.call_tool("apkfile_get_file_info", {"name": "x.apk"})
        text = result.content[0].text if result.content else ""
        check(f"[{mode}] 业务错误转 isError 且提示可读", bool(result.is_error and "没有文件" in text), text[:160])

        # 正常返回 dict 应生成 structuredContent
        tools._client = _OkClient()
        ok = await client.call_tool("apkfile_get_file_info", {"name": "a.apk"})
        structured = getattr(ok, "structured_content", None) or getattr(ok, "structuredContent", None)
        check(
            f"[{mode}] 返回 dict 带 structuredContent",
            bool(structured and structured.get("name") == "a.apk"),
            str(structured)[:160],
        )
        tools._client = None
        print(f"[{mode}] 协商协议版本: {client.protocol_version}")


async def main() -> int:
    await check_mode("auto")
    await check_mode("legacy")
    print(f"\n{'全部通过' if not fails else f'{len(fails)} 项失败'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
