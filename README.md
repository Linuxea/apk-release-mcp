# apk-release-mcp

APK 发布/分发文件服务器 MCP 服务器（stdio），底层面向 **Tomcat 默认目录列表**实现。

业务上是查包、找最新版本、读更新说明、下载安装包的只读发布库；Tomcat 默认 Servlet 把一个目录以 HTML 目录页的形式暴露成静态文件服务器（没有 API、无鉴权、也不关心文件类型），本 MCP 解析该目录页，提供列目录、递归搜索、元数据查询、读取小文本与受限下载能力。工具名保持通用的 `fileserver_` 前缀，换用其他文件目录也适用。

基于 MCP Python SDK v2（`mcp>=2.3`，`MCPServer` 装饰器 API），同时兼容 2026-07-28 新协议与老式 `initialize` 握手。HTTP 只用标准库 `urllib`，且忽略环境代理变量（内网直连）。

## 特点

- 支持根目录与子目录（`path` 参数），拒绝 `..` 等越界路径。
- 自动忽略 `._*` 垃圾文件（macOS AppleDouble）与父目录 `../` 链接。
- 只读访问：不提供上传 / 删除 / 改名；下载只写本地并限制在指定根目录内。
- 大文件下载走流式写入并校验大小，失败清理 `.part` 临时文件。

## 工具清单（5 个）

工具名统一带 `fileserver_` 前缀（避免与其他 MCP 服务器撞名）。风险列：**R**=只读，**D**=破坏性，**I**=幂等；全部工具均为闭环域（`openWorldHint=false`）。

| 工具 | 风险 | 说明 |
|---|---|---|
| `fileserver_list_files` | RI | 列出指定目录（`path`）下的文件与子目录，可按 `ext` / `name_contains` / `limit` 过滤，文件按 mtime 新→旧 |
| `fileserver_search_files` | RI | 从 `path` 递归搜索文件名匹配（`query` / `ext` / `max_depth` / `limit`），返回 `errors` 与 `truncated` |
| `fileserver_get_file_info` | RI | 单个文件的元数据 + 同目录同基名不同扩展名的 `related` 文件 |
| `fileserver_read_text_file` | RI | 读取小文本文件（常见文本扩展名，上限 256 KiB，可截断；含 NUL 报错） |
| `fileserver_download_file` | I | 下载到允许的本地根目录内（按原文件名保存），校验大小并返回 sha256；已存在且大小一致时返回 `status=exists` |

所有参数在 inputSchema 里带独立 description（`Annotated` + `Field`）。业务错误统一转 `ToolError`（`isError=true`，中文提示）。

## 配置

环境变量：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `FILE_SERVER_BASE_URL` | **必填，无默认值** | 根目录地址，如 `http://<host>:8081/files/` |
| `FILE_SERVER_DOWNLOAD_ROOT` | `/tmp/opencode` | 允许下载落盘的根目录；`dest_dir` 解析后必须在其内 |
| `FILE_SERVER_HTTP_TIMEOUT` | `30` | 请求超时秒数 |

OpenCode 全局配置示例（`~/.config/opencode/opencode.json` 的 `mcp.servers`，用 `uv tool run --offline` 从 GitHub 指定 commit 运行，离线复用 uv 缓存）：

```json
{
  "mcp": {
    "servers": {
      "apk-release": {
        "type": "local",
        "command": [
          "uv",
          "tool",
          "run",
          "--offline",
          "--from",
          "git+https://github.com/Linuxea/apk-release-mcp.git@<full-commit-sha>",
          "apk-release-mcp"
        ],
        "environment": {
          "FILE_SERVER_BASE_URL": "http://<host>:8081/files/"
        },
        "disabled": false,
        "timeout": { "catalog": 60000, "execution": 600000 }
      }
    }
  }
}
```

本地开发方式：

```bash
uv sync
uv run --directory /path/to/apk-release-mcp apk-release-mcp
```

（首次用 `uv tool run --from git+https://github.com/Linuxea/apk-release-mcp.git@<sha> ...` 预热缓存，之后再加 `--offline`。）

## 开发与测试

```bash
uv sync
uv run pytest tests/ -q                 # 离线单测（本地 mock HTTP 服务器）
uv run python scripts/protocol_test.py  # 协议层自测（auto + legacy 双模式，离线）
FILE_SERVER_BASE_URL=http://<host>:8081/files/ uv run python scripts/smoke_test.py  # 真实服务器只读 smoke
uv build                                # 构建验证
```

## 硬性约定

- 远程只读；下载只写本地且限制在 `FILE_SERVER_DOWNLOAD_ROOT` 内，不覆盖大小不符的已有文件。
- 下载用 `.part.<pid>` 临时文件，失败清理；大小与目录列表误差超过容差（1 KiB 与 0.1% 取小，至少 128 字节）或与 Content-Length 不符则中止。
- stdout 专用于 MCP 协议，日志只写 stderr。
- 目录页解析失败（0 行且不像目录列表页）报清晰中文错误，不返回空列表掩盖问题。

## 已知限制

- 目前按 Tomcat 默认目录列表的 HTML 结构解析（行内 `<a href="..."><tt>...</tt></a>` + 大小 + 日期三列）；其他服务器（nginx/Apache 默认索引）格式不同，需要另加解析适配。
- 递归搜索按目录逐个拉取目录页，最多扫描 100 个目录（`MAX_SEARCH_DIRS`），深度上限 10。
