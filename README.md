# apk-file-server-mcp

面向 **Tomcat 默认目录列表**（如 `http://<host>:8081/apks/`）的只读 APK 文件服务器 MCP 服务器（stdio）。

基于 MCP Python SDK v2（`mcp>=2.3`，`MCPServer` 装饰器 API），同时兼容 2026-07-28 新协议与老式 `initialize` 握手。HTTP 只用标准库 `urllib`，且忽略环境代理变量（内网直连）。

## 服务特点

- 目标服务器是 Tomcat 默认 Servlet 生成的静态目录页，没有 API；本 MCP 解析目录 HTML 表格得到文件清单。
- 自动忽略 macOS 上传产生的 `._*` 垃圾文件（4 KiB AppleDouble）。
- 只读访问：不提供上传 / 删除 / 改名；下载只写本地并限制在指定根目录内。
- 单包可能很大（数百 MiB），下载走流式写入并校验大小。

## 工具清单（5 个）

工具名统一带 `apkfile_` 前缀（避免与其他 MCP 服务器撞名）。风险列：**R**=只读，**D**=破坏性，**I**=幂等；全部工具均为闭环域（`openWorldHint=false`）。

| 工具 | 风险 | 说明 |
|---|---|---|
| `apkfile_list_files` | RI | 列出目录内真实文件，可按 `app` / `ext` / `limit` 过滤，按 mtime 新→旧；返回 url、大小、mtime |
| `apkfile_latest_builds` | RI | 每个 App 最新一个安装包（默认只算 `.apk`，`include_aab=true` 纳入 `.aab`），尽力附带 version/build/channel |
| `apkfile_get_file_info` | RI | 单个文件元数据 + 同名配套文件 `related` |
| `apkfile_read_text_file` | RI | 读取小文本文件（仅 `.txt/.html/.htm`，上限 256 KiB，可截断） |
| `apkfile_download_file` | I | 下载到允许的本地根目录内，校验大小并返回 sha256；已存在且大小一致时返回 `status=exists` |

所有参数在 inputSchema 里带独立 description（`Annotated` + `Field`）。业务错误统一转 `ToolError`（`isError=true`，中文提示）。

## 配置

环境变量：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `APK_FILE_SERVER_BASE_URL` | **必填，无默认值** | 目录列表地址，如 `http://<host>:8081/apks/` |
| `APK_FILE_SERVER_DOWNLOAD_ROOT` | `/tmp/opencode` | 允许下载落盘的根目录；`dest_dir` 解析后必须在其内 |
| `APK_FILE_SERVER_HTTP_TIMEOUT` | `30` | 请求超时秒数 |

OpenCode 全局配置示例（`~/.config/opencode/opencode.json` 的 `mcp.servers`，用 `uv tool run --offline` 从 GitHub 指定 commit 运行，离线复用 uv 缓存）：

```json
{
  "mcp": {
    "servers": {
      "apk-file-server": {
        "type": "local",
        "command": [
          "uv",
          "tool",
          "run",
          "--offline",
          "--from",
          "git+https://github.com/Linuxea/apk-file-server-mcp.git@<full-commit-sha>",
          "apk-file-server-mcp"
        ],
        "environment": {
          "APK_FILE_SERVER_BASE_URL": "http://<host>:8081/apks/"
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
uv run --directory /path/to/apk-file-server-mcp apk-file-server-mcp
```

（首次用 `uv tool run --from git+https://github.com/Linuxea/apk-file-server-mcp.git@<sha> ...` 预热缓存，之后再加 `--offline`。）

## 开发与测试

```bash
uv sync
uv run pytest tests/ -q                 # 离线单测（本地 mock HTTP 服务器）
uv run python scripts/protocol_test.py  # 协议层自测（auto + legacy 双模式，离线）
APK_FILE_SERVER_BASE_URL=http://<host>:8081/apks/ uv run python scripts/smoke_test.py  # 真实服务器只读 smoke
uv build                                # 构建验证
```

## 硬性约定

- 远程只读；下载只写本地且限制在 `APK_FILE_SERVER_DOWNLOAD_ROOT` 内，不覆盖大小不符的已有文件。
- 下载用 `.part.<pid>` 临时文件，失败清理；大小与目录列表误差超过容差（≥1 KiB）或与 Content-Length 不符则中止。
- stdout 专用于 MCP 协议，日志只写 stderr。
- 目录页解析失败（0 行）报清晰中文错误，不返回空列表掩盖问题。
