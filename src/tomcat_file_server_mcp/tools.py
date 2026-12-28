"""Tomcat 目录列表文件服务器 MCP 工具集（只读查询 + 受限本地下载）。

严格遵守：
- 只读访问远程服务器（列目录 / 搜索 / 读文本 / 下载），不提供上传、删除、改名；
- 下载只允许落到 FILE_SERVER_DOWNLOAD_ROOT（默认 /tmp/opencode）内；
- 目录列表自动忽略 `._*` 垃圾文件与父目录链接；
- 业务错误统一转 ToolError，不抛协议错误。

配置来自环境变量：
- FILE_SERVER_BASE_URL       根目录地址（必填，如 http://<host>:8081/files/）
- FILE_SERVER_DOWNLOAD_ROOT  允许下载的根目录，默认 /tmp/opencode
- FILE_SERVER_HTTP_TIMEOUT   请求超时秒数，默认 30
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
    FileServerClient,
    FileServerError,
)

logger = logging.getLogger("tomcat_file_server_mcp")

mcp = MCPServer(
    "tomcat-file-server",
    title="Tomcat 目录列表文件服务器",
    instructions=(
        f"通过 Tomcat 默认目录列表访问文件服务器（只读；根目录来自环境变量 {ENV_BASE_URL}）。"
        "列目录用 fileserver_list_files（支持子目录 path、扩展名 ext、名称子串与 limit）；"
        "跨目录按文件名搜索用 fileserver_search_files；"
        "看单个文件详情用 fileserver_get_file_info；"
        "读小文本用 fileserver_read_text_file；"
        "下载文件到本地用 fileserver_download_file（仅落到允许的根目录，可能耗时较长）。"
        "服务器只读：不能上传、删除或改名；`._*` 与父目录链接已自动过滤。"
    ),
    version=__version__,
)

_client: FileServerClient | None = None


def get_client() -> FileServerClient:
    global _client
    if _client is None:
        _client = FileServerClient()
    return _client


def _safe(fn: Callable) -> Callable:
    """把 FileServerError 转成 ToolError（isError + 干净中文提示，不带堆栈噪音）。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except FileServerError as exc:
            raise ToolError(str(exc)) from None

    return wrapper


# 闭环域注解：只和配置的那一个文件服务器交互，openWorldHint 恒为 false。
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

DirPath = Annotated[
    str,
    Field(description="相对根目录的目录路径（如 logs 或 releases/v1）；留空表示根目录"),
]
FilePath = Annotated[
    str,
    Field(description="相对根目录的文件路径（含文件名，支持子目录如 logs/app.log）；不确定时先调 fileserver_list_files"),
]
ExtFilter = Annotated[
    str,
    Field(description="按扩展名过滤，逗号分隔，如 apk,aab 或 txt,json；留空不过滤"),
]


@mcp.tool(name="fileserver_list_files", title="列出目录内容", annotations=_ANN_READ)
@_safe
def list_files(
    path: DirPath = "",
    ext: ExtFilter = "",
    name_contains: Annotated[
        str, Field(description="按文件名/目录名子串过滤（不区分大小写）；留空不过滤")
    ] = "",
    limit: Annotated[int, Field(description="最多返回文件条数；0 表示不限制（上限 500）")] = 0,
) -> dict[str, Any]:
    """列出指定目录下的文件与子目录（自动忽略 `._*` 和父目录链接）。
    文件按修改时间新→旧排序，返回 path、total_entries、count、files、directories。"""
    return get_client().list_files(
        path=path, ext=ext, name_contains=name_contains, limit=limit
    )


@mcp.tool(name="fileserver_search_files", title="递归搜索文件", annotations=_ANN_READ)
@_safe
def search_files(
    query: Annotated[str, Field(description="文件名子串（不区分大小写）；留空则匹配全部文件")] = "",
    ext: ExtFilter = "",
    path: DirPath = "",
    max_depth: Annotated[int, Field(description="递归目录深度（0~10），默认 3")] = 3,
    limit: Annotated[int, Field(description="最多返回文件条数（1~200），默认 50")] = 50,
) -> dict[str, Any]:
    """从 path 开始递归搜索文件名匹配的文件，返回 files（含 path/url/大小/mtime）、
    scanned_dirs、truncated 与子目录访问失败时的 errors。"""
    return get_client().search_files(
        query=query, ext=ext, path=path, max_depth=max_depth, limit=limit
    )


@mcp.tool(name="fileserver_get_file_info", title="查看文件信息", annotations=_ANN_READ)
@_safe
def get_file_info(path: FilePath) -> dict[str, Any]:
    """查看单个文件的元数据（路径、大小、mtime、URL、同目录同名不同扩展名的 related 文件）。"""
    return get_client().get_file_info(path)


@mcp.tool(name="fileserver_read_text_file", title="读取文本文件", annotations=_ANN_READ)
@_safe
def read_text_file(
    path: FilePath,
    max_chars: Annotated[int, Field(description="最多返回字符数（100~100000，默认 20000）")] = 20000,
) -> dict[str, Any]:
    """读取小文本文件（仅常见文本扩展名，上限 256 KiB，可截断），如日志、说明、JSON。
    超长内容会截断并标 truncated=true；二进制内容会报错。"""
    return get_client().read_text_file(path=path, max_chars=max_chars)


@mcp.tool(name="fileserver_download_file", title="下载文件到本地", annotations=_ANN_DOWNLOAD)
@_safe
def download_file(
    path: FilePath,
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
    """把服务器上的文件下载到允许的本地根目录内（按原文件名保存），校验大小并返回 sha256。
    同一文件已存在且大小一致时返回 status=exists 不重复下载；不覆盖大小不符的已有文件。
    大文件下载可能耗时，调用前确认用户已同意下载。"""
    return get_client().download_file(path=path, dest_dir=dest_dir)
