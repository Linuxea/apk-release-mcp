"""Tomcat 目录列表文件服务器客户端（只读 HTTP + 本地受限下载）。

服务器是 Tomcat 默认 Servlet 生成的目录页（如 `http://<host>:8081/files/`），
没有 API、无鉴权。这里解析目录 HTML 表格，提供列目录、递归搜索、元数据、
读取小文本与受限下载能力。

环境变量：
- FILE_SERVER_BASE_URL       根目录地址（必填，如 http://<host>:8081/files/）
- FILE_SERVER_DOWNLOAD_ROOT  允许下载落盘的根目录，默认 /tmp/opencode
- FILE_SERVER_HTTP_TIMEOUT   请求超时秒数，默认 30
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import __version__

ENV_BASE_URL = "FILE_SERVER_BASE_URL"
ENV_DOWNLOAD_ROOT = "FILE_SERVER_DOWNLOAD_ROOT"
ENV_HTTP_TIMEOUT = "FILE_SERVER_HTTP_TIMEOUT"
DEFAULT_DOWNLOAD_ROOT = "/tmp/opencode"

MAX_LIST_LIMIT = 500
MAX_SEARCH_LIMIT = 200
MAX_SEARCH_DIRS = 100
MAX_SEARCH_DEPTH = 10
MAX_TEXT_BYTES = 256 * 1024
TEXT_EXTS = {
    ".txt",
    ".md",
    ".html",
    ".htm",
    ".json",
    ".xml",
    ".csv",
    ".yaml",
    ".yml",
    ".log",
    ".ini",
    ".conf",
    ".properties",
}
DOWNLOAD_TOLERANCE_BYTES = 1024
CHUNK_SIZE = 1024 * 1024

ROW_RE = re.compile(
    r'<a href="([^"]+)"><tt>.*?</tt></a></td>\s*'
    r'<td align="right"><tt>([^<]+)</tt></td>\s*'
    r'<td align="right"><tt>([^<]+)</tt></td>'
)
SIZE_RE = re.compile(r"([\d.]+)\s*(KiB|MiB|GiB|B)\b")


class FileServerError(Exception):
    """业务错误，消息直接呈现给 LLM/用户。"""


def parse_size_bytes(size_text: str) -> int:
    """把目录列里的 `206845.0 KiB` 转成字节数；无法解析（如目录行）时返回 0。"""
    m = SIZE_RE.search(size_text)
    if not m:
        return 0
    value = float(m.group(1))
    unit = m.group(2)
    multiplier = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}[unit]
    return int(round(value * multiplier))


def normalize_base_url(base_url: str | None) -> str:
    base = (base_url or os.environ.get(ENV_BASE_URL) or "").strip()
    if not base:
        raise FileServerError(
            f"未配置根目录地址：请设置环境变量 {ENV_BASE_URL}（如 http://<host>:8081/files/）。"
        )
    if not base.startswith(("http://", "https://")):
        raise FileServerError(f"根目录地址必须是 http(s) URL，当前为: {base!r}")
    return base if base.endswith("/") else base + "/"


def normalize_rel_path(path: str) -> str:
    """规范化相对路径：去首尾斜杠、拒绝 `..` / 反斜杠 / NUL，空路径表示根目录。"""
    raw = (path or "").strip()
    if "\x00" in raw:
        raise FileServerError("路径不合法（包含 NUL 字符）。")
    if "\\" in raw:
        raise FileServerError(f"路径不合法（请使用 / 分隔）: {raw!r}")
    raw = raw.strip("/")
    if not raw or raw == ".":
        return ""
    parts: list[str] = []
    for seg in raw.split("/"):
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            raise FileServerError(f"路径不合法（不能包含 ..）: {path!r}")
        parts.append(seg)
    return "/".join(parts)


def _quote_rel(rel: str) -> str:
    if not rel:
        return ""
    return "/".join(urllib.parse.quote(part, safe="") for part in rel.split("/"))


def _timeout_from_env() -> float:
    raw = os.environ.get(ENV_HTTP_TIMEOUT, "").strip()
    if not raw:
        return 30.0
    try:
        value = float(raw)
    except ValueError:
        raise FileServerError(f"{ENV_HTTP_TIMEOUT} 必须是数字，当前为: {raw!r}") from None
    if value <= 0:
        raise FileServerError(f"{ENV_HTTP_TIMEOUT} 必须大于 0，当前为: {raw!r}")
    return value


class FileServerClient:
    """只读访问 Tomcat 目录列表，并把下载限制在指定根目录内。"""

    def __init__(
        self,
        base_url: str | None = None,
        download_root: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        root_raw = (
            download_root
            or os.environ.get(ENV_DOWNLOAD_ROOT)
            or DEFAULT_DOWNLOAD_ROOT
        )
        self.download_root = Path(root_raw).expanduser().resolve()
        self.timeout = timeout if timeout is not None else _timeout_from_env()
        # 直连：忽略环境里的 HTTP(S)_PROXY，避免代理把内网地址转发走
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # ------------------------------------------------------------------ HTTP

    def _open(self, url: str, timeout: float | None = None):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"tomcat-file-server-mcp/{__version__}"},
        )
        try:
            return self._opener.open(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            raise FileServerError(f"请求 {url} 失败：HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise FileServerError(f"无法访问 {url}：{exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise FileServerError(f"请求 {url} 超时或网络错误：{exc}") from None

    def _dir_url(self, rel_dir: str) -> str:
        if not rel_dir:
            return self.base_url
        return self.base_url + _quote_rel(rel_dir) + "/"

    def _file_url(self, rel_path: str) -> str:
        return self.base_url + _quote_rel(rel_path)

    # ---------------------------------------------------------------- 解析

    def _list_dir(self, rel_dir: str) -> list[dict[str, Any]]:
        url = self._dir_url(rel_dir)
        with self._open(url) as resp:
            html_text = resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
        entries: list[dict[str, Any]] = []
        for href, size_text, date_text in ROW_RE.findall(html_text):
            decoded_href = html.unescape(href)
            trimmed = decoded_href.rstrip("/")
            name = urllib.parse.unquote(trimmed.rsplit("/", 1)[-1]).strip()
            if not name or name in (".", "..") or name.startswith("._"):
                continue  # 跳过父目录链接与 macOS AppleDouble 垃圾文件
            is_dir = decoded_href.endswith("/")
            try:
                when = parsedate_to_datetime(date_text.strip())
                if when.tzinfo is None:
                    when = when.replace(tzinfo=dt.timezone.utc)
                epoch = int(when.timestamp())
            except (TypeError, ValueError):
                epoch = 0
            rel_path = f"{rel_dir}/{name}" if rel_dir else name
            file_url = urllib.parse.urljoin(url, decoded_href)
            size_bytes = 0 if is_dir else parse_size_bytes(size_text)
            entries.append(
                {
                    "name": name,
                    "path": rel_path,
                    "kind": "dir" if is_dir else "file",
                    "is_dir": is_dir,
                    "ext": "" if is_dir else os.path.splitext(name)[1].lower().lstrip("."),
                    "size_kib": "" if is_dir else size_text.strip().replace(" KiB", "").strip(),
                    "size_bytes": size_bytes,
                    "mtime": epoch,
                    "mtime_utc": dt.datetime.fromtimestamp(
                        epoch, dt.timezone.utc
                    ).strftime("%Y-%m-%d %H:%M UTC"),
                    "url": file_url,
                }
            )
        if not entries:
            # 空目录通常仍有目录列表表头；避免把页面结构变化误判为空目录
            looks_like_listing = "<table" in html_text and any(
                marker in html_text for marker in ("文件名", "目录", "Name", "Directory")
            )
            if not looks_like_listing:
                raise FileServerError(
                    f"目录页 {url} 没有解析到文件列表：页面结构可能已变化或地址不对。"
                )
        entries.sort(key=lambda e: (e["mtime"], e["name"]), reverse=True)
        return entries

    def _find_file(self, path: str) -> dict[str, Any]:
        rel = normalize_rel_path(path)
        if not rel:
            raise FileServerError("文件路径不能为空；请先调 fileserver_list_files 查看现有文件。")
        parent, _, name = rel.rpartition("/")
        for entry in self._list_dir(parent):
            if entry["name"] == name:
                if entry["is_dir"]:
                    raise FileServerError(f"{rel!r} 是目录，不是文件；列目录请用 fileserver_list_files。")
                return entry
        raise FileServerError(
            f"目录里没有文件 {rel!r}。可先用 fileserver_list_files 查看现有文件（注意大小写与完整路径）。"
        )

    # ---------------------------------------------------------------- 工具

    def list_files(
        self,
        path: str = "",
        ext: str = "",
        name_contains: str = "",
        limit: int = 0,
    ) -> dict[str, Any]:
        rel = normalize_rel_path(path)
        entries = self._list_dir(rel)
        dirs = [e for e in entries if e["is_dir"]]
        files = [e for e in entries if not e["is_dir"]]
        needle = (name_contains or "").strip().lower()
        if needle:
            dirs = [e for e in dirs if needle in e["name"].lower()]
            files = [e for e in files if needle in e["name"].lower()]
        ext_clean = (ext or "").strip().lower()
        if ext_clean:
            wanted = {
                "." + part.strip().lstrip(".")
                for part in ext_clean.split(",")
                if part.strip()
            }
            files = [e for e in files if ("." + e["ext"]) in wanted]
        if limit and limit > 0:
            files = files[: min(limit, MAX_LIST_LIMIT)]
        dirs.sort(key=lambda e: e["name"].lower())
        return {
            "base_url": self.base_url,
            "path": rel,
            "total_entries": len(entries),
            "count": len(files),
            "files": files,
            "directories": dirs,
        }

    def search_files(
        self,
        query: str = "",
        ext: str = "",
        path: str = "",
        max_depth: int = 3,
        limit: int = 50,
    ) -> dict[str, Any]:
        root = normalize_rel_path(path)
        query_clean = (query or "").strip().lower()
        ext_clean = (ext or "").strip().lower()
        wanted = (
            {
                "." + part.strip().lstrip(".")
                for part in ext_clean.split(",")
                if part.strip()
            }
            if ext_clean
            else None
        )
        depth_limit = max(0, min(int(max_depth or 0), MAX_SEARCH_DEPTH))
        result_limit = max(1, min(int(limit or 50), MAX_SEARCH_LIMIT))

        queue: deque[tuple[str, int]] = deque([(root, 0)])
        visited: set[str] = set()
        matches: list[dict[str, Any]] = []
        errors: list[str] = []
        scanned_dirs = 0
        truncated = False

        while queue:
            rel_dir, depth = queue.popleft()
            if rel_dir in visited:
                continue
            visited.add(rel_dir)
            if scanned_dirs >= MAX_SEARCH_DIRS:
                truncated = True
                break
            scanned_dirs += 1
            try:
                entries = self._list_dir(rel_dir)
            except FileServerError as exc:
                errors.append(f"{rel_dir or '/'}: {exc}")
                continue
            for entry in entries:
                if entry["is_dir"]:
                    if depth < depth_limit:
                        queue.append((entry["path"], depth + 1))
                    continue
                if query_clean and query_clean not in entry["name"].lower():
                    continue
                if wanted is not None and ("." + entry["ext"]) not in wanted:
                    continue
                matches.append(entry)
                if len(matches) >= result_limit:
                    truncated = True
                    break
            if truncated:
                break
        return {
            "base_url": self.base_url,
            "path": root,
            "query": query_clean,
            "ext": ext_clean,
            "scanned_dirs": scanned_dirs,
            "count": len(matches),
            "truncated": truncated,
            "files": matches,
            "errors": errors,
        }

    def get_file_info(self, path: str) -> dict[str, Any]:
        entry = self._find_file(path)
        parent, _, _ = entry["path"].rpartition("/")
        stem = os.path.splitext(entry["name"])[0]
        related = [
            e["path"]
            for e in self._list_dir(parent)
            if not e["is_dir"]
            and e["path"] != entry["path"]
            and os.path.splitext(e["name"])[0] == stem
        ]
        result = dict(entry)
        result["related"] = related
        return result

    def read_text_file(self, path: str, max_chars: int = 20000) -> dict[str, Any]:
        entry = self._find_file(path)
        ext = os.path.splitext(entry["name"])[1].lower()
        if ext not in TEXT_EXTS:
            raise FileServerError(
                f"{entry['path']!r} 不是支持的文本类型（允许 {sorted(TEXT_EXTS)}）。"
            )
        if entry["size_bytes"] > MAX_TEXT_BYTES:
            raise FileServerError(
                f"{entry['path']!r} 大小约 {entry['size_kib']} KiB，超过文本读取上限 "
                f"{MAX_TEXT_BYTES // 1024} KiB。"
            )
        max_chars = max(100, min(int(max_chars or 20000), 100000))
        with self._open(entry["url"]) as resp:
            raw = resp.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES:
            raise FileServerError(f"{entry['path']!r} 实际内容超过文本读取上限。")
        content = raw.decode("utf-8", "replace")
        if "\x00" in content:
            raise FileServerError(f"{entry['path']!r} 内容包含 NUL 字节，看起来是二进制文件。")
        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars]
        return {
            "name": entry["name"],
            "path": entry["path"],
            "url": entry["url"],
            "size_bytes": len(raw),
            "truncated": truncated,
            "content": content,
        }

    def download_file(self, path: str, dest_dir: str = "") -> dict[str, Any]:
        entry = self._find_file(path)
        filename = entry["name"]
        if Path(filename).name != filename:
            raise FileServerError(f"目标文件名不合法: {filename!r}")

        root = self.download_root
        root.mkdir(parents=True, exist_ok=True)
        raw_dest = Path(dest_dir).expanduser() if (dest_dir or "").strip() else root
        target_dir = (raw_dest if raw_dest.is_absolute() else root / raw_dest).resolve()
        if not target_dir.is_relative_to(root):
            raise FileServerError(
                f"目标目录 {target_dir} 不在允许的下载根目录 {root} 内；"
                f"可设置 {ENV_DOWNLOAD_ROOT} 调整根目录。"
            )
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        expected = int(entry["size_bytes"])
        # Tomcat 目录大小以 0.1 KiB 截断显示（最大误差 < 103 字节）；小文件用 128 字节容差
        tolerance = (
            min(DOWNLOAD_TOLERANCE_BYTES, max(128, int(expected * 0.001)))
            if expected
            else 0
        )

        if target.exists():
            existing = target.stat().st_size
            if abs(existing - expected) <= tolerance:
                return {
                    "status": "exists",
                    "name": filename,
                    "remote_path": entry["path"],
                    "path": str(target),
                    "bytes": existing,
                    "sha256": self._sha256(target),
                    "url": entry["url"],
                    "mtime_utc": entry["mtime_utc"],
                    "message": "目标文件已存在且大小与目录列表一致，未重复下载。",
                }
            raise FileServerError(
                f"目标文件已存在但大小不符：{target}（现有 {existing} 字节，"
                f"目录列表约 {expected} 字节）。请换 dest_dir 或先确认后手动处理。"
            )

        tmp = target_dir / f".{filename}.part.{os.getpid()}"
        digest = hashlib.sha256()
        received = 0
        content_length: int | None = None
        try:
            with self._open(entry["url"]) as resp, open(tmp, "wb") as fp:
                raw_len = resp.headers.get("Content-Length")
                if raw_len and raw_len.isdigit():
                    content_length = int(raw_len)
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    received += len(chunk)
                    if expected and received > expected + tolerance + CHUNK_SIZE:
                        raise FileServerError(
                            f"下载内容异常偏大（已收 {received} 字节，预期约 {expected} 字节），已中止。"
                        )
                    digest.update(chunk)
                    fp.write(chunk)
            if content_length is not None and received != content_length:
                raise FileServerError(
                    f"下载不完整：收到 {received} 字节，Content-Length 为 {content_length}。"
                )
            if expected and abs(received - expected) > tolerance:
                raise FileServerError(
                    f"下载大小与目录列表不符：收到 {received} 字节，目录列表约 {expected} 字节。"
                )
            os.replace(tmp, target)
        except FileServerError:
            tmp.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            tmp.unlink(missing_ok=True)
            raise FileServerError(f"下载 {filename} 失败：HTTP {exc.code} {exc.reason}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            raise FileServerError(f"下载 {filename} 中断：{exc}") from None

        return {
            "status": "downloaded",
            "name": filename,
            "remote_path": entry["path"],
            "path": str(target),
            "bytes": received,
            "sha256": digest.hexdigest(),
            "url": entry["url"],
            "mtime_utc": entry["mtime_utc"],
        }

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fp:
            for chunk in iter(lambda: fp.read(CHUNK_SIZE), b""):
                digest.update(chunk)
        return digest.hexdigest()
