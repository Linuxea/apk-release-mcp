"""直调工具打真实内网 APK 文件服务器（只读，不下载大文件）。

用法：
  uv run python scripts/smoke_test.py
  uv run python scripts/smoke_test.py --base http://<host>:8081/apks/
  APK_FILE_SERVER_BASE_URL=http://<host>:8081/apks/ uv run python scripts/smoke_test.py
"""

from __future__ import annotations

import argparse
import json

from apk_file_server_mcp import tools
from apk_file_server_mcp.client import ApkFileClient


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="")
    args = ap.parse_args()
    tools._client = ApkFileClient(base_url=args.base or None)

    res = tools.list_files(limit=3)
    print("list_files:", res["total_files"], "个文件；最新 3 个：")
    for f in res["files"]:
        print("  ", f["mtime_utc"], f["size_kib"], "KiB", f["name"])

    latest = tools.latest_builds()
    print("latest_builds:", latest["count"], "个 App")
    for b in latest["builds"]:
        print("  ", b["app"], "->", b["name"], f"(v={b.get('version')} build={b.get('build')} ch={b.get('channel')})")

    first_apk = tools.list_files(ext="apk", limit=1)["files"][0]
    info = tools.get_file_info(first_apk["name"])
    print("get_file_info:", json.dumps(info, ensure_ascii=False)[:300])

    txts = tools.list_files(ext="txt,html")["files"]
    for f in txts:
        data = tools.read_text_file(f["name"], max_chars=200)
        print("read_text_file:", f["name"], "->", repr(data["content"][:80]))


if __name__ == "__main__":
    main()
