"""APK 文件服务器 MCP 工具集（只读查询 + 受限本地下载）。

严格遵守：
- 只读访问远程服务器（列目录 / 读文本 / 下载），不提供上传、删除、改名；
- 下载只允许落到 APK_FILE_SERVER_DOWNLOAD_ROOT（默认 /tmp/opencode）内；
- 目录列表自动忽略 macOS `._*` 垃圾文件；
- 业务错误统一转 ToolError，不抛协议错误。

配置来自环境变量：
- APK_FILE_SERVER_BASE_URL       目录地址（必填，如 http://<host>:8081/apks/）
- APK_FILE_SERVER_DOWNLOAD_ROOT  允许下载的根目录，默认 /tmp/opencode
- APK_FILE_SERVER_HTTP_TIMEOUT   请求超时秒数，默认 30
"""

from __future__ import annotations

import functools
import logging
from typing import Annotated, Any, Callable

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .client import (
    DEFAULT_DOWNLOAD_ROOT,
    ENV_BASE_URL,
    ENV_DOWNLOAD_ROOT,
    ApkFileClient,
    ApkFileError,
)

logger = logging.getLogger("apk_file_server_mcp")

mcp = MCPServer(
    "apk-file-server",
    title="APK 文件服务器",
    instructions=(
        f"APK 文件服务器（Tomcat 目录列表，只读；目录地址来自环境变量 {ENV_BASE_URL}）。"
        "查已有包用 apkfile_list_files；查各 App 最新构建用 apkfile_latest_builds；"
        "看单个文件详情用 apkfile_get_file_info；读更新说明/文本用 apkfile_read_text_file；"
        "下载安装包用 apkfile_download_file（仅落到允许的本地根目录，可能耗时较长）。"
        "服务器只读：不能上传、删除或改名；目录里的 `._*` 是 macOS 垃圾文件，已自动过滤。"
    ),
    version=__version__,
)

_client: ApkFileClient | None = None


def get_client() -> ApkFileClient:
    global _client
    if _client is None:
        _client = ApkFileClient()
    return _client


def _safe(fn: Callable) -> Callable:
    """把 ApkFileError 转成 ToolError（isError + 干净中文提示，不带堆栈噪音）。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ApkFileError as exc:
            raise ToolError(str(exc)) from None

    return wrapper


# 闭环域注解：只和配置的那一个 APK 文件服务器交互，openWorldHint 恒为 false。
_ANN_READ = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_ANN_DOWNLOAD = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

AppFilter = Annotated[
    str,
    Field(description="按文件名开头的 App 名过滤（不区分大小写），如 DemoApp、ChatApp、Sample；留空不过滤"),
]
ExtFilter = Annotated[
    str,
    Field(description="按扩展名过滤，逗号分隔，如 apk,aab 或 png；留空不过滤"),
]
AppsFilter = Annotated[
    str,
    Field(description="逗号分隔的 App 名（不区分大小写），如 DemoApp,ChatApp；留空返回全部 App"),
]
FileName = Annotated[
    str,
    Field(description="目录列表里的完整文件名（含扩展名，大小写敏感）；不确定时先调 apkfile_list_files"),
]


@mcp.tool(name="apkfile_list_files", title="列出文件服务器文件", annotations=_ANN_READ)
@_safe
def list_files(
    app: AppFilter = "",
    ext: ExtFilter = "",
    limit: Annotated[int, Field(description="最多返回条数；0 表示不限制（上限 500）")] = 0,
) -> dict[str, Any]:
    """列出内网 APK 文件服务器上的真实文件（自动忽略 `._*` 垃圾），按修改时间新→旧。
    返回 base_url、total_files、count 与 files（name/app/ext/size_kib/size_bytes/mtime_utc/url）。"""
    return get_client().list_files(app=app, ext=ext, limit=limit)


@mcp.tool(name="apkfile_latest_builds", title="各 App 最新构建", annotations=_ANN_READ)
@_safe
def latest_builds(
    apps: AppsFilter = "",
    include_aab: Annotated[
        bool, Field(description="是否把 .aab 也纳入最新包候选（默认只算 .apk）")
    ] = False,
) -> dict[str, Any]:
    """返回每个 App 最新一个安装包（按修改时间倒序），尽力附带 version/build/channel 字段。
    找不到的指定 App 会放在 missing_apps，不报错。"""
    return get_client().latest_builds(apps=apps, include_aab=include_aab)


@mcp.tool(name="apkfile_get_file_info", title="查看单个文件信息", annotations=_ANN_READ)
@_safe
def get_file_info(name: FileName) -> dict[str, Any]:
    """查看单个文件的元数据（大小、mtime、URL、version/build/channel 猜测、同名配套文件 related）。"""
    return get_client().get_file_info(name)


@mcp.tool(name="apkfile_read_text_file", title="读取文本文件", annotations=_ANN_READ)
@_safe
def read_text_file(
    name: FileName,
    max_chars: Annotated[int, Field(description="最多返回字符数（100~100000，默认 20000）")] = 20000,
) -> dict[str, Any]:
    """读取服务器上的小文本文件（只允许 .txt/.html/.htm，上限 256 KiB），如版本更新说明。
    超长内容会截断并标 truncated=true。"""
    return get_client().read_text_file(name=name, max_chars=max_chars)


@mcp.tool(name="apkfile_download_file", title="下载文件到本地", annotations=_ANN_DOWNLOAD)
@_safe
def download_file(
    name: FileName,
    dest_dir: Annotated[
        str,
        Field(
            description=(
                f"目标目录；必须在允许的下载根目录（默认 {DEFAULT_DOWNLOAD_ROOT}，"
                f"可用 {ENV_DOWNLOAD_ROOT} 修改）内；留空表示根目录本身"
            )
        ),
    ] = "",
) -> dict[str, Any]:
    """把服务器上的文件下载到允许的本地根目录内，校验大小并返回 sha256。
    同一文件已存在且大小一致时返回 status=exists 不重复下载；不覆盖大小不符的已有文件。
    单包可能 145~378 MiB，调用前确认用户已同意下载。"""
    return get_client().download_file(name=name, dest_dir=dest_dir)
