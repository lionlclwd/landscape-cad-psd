# 景观 CAD 与 PSD 彩平 · Landscape CAD to PSD

一套面向景观设计的开放 Agent Skill。它能预检总平 DXF，按经过核图的对象映射生成可编辑 Photoshop 彩平，将景观意向图重建为分层 DXF，并提供风格检索、植物配置、场地迁移和交付校核。

An open Agent Skill for landscape CAD and Photoshop workflows. Use the same repository through Agent Skills, local MCP, a JSON CLI, or Python. Raster-to-CAD conversion uses a reviewed object registration and produces an editable DXF, overlay and audit report.

## 选择彩平风格 / Choose a preset

查看 13 套内置预设的配图和统一 ID，选好后可用名称或 ID 调用。[选样图册](references/style-gallery.md)

可将自己的色板、投影和线宽保存成项目 JSON，在其他项目复用。[自定义预设](references/custom-style-presets.md)

## 安装 / Install

```bash
git clone https://github.com/lionlclwd/landscape-cad-psd.git
cd landscape-cad-psd
python -m venv .venv
```

进入虚拟环境后执行以下命令。Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`，macOS/Linux 使用 `source .venv/bin/activate`。CLI 与 MCP 需要 Python 3.11+。A3 原生渲染还需要 Windows 上可通过 COM 调用的 Adobe Photoshop。完整的 A3 分层预组装需要 Node.js 20+ 和 `npm ci`。

```bash
python -m pip install -r requirements.txt
python scripts/landscape_cli.py doctor --no-ps --json
python scripts/landscape_cli.py styles --json
```

## AI 工具接入 / AI integration

| 客户端能力 | 接入方式 |
| --- | --- |
| Agent Skills | 将本仓库作为 `landscape-cad-psd` 目录安装到客户端的 Skill 目录。若客户端读取 `.agents/skills`，可在项目中用 `python scripts/install_adapters.py --project-dir <project-dir> --dry-run` 预览，确认后改用 `--apply`。 |
| 本地 MCP stdio | 用 `python scripts/install_adapters.py --print-mcp-config standard` 生成 JSON。Codex 用 `codex`，VS Code 用 `vscode`。注册后从客户端的工具列表调用 `landscape_*`。 |
| 命令行或 Function Calling | 以 `python scripts/landscape_cli.py --input-json -` 读取标准输入。可从 [工具 Schema](adapters/tool-schemas.json) 导入 OpenAI、Anthropic、Gemini 等格式，再在有文件和运行权限的宿主进程中执行调用。 |
| Python | 将本仓库的 `scripts` 放入模块搜索路径，调用 `from landscape_cli import call_tool, list_tools`。 |
| 仅聊天或只读文件 | 提供 [SKILL.md](SKILL.md) 和所需参考文件，让 AI 生成命令和核图清单。制图由能访问项目文件和运行工具的环境完成。 |

MCP 服务与制图文件在你的电脑上运行。在线 AI 要运行脚本，需要能连接本地宿主或使用你配置的执行环境。各客户端配置入口见 [适配器说明](adapters/README.md)。

CLI 标准输入支持下面的调用体。

```json
{"tool":"landscape_list_styles","arguments":{}}
```

## 跑通样例 / Run the demo

以下步骤使用原创合成公园，输出到新目录。第一条制图命令输出可编辑 DXF、叠图和报告。后两条用于从 DXF 出 PSD。

```bash
python examples/create_demo.py demo-output
python scripts/reverse_colored_plan.py demo-output/raster-job.json --output demo-output/reverse
python scripts/landscape_cli.py prepare-cad --dxf demo-output/site.dxf --mapping demo-output/mapping.json --output demo-output/registered --json
```

在 Windows PowerShell 中运行下列命令。Photoshop 会保存分层 PSD、重开检查可编辑填色与树木定位路径，再输出 PNG 和叠图。

```powershell
./scripts/invoke_photoshop.ps1 -ScriptPath ./scripts/render_cad_plan.jsx -JobPath ./demo-output/registered/plan-job.json -ReceiptPath ./demo-output/photoshop-receipt.json
```

正式 A3 汇报板使用 `render` 或 `render-batch`，输入已登记的 CAD 与项目简报。可选的原板、树冠、石材和施工图资源按索引接入，具体要求见 [素材说明](assets/README.md) 和 [双向制作流程](references/cad-psd-workflow.md)。

运行 `python -m unittest discover -s tests` 和 `npm test` 验证公开版本。依赖特定项目源文件的用例在素材缺失时标记为跳过。

仓库原创源码和文档采用 MIT 许可证。第三方原板、项目底图及有权利限制的素材由使用者提供。[许可证](LICENSE)
