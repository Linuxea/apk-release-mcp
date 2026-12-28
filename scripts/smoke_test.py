"""直调工具打真实 Tomcat 目录列表文件服务器（只读，不下载大文件）。

用法：
  FILE_SERVER_BASE_URL=http://<host>:8081/files/ uv run python scripts/smoke_test.py
  uv run python scripts/smoke_test.py --base http://<host>:8081/files/
"""

from __future__ import annotations

import argparse
import json

from tomcat_file_server_mcp import tools
from tomcat_file_server_mcp.client import FileServerClient


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="")
    args = ap.parse_args()
    tools._client = FileServerClient(base_url=args.base or None)

    res = tools.list_files(limit=3)
    print("list_files:", res["total_entries"], "个条目；最新 3 个文件：")
    for f in res["files"]:
        print("  ", f["mtime_utc"], f["size_kib"], "KiB", f["path"])
    print("directories:", [d["path"] for d in res["directories"]])

    found = tools.search_files(query="", ext="apk", max_depth=0, limit=3)
    print("search_files(ext=apk):", found["count"], "个；示例：")
    for f in found["files"]:
        print("  ", f["path"])

    first = tools.list_files(limit=1)["files"]
    if first:
        info = tools.get_file_info(first[0]["path"])
        print("get_file_info:", json.dumps(info, ensure_ascii=False)[:300])

    texts = tools.search_files(ext="txt,html,json", max_depth=0, limit=3)["files"]
    for f in texts:
        data = tools.read_text_file(f["path"], max_chars=200)
        print("read_text_file:", f["path"], "->", repr(data["content"][:80]))


if __name__ == "__main__":
    main()
