# 景观 CAD 与 PSD 彩平 · Landscape CAD to PSD

一套面向景观设计的开放 Agent Skill。它能预检总平 DXF，按经过核图的对象映射生成可编辑 Photoshop 彩平，并提供风格检索、植物配置、场地迁移和交付校核。

An open Agent Skill for landscape CAD and Photoshop workflows. Use the same repository through Agent Skills, local MCP, a JSON CLI, or Python.

## 选择彩平风格 / Choose a preset

新增 [九套彩平、光影笔记与分类图册](assets/plan-collection/README.md)。在项目根目录运行 `python scripts/install_plan_collection.py`，下载并校验 [完整素材库](https://github.com/lionlclwd/landscape-cad-psd/releases/tag/plan-collection-v1)（约 3.42 GB）。解压后的项目可直接打开 `assets/plan-collection/index.html` 查看缩略图及预设。

查看 13 套内置预设的彩平小样和 ID，选好后可用名称或 ID 调用。[选样图册](references/style-gallery.md)

仓库自带预设树冠、地表、水面与铺装素材，可按 ID 浏览或下载。[素材清单](assets/plan-library/preset-assets.json)

可将自己的色板、投影和线宽保存成项目 JSON，在其他项目复用。[自定义预设](references/custom-style-presets.md)

## 识别与复刻彩平 / Replicate a plan

```bash
python scripts/landscape_cli.py replicate-plan --source assets/style-previews/woodland-pond.png --output plan-copy --json
python scripts/landscape_cli.py replicate-plan --source reference.jpg --target site.png --output site-restyled --json
```

也可通过 MCP 或 Python 调用 `landscape_replicate_plan`。PNG、JPEG、WebP 可拆成独立的 Photoshop 像素层，分层 PSD/PSB 会保留原生结构并建立素材索引。打开 `replica.psd` 或 `replica.psb` 编辑，对照 `review.png` 检查分类候选。命中风格时还会输出复用配方。[识别依据与核图](references/psd-analysis.md#快速复刻)

提供 `target` 时，以另一张已有彩平为底，按对应区域迁移色阶、细部纹理和可识别的白色水岸线，输出分层工作稿。`appearance.json` 可核对各类取样位置、迁移前后颜色与明暗范围。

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

以下步骤生成原创合成公园的 DXF 和项目映射，再登记 CAD 对象供 Photoshop 出图。

```bash
python examples/create_demo.py demo-output
python scripts/landscape_cli.py prepare-cad --dxf demo-output/site.dxf --mapping demo-output/mapping.json --output demo-output/registered --json
```

在 Windows PowerShell 中运行下列命令。Photoshop 会保存分层 PSD、重开检查可编辑填色与树木定位路径，再输出 PNG 和叠图。

```powershell
./scripts/invoke_photoshop.ps1 -ScriptPath ./scripts/render_cad_plan.jsx -JobPath ./demo-output/registered/plan-job.json -ReceiptPath ./demo-output/photoshop-receipt.json
```

正式 A3 汇报板使用 `render` 或 `render-batch`，输入已登记的 CAD 与项目简报。可用 `training.asset_source: bundled` 加载仓库内置素材，项目自带的外部纹理和施工图资源按项目索引接入。[素材说明](assets/README.md) · [双向制作流程](references/cad-psd-workflow.md)

运行 `python -m unittest discover -s tests` 和 `npm test` 验证公开版本。依赖特定项目源文件的用例在素材缺失时标记为跳过。

仓库源码、文档和随附的 13 套预设切片采用 MIT 许可证。[许可证](LICENSE)
