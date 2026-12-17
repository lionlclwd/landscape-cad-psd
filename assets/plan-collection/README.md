# 九套彩平与原尺寸素材

在解压后的项目中打开 [图册](index.html)，点选车辆、人物、比例尺、指北针、木平台、木栈道、木铺装、健身器材或色叶树种。快捷按钮检索九套总图，配套素材可按来源、用途和格式筛选。组合层能从多个分类找到。图中标注的候选项需结合原图核实，色叶按冠色检索，树种以项目苗表为准。

## 安装原图

在项目根目录使用 Python 3.11 或更高版本运行以下命令。安装器下载 16 个分包，逐包校验后写入本目录的 plans 和 supply，最后核对 2,382 条素材的 SHA-256。请预留约 4 GB 空间。

```sh
python scripts/install_plan_collection.py
```

已从 [Release](https://github.com/lionlclwd/landscape-cad-psd/releases/tag/plan-collection-v1) 下载所有 collection-*.zip 时，运行 `python scripts/install_plan_collection.py --from-dir 下载目录`。安装完成后，图册缩略图链接到原尺寸文件。

## 选择风格

展开图册中的九套预设与光影笔记。渲染时传入 `--style-recipe assets/plan-collection/presets/residential.json`。项目预设沿用基础风格的树冠和材质，覆盖色板和树影参数。配套素材可按场景另选。山地默认用 hills，小区和山地小区默认用 residential，显式选择优先。

| 预设 | 文件 |
|---|---|
| 公园绿地 | [park](presets/park.json) |
| 居住区 | [residential](presets/residential.json) |
| 平面 | [meadow](presets/meadow.json) |
| 滨水山林 | [hills](presets/hills.json) |
| 生态公园 | [eco](presets/eco.json) |
| 示范区 | [showcase](presets/showcase.json) |
| 竞赛风 | [competition](presets/competition.json) |
| 街头绿地 | [street](presets/street.json) |
| 郊野公园 | [country](presets/country.json) |

[光影记录](lighting.json) 包含原图指纹、取色位置、投影来源和图层编号。[总图图层](layers.json) 收录 2,026 个提取图层。[配套索引](supply.json) 收录 174 份原件和 182 个提取图层。所有素材路径相对于本目录。
