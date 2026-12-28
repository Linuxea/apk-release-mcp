# AGENTS.md

APK 文件服务器 MCP 服务器（stdio）。MCP Python SDK v2（`MCPServer` 装饰器 API，`mcp>=2.3,<3`），HTTP 只用标准库 `urllib`（忽略环境代理，内网直连）。Python 3.12+，一律用 `uv`。无 lint / CI 配置，验证手段是离线测试 + 真实服务器只读 smoke。

## 命令

```bash
uv run pytest tests/ -q                 # 离线单测（tests/test_client.py 用本地 mock HTTP 服务器）
uv run python scripts/protocol_test.py  # 离线协议自测（auto + legacy 双协议，含 structuredContent 检查）
uv run python scripts/smoke_test.py     # 直调工具打真实服务器（只读，不下载）
uv build                                # 构建验证
```

改完代码至少跑前两个（加 `uv build`）。

## 结构

- `src/apk_file_server_mcp/client.py` — `ApkFileClient`：拉目录页 HTML、正则解析表格行（ignore `._*`）、`list_files` / `latest_builds` / `get_file_info` / `read_text_file` / `download_file`；业务错误抛 `ApkFileError`
- `src/apk_file_server_mcp/tools.py` — 5 个 MCP 工具，注册在模块级 `mcp = MCPServer("apk-file-server", ...)`；client 惰性单例 `get_client()`（`tools._client`）；`_safe` 把 `ApkFileError` 转 `ToolError`
- `src/apk_file_server_mcp/server.py` — stdio 入口（`apk-file-server-mcp` → `server:main`）
- `tests/test_client.py` — mock HTTP 服务器测试真实 HTTP/解析/下载/路径限制/大小校验
- `tests/test_tools.py` — Fake client 测参数转发与 ToolError 封装
- `scripts/protocol_test.py` — 内存 `Client(mcp, mode="auto"|"legacy")` 协议测试，含返回 dict 生成 structuredContent 的检查
- `scripts/smoke_test.py` — 真实内网服务器只读 smoke

## 增删工具时必须同步的地方

1. `scripts/protocol_test.py` 的 `EXPECTED_TOOLS` 集合 + `_ErrClient` / `_OkClient` 方法
2. `README.md` 的工具清单表与开头的「5 个」计数
3. `tests/test_tools.py` 的 import 列表 + `FakeClient`
4. `src/apk_file_server_mcp/tools.py` 的 `mcp` instructions（工具引导文案）

## 硬性约定与服务器坑

- 工具名必须带 `apkfile_` 前缀；所有工具返回 `dict[str, Any]`（mcp SDK 据此生成 structuredContent）
- 远程只读：不提供上传 / 删除 / 改名；下载只写 `APK_FILE_SERVER_DOWNLOAD_ROOT`（默认 `/tmp/opencode`）内
- 下载：先校验目标目录 `resolve().is_relative_to(root)`；已存在且大小一致返回 `status=exists`，大小不符拒绝覆盖；用 `.part.<pid>` 临时文件，异常清理；与目录列表大小容差 `max(1024, expected*0.001)`；有 Content-Length 时严格比对；返回 sha256
- 目录页行解析正则依赖 Tomcat 默认列表 HTML 结构（`<a href="..."><tt>...</tt></a></td><td align="right"><tt>大小</tt></td><td align="right"><tt>日期</tt></td>`）；解析 0 行直接报错，不能静默返回空列表
- 文件名来自 `href` 需 `unquote` + `html.unescape`；URL 用 `urljoin(base, href)`，不要二次编码
- 忽略环境代理（`ProxyHandler({})`），否则内网地址可能被代理转发
- `._*` 是 macOS AppleDouble 垃圾，解析时过滤掉
- 环境变量：`APK_FILE_SERVER_BASE_URL` 必填；`APK_FILE_SERVER_DOWNLOAD_ROOT`（默认 `/tmp/opencode`）与 `APK_FILE_SERVER_HTTP_TIMEOUT`（默认 30）可选
- 工具返回 `version/build/channel` 是从文件名正则猜测，仅作展示参考，不要当权威版本信息
