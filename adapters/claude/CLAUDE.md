# landscape-cad-psd（Claude Code / Anthropic 适配指南）

本 Skill 用于从景观 CAD/DXF 自动生成可编辑的 Adobe Photoshop 彩平 PSD、PNG 与轻量 AI 视觉图。

## 最快接入方式

1. **优先 MCP 工具调用** 先在当前机器运行 `scripts/install_adapters.py --sync-configs`（或 `--print-mcp-config standard`）生成本机路径对应的 MCP 配置并合并到 Claude Code / Claude Desktop，即可直接调用全部 10 项工具：`landscape_doctor`、`landscape_list_styles`、`landscape_select_style`、`landscape_classify_cad`、`landscape_prepare_cad`、`landscape_inspect_psd`、`landscape_render_board`、`landscape_render_batch`、`landscape_verify_board`、`landscape_patch_board`。
2. **终端直接调用（零环境变量）** 无需手动配置 `NODE_PATH` 或 `.venv`，直接运行本 Skill 目录下的 `scripts/run_skill.ps1`、`scripts/run_skill.cmd` 或 `scripts/run_skill.sh`，默认返回精简 JSON。

```powershell
# 环境自检并预热 Photoshop
& "<skill-root>\scripts\run_skill.ps1" doctor --warm-ps

# 极速出图（fast 档，适配短超时与多轮迭代）
& "<skill-root>\scripts\run_skill.ps1" render `
  --source-job "<plan-job.json>" --dxf "<source.dxf>" --brief "<brief.json>" `
  --work "<fresh-work-dir>" --delivery "<fresh-delivery-dir>" `
  --style pale_editorial --profile fast
```

3. **避免路径转义出错** 可将 `{"tool": "...", "arguments": {...}}` 通过 `--input-json -` 经 stdin 传入 `scripts/landscape_cli.py`。

## 速度档位选择

- `fast` 输出完整 A3 300ppi 原生分层 PSD、PNG 与 `*-ai-preview.jpg`，跳过冗余对照图与重开探针。
- `balanced` 在原生保存后执行重开结构核查、缓存加速的 CAD 几何/树冠像素校验与 100 分美学审查。
- `strict` 保留全部 6 组开关对照图与编辑性探针，适合终稿商业签发。

更多风格、配植与规范细节见上级目录的 `SKILL.md` 与 `references/multi-ai-and-speed.md`。
