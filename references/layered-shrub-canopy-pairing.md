# 多层灌木线与高/中/低乔木搭配及灌木球开关规范

本规范基于三套真实绿化施工图 CAD 实测建立，配套结构化规则表见 [分层配植规则表](layered-shrub-canopy-rules.json)。调用时严格保留已确认的「多层灌木线与乔木叠图」原画法形式（闭合外圈 `SHRUB-EDGE`、逐层内偏圈 `SHRUB-OFFSET-*`、跨相邻两圈原生短圆弧 `SHRUB-DIVIDER` 及左右同尺开关图），在此基础上完整落实 **多层次灌木线按需自由调整**、**高乔 / 中乔 / 低乔三级搭配** 与 **是否配置灌木球（`include_shrub_balls`）显式选项**。

> 最外层灌木/地被线的样式选型（自然式大弧度/自由曲线、规则式线条/块状）、五类场地放线手法（主路、大草地、建筑旁、小区园路旁防平均弧线对比、重要节点呼应）及极简 G1 复合圆弧光顺算法，详见 [景观地被线与最外层灌木线手法运用规范](groundcover-line-methods.md) 与 [外圈灌木线规则表](outer-shrub-line-rules.json)。

## 一、三套绿化施工图 CAD 实测对照

| 实测维度 | ZW 植物施工图（滨水公园多层灌木带） | 安康运动公园（公园疏林花灌式） | 划船社区 09 地块（精细住宅有球式） |
|---|---|---|---|
| 高乔 `high` | 4,937 株（香樟/朴树/国槐/枫香/复叶栾/池杉等），外圈内进深中位 **1.83 m**（P75=3.76 m），一区距中央草坪中位 **5.98 m** | `01 常绿/落叶大乔` **500 株**，H 中位 **8.25 m**（7.25–10.50 m），P 中位 **4.75 m**（4.25–5.50 m） | `A997C` 大乔 **180 株**（沙朴/香樟/榉树/黄山栾），H **6.5–8.0+ m**，P **4.0–5.0+ m**，距土边中位 **1.45 m** |
| 中乔 `mid` | 602 株（红果冬青/桂花/樱花/合欢/枇杷等），外圈内进深中位 **1.05 m**，一区距中央草坪中位 **5.56 m** | `02 常绿/落叶乔木` **822 株**，H 中位 **7.50 m**（常绿中乔 4.75–5.50 m），P 中位 **3.25 m**（2.75–4.25 m） | `A997C/A990C` 中乔 **116 株**（金桂A/高杆樱/吉野樱A/胡柚），H **4.0–5.5+ m**，P **3.5–4.0+ m**，距土边中位 **1.56 m** |
| 低乔 `low` | 604 株（红枫/紫薇/垂丝海棠/花碧桃/红梅等），一区前景 P25 距草坪仅 **2.21 m**，贴近灌木前肩挑出 | `03 常绿/落叶亚乔` **1,002 株**，H 中位 **3.75 m**（3.25–4.25 m），P 中位 **3.25 m**（2.75–3.75 m） | `A990C` 小乔 **139 株**（鸡爪槭/红梅/紫荆/紫薇/海棠/茶花），H **2.5–3.5 m**，P **2.0–3.0 m**，距土边中位 **1.49 m** |
| 高:中:低株数比 | 骨架大乔主导，一区草坪周圈约 **2.5 : 1.2 : 1.0** | 全园显式三层 **1.0 : 1.64 : 2.00** | 住宅地面 **1.55 : 1.00 : 1.20** |
| 灌木球 `ball` | **0 株修剪球**（仅 `0-pt-点缀灌木` 879 株，距高乔中位 2.28 m） | **0 株入平面**（图例 `FE0/FE1` 未落地，改用 `04 灌木` 丛生花灌 488 株，H 1.25–2.35 m） | **244 株 / 11 档**（H 0.80–1.40 m，P 1.01–1.80 m），距土边中位 **0.79 m**（仅乔木进深的一半） |
| 同层间距比 `d/((P1+P2)/2)` | 高-高 **1.20** · 中-中 **1.17** · 低-低 **1.12** | 高-高 **1.13** · 中-中 **0.91** · 低-低 **0.88** · 丛灌 **0.85** | 高-高 **1.32** · 球-球 **1.30**（中位 1.65 m）· 低-球 **1.30**（中位 2.52 m） |

## 二、多层灌木线 × 高/中/低乔木耦合设计法则

从开放草坪或园路观赏面向背景硬边推进，**平面环带深度**与**竖向冠层高度**必须严格同向递进：

1. **外带 `FILL-BAND-1`（临草坪/园路，带宽 0.90–1.45 m，灌高 0.15–0.40 m）**
   - 下层采用低矮整齐地被或低灌（如阔叶麦冬、杜鹃、小叶栀子、毛鹃），沿草坪侧以切向圆弧拉出宽肩、窄腰与草坪开口。
   - **开启灌木球时**：将灌木球（`ball`，H 0.8–1.4 m）优先落于外带内缘或外带/中带短圆弧分种缝处（距土边 0.6–1.4 m），压实品种接缝并强化宽肩前缘、转角与入口两翼。
   - **关闭灌木球时**：外带保持干净流畅的自然曲线，不放置修剪球；必要时在视觉节点由一株轻盈低乔（`low`）从外带内侧探出枝冠。
2. **中带 `FILL-BAND-2`（过渡环带，带宽 0.85–1.25 m，灌高 0.40–0.75 m）**
   - 下层以中层色叶/花灌（如茶梅、金叶女贞、金森女贞、海桐、花叶良姜）通过错位短圆弧分段换种，短弧端点严格落在相邻两条闭圈上。
   - 树层主力为 **低乔 `low`**（H 2.2–4.0 m，P 2.0–3.2 m，如鸡爪槭、紫薇、红梅、垂丝海棠）与 **中乔 `mid`**（H 4.0–6.5 m，P 3.0–4.2 m，如金桂、染井吉野樱、广玉兰、红果冬青）的翼侧伴树，形成中景起伏与近人花期。
3. **内芯 `FILL-CORE` 与深内带（主肩核心与背侧，灌高 0.65–1.20 m 或耐荫基底）**
   - 芯部保持完整不碎切（小残片并回外层），在无灌木球模式下优先选用较高耐荫灌木（如阔叶十大功劳、八角金盘、南天竹、海桐）提供 0.7–1.2 m 的自然中下层体积。
   - 树层主力为 **高乔 `high`**（H ≥ 6.5 m，P ≥ 4.0 m，如香樟、朴树、银杏、榉树、黄山栾树、枫香），树心稳固落入芯部或最深内带（主肩处），树冠允许自然跨过内偏灌木线甚至轻探草坪边缘，形成主骨架与天际线重心。
4. **层间平面间距与冠缘控制**
   - **同层高乔 `high-high`**：间距比 `1.02–1.14`（自然疏群最高 1.32），保证每株骨架大冠清晰可读，不挤成平板。
   - **同层中乔/低乔 `mid-mid`、`low-low`**：间距比 `0.90–1.04`，允许花乔与中乔冠缘轻搭形成连贯林冠云。
   - **跨层 `high-mid`、`high-low`、`mid-low`**：因竖向存在 2–5 m 高差，平面冠缘允许适度投影嵌套（间距比 `0.78–0.92`，但树心净距不小于 `max(soil_r1, soil_r2) + 0.85 m` 且 ≥ 1.9–2.4 m），且低乔偏向高乔的观赏/受光侧，避免偏冠与完全遮挡。
   - **窄腰与开口留白**：窄腰（可种净宽 < 2.5–3.3 m）与入口/视线通道留给低灌和开放草坪，严禁均匀等距塞满。

### 按地块最大可种宽度（内切圆直径 `W`）选配层数

| 可种宽度 `W` | 建议灌木线层数 | 乔木层级组合 | 开启灌木球（`include_shrub_balls: true`） | 关闭灌木球（`include_shrub_balls: false`） |
|---|---|---|---|---|
| `W < 1.8 m` | 1 层低地被 | 零株或单列轻盈低乔 | 仅带端/非视线遮挡处疏点低档小球，不塞大乔 | 纯低地被/宿根连续收边 |
| `1.8 – 3.5 m` | 1–2 层（外低内中） | 低乔为主，宽端补中乔 | 宅前低乔短列 + 株间/带端疏点 1–2 株灌木球 | 外低内中 2 层灌木带 + 错落低乔/中乔 |
| `3.5 – 6.5 m` | 2–3 层（外圈+1–2 偏圈+短弧） | 高乔（1–2）+ 中乔（1–3）+ 低乔（2–3） | 宽肩高/中/低三级成丛 + 前缘/转角 2–3 球不等边三角丛 | 3 层阶梯灌木带（外低→中中→内高）+ 高/中/低乔（适当多配 1 株前缘低乔） |
| `W ≥ 6.5 m` | 3 层完整（外带+中带+大芯部） | 完整高/中/低复层树群（约 `1 : 1.0–1.5 : 1.2–2.0`） | 主肩高乔立芯 + 翼侧中低乔 + 前缘压缝与入口两翼分组球 | 芯部配 H0.7–1.2 m 中高灌木 + 高/中/低复层树群（必要时辅以自然丛生花灌），零修剪球 |

## 三、是否配置灌木球（`include_shrub_balls`）选项决策

在启动配植前，先确认项目是否配置修剪灌木球：

- **配置灌木球（`include_shrub_balls: true` / `--shrub-balls`）**
  - **适用场景**：精致住宅小区、入口门庭、礼仪折角、宅前中层节律、需要四季常绿清晰几何体量压住地被换种缝的项目（如划船社区 09）。
  - **关键控制**：灌木球单独成层（`SHRUB-BALL` / `灌木球`），距土边较浅（0.6–1.4 m），自然岛用 2–3 株不等边三角成丛（球心距 1.35–2.50 m），长园路按 5.0–6.3 m 疏点；**灌木球绝不可替代应配乔木/小乔的地块树心**。
- **不配置灌木球（`include_shrub_balls: false` / `--no-shrub-balls`）**
  - **适用场景**：现代自然式公园、生态滨水绿带、疏林草坪、现代极简住宅或业主明确要求“不要修剪球、要自然松弛感”的场地（如 ZW 施工图、安康运动公园）。
  - **防“树脚发空”三项补偿动作**：
    1. 灌木线采用**外低 → 中中 → 内高** 2–3 层阶梯高度（芯部 0.65–1.20 m）承接体量过渡；
    2. 将低乔/小乔（H 2.2–4.0 m，低分枝观花观叶树种）适度前移至中前带肩部，拉近冠下与灌木顶的距离；
    3. 公园大尺度地块可改用自然株型丛生花灌（紫丁香/木槿/紫薇/连翘等，非修剪球）衔接低乔。
- **开关优先级**：命令行 `--shrub-balls` / `--no-shrub-balls` > 单地块 `site.include_shrub_balls` > 块级 `canopy.include_shrub_balls` / `residential.include_shrub_balls` > 简报顶层 `brief.include_shrub_balls` > 默认 `true`（兼容旧简报）。

## 三点五、多层次灌木线按需自由调整（层数 / 带宽 / 分组 / 分种弧）

在严格保持「闭合外圈 + 逐层内偏闭圈 + 仅跨相邻两圈的原生短圆弧」拓扑不变量的前提下，用户可随时按场地尺度和造价定位自由调节灌木线层数与形态：

| 可调参数（JSON / CLI） | 作用说明 | 典型用法 |
|---|---|---|
| `shrub_layers` / `--shrub-layers` | 指定总层数（含芯部），支持 `1`/`2`/`3`/`4`/`5` 或 `auto`（按最大内切宽 `W` 自动匹配） | `--shrub-layers 2`（简配两层）、`--shrub-layers 4`（宽肩四层）、`--shrub-layers auto` |
| `widths_m` / `--shrub-widths` | 自由定义从外到内逐层内偏带宽（米），`single`/`none`/`0` 表示纯单层外圈 | `--shrub-widths 1.35,1.05,0.85`（直接生成 4 层） |
| `band_scale` / `--band-scale` | 按正数比例整体收紧或加宽各层带宽，并同步安全缩放回头半径 | `--band-scale 0.85`（收紧 15%）、`--band-scale 1.15`（加宽 15%） |
| `group_overrides` / `--group-layers` / `--group-widths` | 按组团或地块编号独立设定层数与带宽，同一张图内宽肩做 4 层、短湾做 2 层 | `--group-layers G1=4,G2=3,G3=2`、`--group-widths "G1=1.10/0.95/0.80;G3=1.05"` |
| `divider_mode` / `--auto-dividers` / `--divider-mode` | 短圆弧分种控制：`manual`（仅手动）、`auto`（全自动错位短弧）、`hybrid`（已有环带保留手动、新增环带自动补弧） | `--auto-dividers --divider-spacing 7.5 --divider-sagitta-ratio 0.14` |
| `outer_radius_m` / `min_component_area_m2` / `min_component_width_m` | 微调自由外缘圆角与末圈收尽阈值，防止狭腰留下不可种植碎面 | `--outer-radius 0.8 --min-component-area 5.5 --min-component-width 1.6` |

- **参数优先级**：CLI 按组团覆写（`--group-layers` / `--group-widths`）> CLI 全局覆写（`--shrub-layers` / `--shrub-widths` / `--band-scale`）> 组团/地块行内参数 > `brief.shrub_linework.group_overrides[id]` > `brief.shrub_linework` 全局默认 > 原简报 `widths_m`。
- **自动安全保护**：增加层数时自动补齐带宽、回头半径与错位短圆弧并轮换品种表；减少层数或缩窄带宽时自动裁除越界手动短弧并限幅回头半径，保证内偏闭圈不自交、不碎裂、面积严格闭合。

## 四、技能调用方法

### 1. 多层灌木线自由调层 + 高/中/低乔木 + 可选灌木球 + 双联叠图（`groups` 入口）

沿用 `scripts/shrub_linework.py` 与统一入口 `scripts/landscape_cli.py layered-planting`，一键输出分层 DXF、校验报告与原版双联同尺叠图（`--render-sheet`，底层调用 `scripts/render_layered_sheet.py`）：

```powershell
# 1) 标准三层 · 关闭灌木球 vs 开启灌木球（同步输出双联叠图 PNG）
python scripts/landscape_cli.py layered-planting --brief brief.json --output out-no-balls.dxf --report report-no-balls.json --no-shrub-balls --render-sheet sheet-no-balls.png
python scripts/landscape_cli.py layered-planting --brief brief.json --output out-with-balls.dxf --report report-with-balls.json --shrub-balls --render-sheet sheet-with-balls.png

# 2) 按需自由调整多层灌木线：按组团分别设定 4/3/2 层与逐层带宽 + 自动错位短圆弧
python scripts/landscape_cli.py layered-planting --brief brief.json --output out-custom.dxf --report report-custom.json --group-layers G1=4,G2=3,G3=2 --group-widths "G1=1.10/0.95/0.80;G2=1.30/1.00;G3=1.05" --auto-dividers --shrub-balls --render-sheet sheet-custom.png

# 3) 简配两层无球自然式（全局调整层数与带宽缩放）
python scripts/landscape_cli.py layered-planting --brief brief.json --output out-2layer.dxf --report report-2layer.json --shrub-layers 2 --band-scale 0.90 --auto-dividers --no-shrub-balls --render-sheet sheet-2layer.png

# 直接运行底层脚本
python scripts/shrub_linework.py brief.json out-no-balls.dxf --no-shrub-balls --report report-no-balls.json
python scripts/shrub_linework.py brief.json out-custom.dxf --group-layers G1=4,G2=3,G3=2 --auto-dividers --shrub-balls --report report-custom.json
```

`canopy` 简报结构示例：

```json
{
  "include_shrub_balls": true,
  "canopy": {
    "stock": {
      "朴树": {"role": "high", "height_m": 8.5, "crown_m": 4.8, "soil_radius_m": 0.65, "source": "项目苗木表"},
      "金桂": {"role": "mid",  "height_m": 4.8, "crown_m": 3.5, "soil_radius_m": 0.55, "source": "项目苗木表"},
      "鸡爪槭": {"role": "low", "height_m": 3.4, "crown_m": 2.8, "soil_radius_m": 0.45, "source": "项目苗木表"},
      "茶梅球": {"role": "ball", "height_m": 1.0, "crown_m": 1.3, "soil_radius_m": 0.30, "source": "项目苗木表"}
    },
    "view_from_m": [36.0, 14.0],
    "groups": [
      {"group_id": "G1", "counts": {"朴树": 2, "金桂": 2, "鸡爪槭": 2, "茶梅球": 3}, "focus_m": [16.0, 32.0]},
      {"group_id": "G2", "counts": {"朴树": 1, "金桂": 2, "鸡爪槭": 1, "茶梅球": 2}, "focus_m": [66.5, 11.5]}
    ]
  }
}
```

导出 DXF 独立分层：`SHRUB-EDGE`（外圈）、`SHRUB-OFFSET-*`（内偏圈）、`SHRUB-DIVIDER`（跨相邻两圈原生短圆弧）、`FILL-BAND-*` / `FILL-CORE`（分种面）、`TREE-HIGH`（高乔）、`TREE-MID`（中乔）、`TREE-LOW`（低乔）、`SHRUB-BALL`（仅开启灌木球时输出）。

### 2. 住宅全场逐地块入口（`residential` 入口）

`residential.stock` 支持 `high`、`mid`、`low`、`ball`、`ground`（向下兼容 `upper` → 高乔、`small` → 低乔），并支持全局及单地块 `include_shrub_balls` 开关与命令行 `--shrub-balls` / `--no-shrub-balls` 覆盖。本地块包含 `shrub_groups` 时，高乔自动优先落入芯部/深内带、中乔落中内带、低乔落中前带、灌木球（开启时）落外带及分种缝前缘。

### 3. 彩平中层联动（`planting_strata.py` / `offline_grading.py`）

`middle_plants(..., include_shrub_balls=False)` 或在地形彩平设置中传入 `"include_shrub_balls": false`，直接将中层造型球归零，仅保留自然丛生灌木与分层地被。

## 五、交付与 AutoCAD 回读核查清单

1. **先关树冠与填面**：确认外圈贴硬边、草坪侧圆弧流畅、内偏圈完整不碎、短圆弧仅跨相邻两圈且端点精确落在闭圈上。
2. **再开分种填面与高/中/低树圈**：逐株检查高乔树心是否在芯部/深内带、中低乔是否在翼侧与中前带错位成丛、窄腰与入口通视口是否保持连续留白。
3. **复核灌木球开关**：开启时核球心进深（浅于乔木）、球间距与分种缝位置，确认球未顶替应配乔木；关闭时核 `SHRUB-BALL` / `灌木球` 层实体数为 `0`，报告 `shrub_balls_enabled = false`，且灌木带保持由低到高的阶梯过渡。
4. **原生 CAD 回读**：经 AutoCAD `AUDIT` 为 0 错误，回读 DXF 核对逐株 `tier`、`host_band`、层间最小间距与面积闭合误差。

## 六、实跑同尺对照图样

同张空白底图经 `landscape_cli.py layered-planting` 生成并通过 AutoCAD 2022 双轮 `AUDIT`（0 错误、0 修复，短圆弧端点吸附误差 `0.00 mm`）后的实图回读对照：

![灌木球选项同底同尺对照（关闭 vs 开启）](layered-shrub-balls-compare.png)

![多层次灌木线自由调节四案总览（2层 / 3层 / 4层 / 按组团独立调层）](layered-shrub-adjustable-compare.png)
