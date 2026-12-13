# landscape-cad-psd（Gemini CLI / Antigravity 适配指南）

本 Skill 通过离线并发备料、并行 PSD 预组装与 Adobe Photoshop 原生落盘生成可编辑景观彩平，内置三档速度配置与精简 JSON 协议。

## 调用入口

- **MCP 协议** 先通过 `scripts/install_adapters.py --sync-configs` 或 `--print-mcp-config standard` 生成本机配置并注册 `scripts/mcp_server.py`，零第三方依赖，支持 `Content-Length` 与 JSONL 两种 stdio 帧格式。
- **Function Calling** 从 `adapters/tool-schemas.json` 读取已清洗的 `gemini` 字段 `functionDeclarations`（已剔除 `additionalProperties`、`default` 与无参函数的空 `parameters`），服务端转发至 `scripts/landscape_cli.py --input-json -` 或 Python SDK `call_tool()`。
- **Shell 一键调用** 运行 `scripts/run_skill.ps1`（PowerShell）、`scripts/run_skill.cmd`（CMD）或 `scripts/run_skill.sh`（Bash），自动定位 `.venv`、`node`、`ag-psd`、ICC 色彩配置与共享 CAD 缓存。

## 常用命令

```powershell
& "<skill-root>\scripts\run_skill.ps1" doctor --warm-ps
& "<skill-root>\scripts\run_skill.ps1" styles
& "<skill-root>\scripts\run_skill.ps1" render-batch `
  --source-job "<plan-job.json>" --dxf "<source.dxf>" --brief "<brief.json>" `
  --work-root "<work-root>" --delivery-root "<delivery-root>" `
  --styles "pale_editorial,luminous-nightscape" --profile fast
```

## 视觉检查建议

每次出图会自动生成约 1600px 宽的 `*-ai-preview.jpg`，用于多模态模型快速审图，完整印刷交付仍使用同目录的 `.psd` 与 `.png`。详细流程见 `SKILL.md` 与 `references/multi-ai-and-speed.md`。
