# Photoshop 彩平提速与多 AI 架构适配说明

## 设计目标

1. 将 A3 300 ppi 可编辑分层彩平的 Photoshop 端到端耗时从早期的 65–108 秒压缩至适配短超时与轻量模型的区间，且默认不牺牲可编辑图层、矢量蒙版与印刷分辨率。
2. 保持“单核多壳”结构，全部业务逻辑收敛在 `scripts/landscape_cli.py` 与 `scripts/mcp_server.py`，同时兼容多种 AI 模型族与主流 Agent 架构。

## 三档速度模式

| 模式 | 早期样张热缓存耗时 | Photoshop 原生操作 | 回读审计范围 | 适用场景 |
| --- | --- | --- | --- | --- |
| `fast` | 约 7–13 秒 | 打开预组装 PSD、排版文字、保存正式 PSD、直接导出 PNG | 尺寸/300ppi/ICC/图层总数/合成图一致性/美学评分 | 轻量模型、短超时调用、多轮草图与风格比选 |
| `balanced` | 约 12–19 秒 | 保存 PSD 后关闭并重开、校验结构与字体框、导出重开 PNG | `fast` 全部项 + 缓存加速 79 面 DXF 边界与 244 树冠像素核验 + 100 分美学卡 | 日常正式汇报交付（默认推荐） |
| `strict` | 约 22–34 秒 | 重开校验 + 全部开关对照 PNG + 内存中文字/树冠/矢量编辑实测 | `balanced` 全部项 + 全部图层开关对照、草坪底纹隔离与意向材质对比 | 商业终稿签发与全量回归测试 |

## 全链路提速机制

2026-12-12 的新城双风格 A3 对照复用了同一份原生笔刷底稿。两轮 `balanced` 总耗时单路 86.14 / 92.20 秒，双路 60.08 / 54.20 秒，两个风格逐像素回读一致。按实际项目的 `total_wall_seconds` 评估吞吐量，各板的阶段耗时可能重叠。复跑设置与原生回读

- **零配置共享缓存**：`runtime_env.py` 自动定位 `.venv` Python、`node`、`ag-psd`、sRGB ICC 与共享缓存目录 `.cache/landscape-cad-psd`。CAD 解析（`registered_scene`）、Photoshop 原生笔刷底稿（`native_brush`）与 DXF 核验提取（`dxf_verify_cache.py`）均以源 DXF 完整 SHA-256 为指纹，避免重复解析 70MB 以上 DXF 或反复触发 `paint_site.jsx`。
- **单波全并行备料**：`prepare_print_board.py` 将笔刷底板、草坪叠加、参考细节、全部树冠切片、材质贴图、线稿与树冠阴影放入同一并发池提交，并把中间缓存 PNG 设为 `compress_level=1`（无损且读写更快），节点放大图双视角并行渲染并缓存树冠切片。
- **多线程原生 PNG 解码预组装**：`stage_layered_psd.cjs` 内置基于 Node 原生 C++ `zlib` 与 `worker_threads` 的多线程 PNG 解码器（自动定位 `ag-psd`，遇非标准 PNG 自动回退 `pngjs`），将 150–210MB 分层预组装压至约 1.2–1.6 秒。
- **Photoshop 精简往返**：`finish_layered_psd.jsx` 在 `fast` 与 `balanced` 档跳过 6 张全画幅开关对照 PNG 导出与编辑探针，同时保持文字、矢量形状与单株树冠 100% 原生可编辑；`balanced` 与 `strict` 档仍强制关闭重开验证落盘文件。
- **指纹加速回读与批量流水线**：`verify_print_board.py` 接入 `dxf_verify_cache.py` 并在树冠像素校验中按规格去重缓存；多风格批量出图通过 `landscape_cli.py render-batch` 让 CPU 备料/预组装/回读和串行 Photoshop COM 锁相互重叠。

## 面向不同 AI 模型的容错与省流设计

- **免环境声明**：模型无需设置 `NODE_PATH`、`PYTHONUTF8` 或寻找 `.venv` 路径，直接调用 `scripts/run_skill.ps1`、`scripts/run_skill.cmd`、`scripts/landscape_cli.py` 或 MCP 工具。
- **消除 Shell 转义错误**：支持 `landscape_cli.py --input-json <file | ->`，小参数或弱 Shell 模型可直接通过 JSON 标准输入调用任意工具，规避 PowerShell/CMD 中文路径与引号转义问题。
- **精简结构化返回**：默认输出约 20 行结构化 JSON（耗时、文件路径、核心边界误差与美学得分），避免刷爆小上下文模型；需要完整报告时加 `--full`。
- **AI 视觉轻量预览图**：每次出图自动并行生成约 1600px 宽的 `*-ai-preview.jpg`（约 200–400KB），多模态模型可直接读图审查而无需加载 30MB 以上 A3 印刷 PNG。
- **工具覆盖首尾链路**：`landscape_doctor`、`landscape_list_styles`、`landscape_select_style`、`landscape_classify_cad`、`landscape_prepare_cad`、`landscape_inspect_psd`、`landscape_render_board`、`landscape_render_batch`、`landscape_verify_board`、`landscape_patch_board`（支持结构化 `operation` 字段：`cutout`、`patch-region`、`replace-region`、`retype-box`），并统一导出 MCP、OpenAI Chat、OpenAI Responses、OpenAI Strict、Anthropic 与清洗后的 Gemini Schema。

## 多 AI 架构接入方式

| AI 架构 | 发现与规则文件 | 推荐调用方式 | 本地挂载命令 |
| --- | --- | --- | --- |
| OpenAI Codex | `SKILL.md` + `agents/openai.yaml` + `adapters/codex/mcp-config.toml` | MCP TOML / CLI | `install_adapters.py --targets codex --apply` |
| Anthropic Claude Code / Desktop | `SKILL.md` + `adapters/claude/CLAUDE.md` | MCP / CLI / Anthropic Schema | `install_adapters.py --targets claude --apply` |
| Google Gemini CLI / Antigravity | `SKILL.md` + `adapters/gemini/GEMINI.md` | MCP / CLI / Gemini Schema | `install_adapters.py --targets gemini,antigravity --apply` |
| Cursor / Windsurf / Cline | `adapters/cursor/landscape-cad-psd.mdc` | MCP / CLI | `install_adapters.py --targets cursor --apply` |
| GitHub Copilot / VS Code Agent | `adapters/copilot/copilot-instructions.md` + `adapters/vscode/mcp.json` | VS Code MCP (`servers`) / CLI | `install_adapters.py --targets copilot --apply` |
| 开放 Agent Skills 通用目录（`.agents/skills`） | `SKILL.md` + `adapters/universal/AGENTS.md` | MCP / CLI / `run_skill.sh` | `install_adapters.py --targets agents --apply` 或 `--project-dir <项目目录> --apply` |
| OpenAI Agents (Chat/Responses/Strict) / LangGraph / AutoGen / Dify / Qwen / DeepSeek | `adapters/tool-schemas.json` + `adapters/manifest.json` | Function Calling + `call_tool()` / `--input-json` / MCP | 直接读取 `adapters/tool-schemas.json` |

## 常用验证命令

```powershell
# 1. 环境与 Photoshop COM 自检（可选 --warm-ps 预热）
./scripts/run_skill.ps1 doctor --warm-ps

# 2. 单图出图（fast / balanced / strict）
./scripts/run_skill.ps1 render `
  --source-job "<plan-job.json>" `
  --dxf "<source.dxf>" `
  --brief "<brief.json>" `
  --work "<fresh-work-dir>" --delivery "<fresh-delivery-dir>" `
  --style round-canopy-minimal --profile balanced

# 3. 多风格流水线批量出图
./scripts/run_skill.ps1 render-batch `
  --source-job "<plan-job.json>" --dxf "<source.dxf>" --brief "<brief.json>" `
  --work-root "<work-root>" --delivery-root "<delivery-root>" `
  --styles "cloudwater-park,round-canopy-minimal,luminous-nightscape" --profile fast

# 4. 检查并挂载全部已检测到的本地 AI 架构目录
python scripts/install_adapters.py --check

# 5. 同步当前机器的 MCP 配置文件与多厂商 Tool Schema，或部署到指定项目目录
python scripts/install_adapters.py --sync-schemas --sync-configs
python scripts/install_adapters.py --project-dir "<project-dir>" --dry-run
```
