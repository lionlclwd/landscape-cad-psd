# landscape-cad-psd（通用 AGENTS.md 接入片段）

适用于 OpenCode、OpenClaw、Cline、Roo Code、Trae、Hermes、SClaw 及支持开放 Agent Skills 规范（`SKILL.md` / `AGENTS.md`）的任意 AI 代理架构。

## 统一调用通道

- **MCP stdio（首选）** 通过 `scripts/install_adapters.py --sync-configs` 或 `--print-mcp-config standard` 获取当前机器的 MCP 配置并注册 `scripts/mcp_server.py`，零第三方依赖，同时兼容 `Content-Length` 与 JSONL 帧格式。
- **统一 CLI（零环境变量）** PowerShell 调用 `scripts/run_skill.ps1`，CMD 调用 `scripts/run_skill.cmd`，Git Bash / WSL 调用 `scripts/run_skill.sh`。
- **无转义 JSON 通道** 将 `{"tool": "...", "arguments": {...}}` 通过 `--input-json -` 经标准输入传给 `scripts/landscape_cli.py`。
- **Python SDK 直调** 在 LangGraph / AutoGen / CrewAI / OpenAI Agents SDK / Google ADK 中直接导入 `scripts/landscape_cli.py` 的 `call_tool()` 与 `list_tools()`。
- **开放目录挂载** 运行 `scripts/install_adapters.py --targets all-detected,agents --apply --verify` 挂载全局目录，或 `--project-dir <项目目录> --apply` 部署项目级 `.agents/skills` 与多编辑器规则。

## 速度档位与视觉审图

- `fast` 跳过重开与开关对照图，保留完整 A3 300ppi 原生分层 PSD、PNG 与 `*-ai-preview.jpg`，适合短超时调用与多轮比选。
- `balanced` 在原生保存后执行 Photoshop 重开校验、指纹缓存加速的 CAD 几何与树冠像素核验及 100 分美学审查。
- `strict` 保留全部开关对照 PNG 与编辑性实测探针，适合商业终稿签发。
- 视觉审图默认读取 `*-ai-preview.jpg`，完整工程规范见 `SKILL.md` 与 `references/multi-ai-and-speed.md`。
