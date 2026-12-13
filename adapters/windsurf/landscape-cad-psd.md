---
trigger: glob
globs: "**/*.dxf,**/*.psd,**/plan-job.json,**/*-print.json"
---

# landscape-cad-psd（Windsurf / Cascade 规则）

制作、切换风格、CAD 预检、回读核验或局部修补景观彩平时，优先通过 MCP 服务 `scripts/mcp_server.py`（配置由 `scripts/install_adapters.py --sync-configs` 生成）或统一入口 `scripts/run_skill.ps1` / `scripts/run_skill.sh` 调用。

- 首次执行先调用 `doctor --warm-ps` 预热 Photoshop COM 并确认 Python、Node、`ag-psd` 与 ICC 路径就绪。
- 迭代比选使用 `--profile fast`，日常正式交付使用 `--profile balanced`，商业终稿签发使用 `--profile strict`。
- 多风格对比使用 `render-batch`，局部修补优先走结构化 `landscape_patch_board`（`cutout`、`patch-region`、`replace-region`、`retype-box`）。
- 多模态审图优先读取交付目录自动生成的 `*-ai-preview.jpg`。
