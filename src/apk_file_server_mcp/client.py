"""APK 文件服务器客户端（只读 HTTP + 本地受限下载）。

服务器是 Tomcat 默认 Servlet 生成的目录页（如 `http://<host>:8081/apks/`），
没有 API、无鉴权。这里解析目录 HTML 表格，提供查询与下载能力。

环境变量：
- APK_FILE_SERVER_BASE_URL       目录地址（必填，如 http://<host>:8081/apks/）
- APK_FILE_SERVER_DOWNLOAD_ROOT  允许下载落盘的根目录，默认 /tmp/opencode
- APK_FILE_SERVER_HTTP_TIMEOUT   请求超时秒数，默认 30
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
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import __version__

ENV_BASE_URL = "APK_FILE_SERVER_BASE_URL"
ENV_DOWNLOAD_ROOT = "APK_FILE_SERVER_DOWNLOAD_ROOT"
ENV_HTTP_TIMEOUT = "APK_FILE_SERVER_HTTP_TIMEOUT"
DEFAULT_DOWNLOAD_ROOT = "/tmp/opencode"

MAX_LIST_LIMIT = 500
MAX_TEXT_BYTES = 256 * 1024
TEXT_EXTS = {".txt", ".html", ".htm"}
DOWNLOAD_TOLERANCE_BYTES = 1024
CHUNK_SIZE = 1024 * 1024

ROW_RE = re.compile(
    r'<a href="([^"]+)"><tt>.*?</tt></a></td>\s*'
    r'<td align="right"><tt>([^<]+)</tt></td>\s*'
    r'<td align="right"><tt>([^<]+)</tt></td>'
)
SIZE_RE = re.compile(r"([\d.]+)\s*(KiB|MiB|GiB|B)\b")
APP_RE = re.compile(r"^([A-Za-z]+)")
VERSION_NUM_RE = re.compile(r"(\d+\.\d+\.\d+)")
VERSION_BUILD_RE = re.compile(r"(\d+\.\d+\.\d+)[_-](\d+)(?=[_-])")
CHANNEL_RE = re.compile(r"(?:^|[_-])(ServerT|Product|Abroad|Aptoide|HW)(?:[_-]|$)")


class ApkFileError(Exception):
    """业务错误，消息直接呈现给 LLM/用户。"""


def app_of(name: str) -> str:
    m = APP_RE.match(name)
    return m.group(1) if m else "misc"


def parse_size_bytes(size_text: str) -> int:
    """把目录列里的 `206845.0 KiB` 转成字节数；无法解析时返回 0。"""
    m = SIZE_RE.search(size_text)
    if not m:
        return 0
    value = float(m.group(1))
    unit = m.group(2)
    multiplier = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}[unit]
    return int(round(value * multiplier))


def parse_build_meta(name: str) -> dict[str, str | None]:
    """从文件名尽力提取 version / build / channel，提取不到给 None。"""
    stem = os.path.splitext(name)[0]
    m = VERSION_BUILD_RE.search(stem)
    version = m.group(1) if m else None
    build = m.group(2) if m else None
    if not version:
        m = VERSION_NUM_RE.search(stem)
        version = m.group(1) if m else None
    ch = CHANNEL_RE.search(stem)
    channel = ch.group(1) if ch else None
    return {"version": version, "build": build, "channel": channel}


def normalize_base_url(base_url: str | None) -> str:
    base = (base_url or os.environ.get(ENV_BASE_URL) or "").strip()
    if not base:
        raise ApkFileError(
            f"未配置目录地址：请设置环境变量 {ENV_BASE_URL}（如 http://<host>:8081/apks/）。"
        )
    if not base.startswith(("http://", "https://")):
        raise ApkFileError(f"目录地址必须是 http(s) URL，当前为: {base!r}")
    return base if base.endswith("/") else base + "/"


def _timeout_from_env() -> float:
    raw = os.environ.get(ENV_HTTP_TIMEOUT, "").strip()
    if not raw:
        return 30.0
    try:
        value = float(raw)
    except ValueError:
        raise ApkFileError(f"{ENV_HTTP_TIMEOUT} 必须是数字，当前为: {raw!r}") from None
    if value <= 0:
        raise ApkFileError(f"{ENV_HTTP_TIMEOUT} 必须大于 0，当前为: {raw!r}")
    return value


class ApkFileClient:
    """只读访问 Tomcat 目录页，并把下载限制在指定根目录内。"""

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
            headers={"User-Agent": f"apk-file-server-mcp/{__version__}"},
        )
        try:
            return self._opener.open(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            raise ApkFileError(f"请求 {url} 失败：HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise ApkFileError(f"无法访问 {url}：{exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise ApkFileError(f"请求 {url} 超时或网络错误：{exc}") from None

    def _fetch_html(self) -> str:
        url = self.base_url
        with self._open(url) as resp:
            raw = resp.read(4 * 1024 * 1024)
        return raw.decode("utf-8", "replace")

    # ---------------------------------------------------------------- 解析

    def _entries(self) -> list[dict[str, Any]]:
        html_text = self._fetch_html()
        entries: list[dict[str, Any]] = []
        for href, size_text, date_text in ROW_RE.findall(html_text):
            name = urllib.parse.unquote(html.unescape(href).rsplit("/", 1)[-1]).strip()
            if not name or name.startswith("._"):
                continue  # macOS AppleDouble 垃圾文件直接忽略
            try:
                when = parsedate_to_datetime(date_text.strip())
                if when.tzinfo is None:
                    when = when.replace(tzinfo=dt.timezone.utc)
                epoch = int(when.timestamp())
            except (TypeError, ValueError):
                epoch = 0
            size_bytes = parse_size_bytes(size_text)
            entries.append(
                {
                    "name": name,
                    "app": app_of(name),
                    "ext": os.path.splitext(name)[1].lower().lstrip("."),
                    "size_kib": size_text.strip().replace(" KiB", "").strip(),
                    "size_bytes": size_bytes,
                    "mtime": epoch,
                    "mtime_utc": dt.datetime.fromtimestamp(
                        epoch, dt.timezone.utc
                    ).strftime("%Y-%m-%d %H:%M UTC"),
                    "url": urllib.parse.urljoin(self.base_url, html.unescape(href)),
                }
            )
        if not entries:
            raise ApkFileError(
                f"目录页 {self.base_url} 没有解析到任何文件：页面结构可能已变化或地址不对。"
            )
        entries.sort(key=lambda e: (e["mtime"], e["name"]), reverse=True)
        return entries

    def _find(self, name: str) -> dict[str, Any]:
        clean = (name or "").strip()
        if not clean:
            raise ApkFileError("文件名不能为空；请先调 apkfile_list_files 查看现有文件。")
        if "/" in clean or "\\" in clean or clean in (".", ".."):
            raise ApkFileError(f"文件名不合法（不能包含路径分隔符）: {clean!r}")
        for entry in self._entries():
            if entry["name"] == clean:
                return entry
        raise ApkFileError(
            f"目录里没有文件 {clean!r}。可先用 apkfile_list_files 查看现有文件（注意大小写与完整文件名）。"
        )

    # ---------------------------------------------------------------- 工具

    def list_files(
        self,
        app: str = "",
        ext: str = "",
        limit: int = 0,
    ) -> dict[str, Any]:
        entries = self._entries()
        total = len(entries)
        selected = entries
        app_clean = app.strip().lower()
        if app_clean:
            selected = [e for e in selected if e["app"].lower() == app_clean]
        ext_clean = ext.strip().lower()
        if ext_clean:
            wanted = {
                "." + part.strip().lstrip(".")
                for part in ext_clean.split(",")
                if part.strip()
            }
            selected = [
                e for e in selected if ("." + e["ext"]) in wanted
            ]
        if limit and limit > 0:
            selected = selected[: min(limit, MAX_LIST_LIMIT)]
        return {
            "base_url": self.base_url,
            "total_files": total,
            "count": len(selected),
            "files": selected,
        }

    def latest_builds(
        self,
        apps: str = "",
        include_aab: bool = False,
    ) -> dict[str, Any]:
        allowed_exts = {"apk"} | ({"aab"} if include_aab else set())
        entries = [e for e in self._entries() if e["ext"] in allowed_exts]
        wanted_apps = [
            part.strip().lower() for part in apps.split(",") if part.strip()
        ]
        if wanted_apps:
            entries = [e for e in entries if e["app"].lower() in wanted_apps]
        picked: dict[str, dict[str, Any]] = {}
        for entry in entries:  # 已按 mtime 新→旧排序
            key = entry["app"].lower()
            if key not in picked:
                item = dict(entry)
                item.update(parse_build_meta(entry["name"]))
                picked[key] = item
        builds = list(picked.values())
        present = set(picked)
        missing = [a for a in wanted_apps if a not in present]
        return {
            "count": len(builds),
            "include_aab": include_aab,
            "builds": builds,
            "missing_apps": missing,
        }

    def get_file_info(self, name: str) -> dict[str, Any]:
        entry = self._find(name)
        stem = os.path.splitext(entry["name"])[0]
        related = [
            e["name"]
            for e in self._entries()
            if e["name"] != entry["name"] and os.path.splitext(e["name"])[0] == stem
        ]
        result = dict(entry)
        result.update(parse_build_meta(entry["name"]))
        result["related"] = related
        return result

    def read_text_file(self, name: str, max_chars: int = 20000) -> dict[str, Any]:
        entry = self._find(name)
        if os.path.splitext(entry["name"])[1].lower() not in TEXT_EXTS:
            raise ApkFileError(
                f"{entry['name']!r} 不是文本文件（只允许读取 {sorted(TEXT_EXTS)}）。"
            )
        if entry["size_bytes"] > MAX_TEXT_BYTES:
            raise ApkFileError(
                f"{entry['name']!r} 大小约 {entry['size_kib']} KiB，超过文本读取上限 "
                f"{MAX_TEXT_BYTES // 1024} KiB。"
            )
        max_chars = max(100, min(int(max_chars or 20000), 100000))
        with self._open(entry["url"]) as resp:
            raw = resp.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES:
            raise ApkFileError(f"{entry['name']!r} 实际内容超过文本读取上限。")
        content = raw.decode("utf-8", "replace")
        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars]
        return {
            "name": entry["name"],
            "url": entry["url"],
            "size_bytes": len(raw),
            "truncated": truncated,
            "content": content,
        }

    def download_file(self, name: str, dest_dir: str = "") -> dict[str, Any]:
        entry = self._find(name)
        filename = entry["name"]
        if Path(filename).name != filename:
            raise ApkFileError(f"目标文件名不合法: {filename!r}")

        root = self.download_root
        root.mkdir(parents=True, exist_ok=True)
        raw_dest = Path(dest_dir).expanduser() if dest_dir.strip() else root
        target_dir = (raw_dest if raw_dest.is_absolute() else root / raw_dest).resolve()
        if not target_dir.is_relative_to(root):
            raise ApkFileError(
                f"目标目录 {target_dir} 不在允许的下载根目录 {root} 内；"
                f"可设置 {ENV_DOWNLOAD_ROOT} 调整根目录。"
            )
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        expected = int(entry["size_bytes"])
        tolerance = max(DOWNLOAD_TOLERANCE_BYTES, int(expected * 0.001))

        if target.exists():
            existing = target.stat().st_size
            if abs(existing - expected) <= tolerance:
                return {
                    "status": "exists",
                    "name": filename,
                    "path": str(target),
                    "bytes": existing,
                    "sha256": self._sha256(target),
                    "url": entry["url"],
                    "mtime_utc": entry["mtime_utc"],
                    "message": "目标文件已存在且大小与目录列表一致，未重复下载。",
                }
            raise ApkFileError(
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
                        raise ApkFileError(
                            f"下载内容异常偏大（已收 {received} 字节，预期约 {expected} 字节），已中止。"
                        )
                    digest.update(chunk)
                    fp.write(chunk)
            if content_length is not None and received != content_length:
                raise ApkFileError(
                    f"下载不完整：收到 {received} 字节，Content-Length 为 {content_length}。"
                )
            if expected and abs(received - expected) > tolerance:
                raise ApkFileError(
                    f"下载大小与目录列表不符：收到 {received} 字节，目录列表约 {expected} 字节。"
                )
            os.replace(tmp, target)
        except ApkFileError:
            tmp.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            tmp.unlink(missing_ok=True)
            raise ApkFileError(f"下载 {filename} 失败：HTTP {exc.code} {exc.reason}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            raise ApkFileError(f"下载 {filename} 中断：{exc}") from None

        return {
            "status": "downloaded",
            "name": filename,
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
