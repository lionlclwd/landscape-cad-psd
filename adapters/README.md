# 多 AI 架构适配总览

`landscape-cad-psd` 采用单核多壳结构，所有业务逻辑收敛在 `scripts/landscape_cli.py` 与 `scripts/mcp_server.py`，通过开放 Skill 规范、MCP 协议、多厂商 Function Calling Schema 与零配置 CLI 同时适配主流 AI 架构与模型族。

## 架构支持矩阵

| AI 架构 / 平台 | 原生发现方式 | 工具调用通道 | 适配文件 |
| --- | --- | --- | --- |
| Codex | `SKILL.md` + `agents/openai.yaml` | MCP TOML / CLI | `agents/openai.yaml` · `adapters/codex/mcp-config.toml` |
| Anthropic Claude Code / Desktop | `SKILL.md` + `CLAUDE.md` | MCP / CLI / Anthropic Schema | `adapters/claude/CLAUDE.md` · `adapters/mcp-config.json` |
| Google Gemini CLI / Antigravity | `SKILL.md` + `GEMINI.md` | MCP / CLI / Gemini Schema | `adapters/gemini/GEMINI.md` · `adapters/mcp-config.json` |
| Cursor | `.mdc` Rules + `SKILL.md` | MCP / CLI | `adapters/cursor/landscape-cad-psd.mdc` · `adapters/mcp-config.json` |
| Windsurf / Cascade | `.md` Rules + `SKILL.md` | MCP / CLI | `adapters/windsurf/landscape-cad-psd.md` · `adapters/mcp-config.json` |
| GitHub Copilot / VS Code Agent | `copilot-instructions.md` + `SKILL.md` | VS Code MCP (`servers`) / CLI | `adapters/copilot/copilot-instructions.md` · `adapters/vscode/mcp.json` |
| OpenCode / OpenClaw / Cline / Roo / Trae / Hermes / SClaw / CC-Switch | `SKILL.md` + `AGENTS.md` | MCP / `run_skill.sh` / `.ps1` / `.cmd` | `adapters/universal/AGENTS.md` · `adapters/mcp-config.json` |
| 开放 Agent Skills 通用标准（`~/.agents/skills` & `.agents/skills`） | `SKILL.md` + `AGENTS.md` | MCP / CLI / JSON stdin | `install_adapters.py --targets agents` · `--project-dir <dir>` |
| OpenAI Agents (Chat / Responses / Strict) / Anthropic SDK / Google ADK / LangGraph / AutoGen / CrewAI / Dify / Qwen / DeepSeek | `tool-schemas.json` + Python API | Function Calling / `call_tool()` / `--input-json` / MCP | `adapters/tool-schemas.json` · `scripts/landscape_cli.py` |

## 一键巡检与挂载

```powershell
# 只读巡检本机已安装的 AI 架构目录与挂载状态
& "<venv-python>" "<skill-root>\scripts\install_adapters.py" --check

# 预览本机已检测到的全部 AI 架构挂载（不改动磁盘）
& "<venv-python>" "<skill-root>\scripts\install_adapters.py" --targets all-detected,agents --dry-run

# 一键挂载到本机已检测到的全部 AI 架构 + 通用 ~/.agents/skills，并同步 Schema 与 MCP 配置
& "<venv-python>" "<skill-root>\scripts\install_adapters.py" --targets all-detected,agents --apply --verify --sync-schemas --sync-configs

# 按需部署项目级适配器（.agents/skills、Cursor/Windsurf/Copilot 规则与 .mcp.json/.vscode/mcp.json）
& "<venv-python>" "<skill-root>\scripts\install_adapters.py" --project-dir "<project-dir>" --apply
```
