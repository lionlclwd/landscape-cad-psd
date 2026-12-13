# landscape-cad-psd（GitHub Copilot / VS Code Agent 适配指南）

调用本机景观彩平 Skill 时，VS Code 工作区优先合并 `adapters/vscode/mcp.json`（`servers` 格式，可用 `scripts/install_adapters.py --print-mcp-config vscode` 按当前机器生成），其他支持 `mcpServers` 的客户端使用 `adapters/mcp-config.json`，终端调用使用 `scripts/run_skill.ps1` / `scripts/run_skill.cmd` / `scripts/run_skill.sh`，避免手写脆弱的 Photoshop JSX 或硬编码 `NODE_PATH`。

## 核心命令

- `run_skill.ps1 doctor --warm-ps` 检查环境并预热 Photoshop。
- `run_skill.ps1 styles` 查看 11 套内置风格、配色策略与速度档位。
- `run_skill.ps1 classify-cad --dxf <file.dxf>` 与 `inspect-psd --source <file.psd> --output <dir>` 完成首尾 CAD/PSD 预检与拆解。
- `run_skill.ps1 render --profile fast|balanced|strict ...` 一键出图并返回精简 JSON 指标与产物路径。
- `run_skill.ps1 verify --verify-level fast|balanced|strict ...` 使用指纹缓存独立回读 PSD 与 DXF。
- `landscape_patch_board` 支持 `cutout`、`patch-region`、`replace-region`、`retype-box` 四类结构化局部修图。

完整工程约束与规范检查见 `SKILL.md`。
