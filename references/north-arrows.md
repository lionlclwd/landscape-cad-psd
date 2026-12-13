# 同套指北针

打开[彩平风格素材清单](style-asset-guide.html)，选择预设、输出比例，输入图面角度，下载 16 mm 透明 SVG。每套预设锁定一种造型。角度只影响校样和下载，不会写回项目。图册的默认上方不是工程北向。

## 造型对应

| 风格 | 预设 ID | 指北针 |
| --- | --- | --- |
| 水彩虚实 | `watercolor-depth` | 水彩笔锋 |
| 柔冠灰铺 | `soft-canopy` | 矩尺折角 |
| 灰绿米白 | `muted-green-ivory` | 纤线开环 |
| 橄榄庭园 | `olive-courtyard` | 月洞庭印 |
| 林下青潭 | `woodland-pond` | 山脊等高 |
| 浅叶花境 | `light-leaf-border` | 花叶叠纸 |
| 圆冠碧园 | `round-canopy-garden` | 圆章路标 |
| 细叶条坪 | `fine-leaf-lawn` | 细叶分度 |
| 团冠暖庭 | `warm-canopy-court` | 林叶双瓣 |
| 湖蓝涟漪 | `blue-lake-ripples` | 潮汐航标 |
| 圆冠留白 | `round-canopy-minimal` | 庭院双环 |
| 暗底夜景 | `luminous-nightscape` | 星芒夜航 |
| 云水白枝 | `cloudwater-park` | 白枝水环 |

这是 13 套彩平预设的配套原创矢量，不是从参考图提取的指北针。场地类型与表现媒介并用时，造型跟随表现媒介。图签墨色、纸色、强调色、种植色和水色来自当前方案；对比度不足时优先保证判读，尊重禁色和锁色，不改原色板。图册展示默认配色；自定义品牌和禁色以项目出图为准。

## 登记项目北向

先在同一项目核准目标图框、北针的 N 端、块内轴线、嵌套旋转、镜像和视口变换。不同总图可能采用不同旋转，不能直接抄块的旋转角。不能仅凭 CAD 的 +Y、缺省文件头、指北针外形或冻结图层确认北向。证据不一致时询问设计人，只做标明“待确认”的校样。

核准后，在 `prepare-cad --mapping` 使用的映射或 `render`、`render-batch` 的 `--brief` 顶层加入下列两种写法之一。示例数值仅供演示，`source` 需替换为真实可追溯的依据。以简报为先，未指定时读取 `plan-job.json`；简报中 `"north_arrow": false` 可明确禁用。

```json
{"north_arrow":{"source":"已复核的总图编号与北针块句柄","cad_vector":[1,2],"size_mm":16}}
```

`cad_vector` 是已转入当前总图模型坐标的 `[北端X−南端X, 北端Y−南端Y]`，不是点坐标。只应用 CAD 到图面的线性变换，忽略平移。

```json
{"north_arrow":{"source":"设计方已确认的出图角度及版本","clockwise_deg":30}}
```

`clockwise_deg` 是最终图面正上方起的顺时针角度，向右为 90°，向左为 −90°。两种方向互斥，零向量、非有限值、缺来源或越界尺寸拒绝出图。`styles` 和 `select-style` 返回的 `north_arrow` 是预设说明，不是方向输入，不要整段复制到简报。

## Photoshop 出图与复核

- 标准横版 A3 300 ppi：预留页眉位置，无需遮盖地图。`size_mm` 是含 N 和留白的纸面直径，默认 16 mm，可选 12–16.5 mm，不随地图比例放大。无北向时保留原 X/Y/CAD 标识。
- `指北针 · 款名` 为独立图层组。针尖和 `北向 N` 是独立形状，N 位于针尖前方且始终正读。角度变化时重生成，手动旋转整组会同时转歪 N。非 A3 自定义版式用 `north_arrow.build_symbol` 单独传入中心、像素直径与图面角度，并留出净空。
- 在 `registration.json` 核对来源与角度；在 `audit.json` 核对 `north_arrow.status`、`measured_deg` 和 `max_error_px`。`drawn` 表示已绘制，`cad_axes` 表示沿用原轴。回读检查造型、可见性、实色、路径、角度以及与标题和图面的间距，不能替代对来源本身的复核。

在技能根目录使用配好本机依赖的 Python 和 Photoshop 生成全套样册，工作与交付目录均须是新目录：

```powershell
..\.venv\Scripts\python.exe scripts\export_north_arrows.py --scale 750 --work ..\验证结果\北针样册工作 --output ..\交付\北针样册
```

样册 PSD 以 512 px 放大排版方便编辑，另含 13 份 512 px 透明 PNG、13 份 16 mm SVG 和索引。调整预设或造型后运行 `scripts/build_case_guide.py --night <夜景校样.jpg>` 同步离线图册，再跑 `python -m unittest discover -s tests -p test_north_arrow.py`。
