---
name: landscape-cad-psd
description: 识别并复刻景观彩平意向图、PNG/JPG、PSD/PSB 源文件，拆分可编辑图层、提取素材和配色。从景观 CAD 制作可编辑 Adobe Photoshop 彩平，输出分层 PSD 与回读报告。根据建筑底图、参考 CAD 或效果图做景观方案设计、跨场地迁移、全案限额与造价复核、空间动线与视线剖面、中式风格（新中式、江南山水、京派院落、岭南庭园、巴蜀山居、传统园林）、园路及自然式草坪地被线、四季乔灌草配置、材料排版与节点深化。学习整套景观施工图，按上海世茂云图分专业制图，核图框、图层、视口、尺寸、苗木表和工程量。检索 AECOM、奥雅、山水比德、土人设计及谷德案例。制作可编辑 Photoshop 彩平，识别地形、构筑物、水体、铺装、球场及慢行路线；按原板预设与打印比例匹配素材、投影、北向、树冠、花境和龟背型地被线。支持 PSD 矢量回程、实尺排株、等高线、放线、PSD 分析、品牌配色与实图审查、浙江规范核查以及 CLI、Python SDK 和多 AI 适配。
---

# 景观 CAD 与 PSD 彩平

## 快速识别与复刻彩平

“照这张彩平复刻、拆成可编辑图层、识别源文件内容”先执行 `python scripts/landscape_cli.py replicate-plan --source <单张彩平> --output <新目录> --json` 或 `landscape_replicate_plan`。按[复刻与核图](references/psd-analysis.md#快速复刻)对照原图、分类图和源图层，检查树冠与阴影、水岸与铺地、屋面与道路、图例与文字。交付可编辑工作稿和未决项。仅借风格时用 `select-style --image`，套用到另一场地时以目标场地几何为准。

“按图一的画法和审美重做图二”用 `replicate-plan --source 图一 --target 图二 --output 新目录`。并排核读参考、原场地和成稿，逐项对照树冠笔触、光影、明暗、留白、线宽及材质。根据 `appearance.json` 中的取样和未迁移项说明差异。只在同图像素重组或原生文件校验通过时声称对应内容精确还原。

**范围**：只处理明确的景观任务。地被线沿用独立专项、样本和校核，不从通用练线导入规则。纯线条练习不进入本技能，不查项目案例、不写入配植或方案规则。仅委托研究时不改底图、不启动出图。

## 方案总图与彩平默认交付

- **新作石材铺地从原生材质库的「设计案例石材」调用。** 先执行 `python scripts/landscape_cli.py stone --query "场地、石种、色调或拼法"`，按[原生贴图与排板](references/materials.md#全场石材单模板)将命中项锁进项目 `stone_paving`。全场含放大图默认同一套，只有明确指定多套才分区。不要自动套来图灰条、旧稿石纹或截取案例图片。无匹配先补查可商用原图入库；不偷换石种。CAD 另排板缝、逐板核模数和收头，纹理不能证明规范合格。其他素材规则不变。
- 委托新画景观总图、效果图落地或重做方案时，默认采用[同源 CAD → Photoshop 分层交付](references/cad-psd-workflow.md#方案默认生产与验收)：CAD 决定几何，优先实调本技能世茂云图图块和图案；正式彩平必须在 Photoshop 完成、保存、重开和试编辑，交付可编辑 DWG、分层 PSD 及 PS 导出预览。只要 CAD、快速草图或只做表现时按用户范围执行。禁止把矢量打印图或扁平 PNG 套壳作为正式彩平。
- **全案项目统一跑项目级门禁。** 复制 `templates/project-manifest.json`，用源 CAD、映射、brief、注册 job、植物方案/苗表、预算、CAD 原生回读及 PSD `delivery-manifest.json` 填实路径和证据；执行 `python scripts/landscape_cli.py audit-project 项目清单.json --output 项目审计.json`。`blocked` 停在缺文件、源指纹不符或硬性门槛；`review` 只能继续概念复核，使用 `--allow-review` 不改变签发状态；仅 `passed` 且 `signoff=true` 可归档商业签发。方案阶段采用技能库/案例规格时必须标记“方案建议”，不能升级成项目采购苗表。详见[项目流程、文件指纹与签发边界](references/cad-psd-workflow.md#方案默认生产与验收)。
- **现代直线—倒角—圆角语汇的景观总图**：先读[现代直线倒角总图绘制法](references/modern-chamfer-fillet-plan.md)，以核实的场地、建筑、道路、入口及专业约束锁定硬边，先定主次轴线、动线和开口，再组织广场、折带、绿岛与节点收角。角度族、通行净宽、半径、铺装模数均由项目依据确定，不把案例参数当通用标准；二维检查不等于消防、无障碍、竖向或施工图审查。
- “长条跳色、深浅灰错缝、像素折带、弧形嵌带、灯点铺装”先读[参考图铺装落地](references/cad-psd-workflow.md#条带广场与弧形收边)。参考只定构图和节奏，分色带、板缝、弧线、设施分别画，不能换一张纹理冒充重排。

## 景观方案到施工图

- 新作、优化、比选或审查方案，先按[预算、空间、放样、绿化、材料五项联查](references/scheme-control.md)把需求落实到同一版图和对象编号。全案按五项逐一举证，专项只查相关项。只做彩平表现时不借机改变方案。全案核账用 `scripts/scheme_budget.py`，绿化容量另算，不把全案限额全部分给种植。
- **新编或重配景观施工图统一默认上海世茂云图 `shimao-yuntu`**，包括园建、植物、节点及水电协调。按[原套图制图标准与可编辑底板](references/yuntu-drafting.md)选同专业、同图种、同比例样图；先查 `scripts/yuntu_preset.py find 关键词`，再读源记录。图纸深度与专业校审见本机 `<项目素材>`。不得用彩平白描、造型计算层或其他预设替代施工图制图标准。
- 收到整套图要求学习，不止列文件：追一条总平到节点再到清单的链，实读模型、布局、外参和打印结果，试画并复量。不会画时主动按[读套图与公开详图补查](references/yuntu-drafting.md#学习整套与补查缺项)找可核原图。来源冲突、缺专项资料或无法回读时停止该项定案。

## 景观造价与种植容量

需要回答“这块地能种多少树、树种怎么分、重点放在哪里、预算能否覆盖全部绿化”时，先读 [景观造价与种植容量系统](references/landscape-cost-system.md)，使用 `scripts/landscape_cost_system.py` 和 `templates/landscape-cost-input.json`。入口命令为 `landscape_cli.py estimate-cost --config <json> --output <report.json>`，Python 调用为 `estimate_project(...)`。

该系统按最低覆绿保底、标准品质和物理上限计算容量，重点区按面积×权重优先分配剩余预算，并输出每区 `min/target/max` 树量、地被分层面积、树种数量、费用拆分和预算不足警告。它是方案阶段估算，不替代项目询价、施工图苗木表、合同计量或结算审核；没有明确预算口径时拒绝计算。

## 项目约定

用户选择先建立浙江省通用规则，具体工程再选择城市。项目资料位于 `<project-dir>`，源资料在 `PSD/` 和 `CAD/`。分析结果在 `分析成果/`，官方规范证据在 `规范依据/`。

执行前读取当前输入和相应案例记录。拿到 CAD 先查已放置的树块、树心、同项目苗木表和实测清册，按场地用途定树种、种植形式、季相与逐株冠幅，再落到彩平。示意圆只登记原几何，按选苗规格、株距和可用冠展空间重定绘图直径。有来源的保留树实测冠幅优先。无适用项目表时把技能库选苗标为方案建议。每条风格结论关联来源文件哈希、图层索引及局部图。[场地选树与树圈落地](references/planting-design.md#原位树种与设计冠幅)

**自然式配植先按场地定做法。** 每次配置绿化，先在同一底图上标人行、无障碍、车行与后勤消防流线，区分同层交叉、作业净区和候行面。登记观察点、目标、需保留的开口、低植限高与遮挡面。用项目苗木表核光水、树冠下层、维持高度和四季观赏，把结论落实到每个场地。草坪林缘沿观赏方向排前低后高，宽岛可闭合外圈逐层内偏、以短弧分种，狭路带沿线重复，滨水分水位带。按净面积和株距实排、依株／丛／盆核账。交付时看关闭株位的空间图、开启定位的节点和需要剖核的冲突处。[人流车流、视线、四季与树种搭配](references/planting-flows-and-views.md) · [场地配植与实排](references/site-shrub-design.md)

整张彩平的 CAD 线稿默认用纯白 `#FFFFFF` 描边，总图和节点放大图同色。地类交界、园路、水岸、树池、构筑物、球场标线与地形线按图面主次调整线宽和不透明度。文字、图例与比例尺单独设色。用户为某个项目指定其他线色时以该要求为准。

总图取景须纳入有 CAD 依据的周边道路和衔接路口，区分规划红线与现状路缘，不用空白猜路宽。保留主景、孤植的图面主次，不用放大的图示冠幅替代苗木规格。[场外道路与路口](references/plan-details.md#场外道路与路口) · [主景与孤植树圈](references/shrub-canopy.md#按图面效果调整树圈)

**先识别草坡微绿地，再铺硬地。** 读 `classification.grass_mounds` 和 `plan-job.json` 的 `grass_mounds`。地形层中成组向内收小的多层弧线，不能因缺 HATCH 或周边有铺装就按石材填满。核准草坡坡脚、路缘、穿越构件与空洞后，按同套草纹表现坡脊受光与坡脚背光，保留原曲线。不能把跑道、水池、等距踏步当山丘；没有实测高程时只表现相对起伏。[奉化草坡识别与复核](references/cad-classification.md#草坡微绿地)

## 风格预设与素材来源

- 查找车辆、人物、比例尺、指北针、木平台、木栈道、木铺装、健身器材、色叶树种时，先查图册快捷分类及图层索引的 `tags` 和 `detail`。同层可有多个标签。按目标图纸核定北向和比例，结合详图核对木材，按苗表确认树种。`review` 为真时先核对原层。

- [九套项目预设与素材图册](assets/plan-collection/README.md) 使用 `--style-recipe` 或 MCP `style_recipe`。用户选定风格优先。山地默认选 hills.json，小区选 residential.json。山地小区以居住区为主，结合实测坡向参照山地光影。查看同目录 lighting.json 的原图层证据。按 supply.json 的用途、来源及缩略图选配植物和草地，按 layers.json 核对原板可见性、剪贴关系和投影。原尺寸文件按图册说明安装。

- 让用户挑选风格时展示 [13 套选样图册](references/style-gallery.md)。CLI `styles` 和 MCP `landscape_list_styles` 返回正式 ID 及配图的仓库相对路径。用选中的 ID 调用 `select-style` 或出图的 `--style`。
- 公开版按 [预设素材清单](assets/plan-library/preset-assets.json) 加载相应树冠、地表和水面切片。项目简报可设置 `training.asset_source: bundled`。使用已登记的项目源素材时按 [素材说明](assets/README.md) 配置路径。
- 用户要求创建或复用自己的预设时，在项目目录保存一份 [预设模板](templates/custom-style-preset.json) 的 JSON 副本，按 [自定义预设](references/custom-style-presets.md) 登记基础预设、色板、树冠投影和线宽。用 `validate-preset` 或 `landscape_validate_preset` 核验文件，出图时将同一文件交给 `--style-recipe` 或 MCP `style_recipe`。用户仅要求保存预设时交付文件与校验结果。正式出图回读应用的自定义 ID 和源预设。

- **指北针跟随同套预设，不猜北向。** 在[风格素材索引](assets/README.md)选风格和输出比例，输入图面角度后可下载 SVG。正式出图先核对目标图框、块变换及北向来源；不能把样册朝上当成工程北向。标准 A3 用 `north_arrow` 登记依据和方向，未核实保留 CAD 坐标轴。[13 款对应表与用法](references/north-arrows.md)
- 从 `styles` 或 `landscape_list_styles` 读取 13 套：四张原板的 11 列、原夜景 `luminous-nightscape`、独立的现代公园 `cloudwater-park`。原板每列独立，改变比例不换列。按同列确定树冠、草水颗粒、色调、对比与铺装；无 LAWN 时用同列 SHRUB。用户未指定时给出两三套候选。不把旧的配植疏密模板当视觉预设。[预设与比例对照](references/style-asset-selection.md)
- **中式空间风格先做案例证据化，再落总图。** 用户说新中式、江南山水、京派院落、岭南庭园、巴蜀山居或传统园林时，先读[中式风格案例学习与总图落地](references/chinese-style-masterplan.md)和[六类结构化预设](references/chinese-style-presets.json)。按案例编号区分直接观察、可迁移推演与待核项；先锁 CAD 硬边、动线、视点和剖面，再画草灌树，最后选择彩平媒介。中式空间风格不自动替换植物清单、规范参数或 PSD 配色；商业交付按该参考中的图层契约、几何/可读性门禁和 `audit_delivery_manifest.py` 闭环验收。提交前运行 `py -3 scripts/verify_chinese_presets.py --json`，确认六类预设、案例来源和验收字段完整。真正的模型训练须另建授权数据集，不把案例索引或网页图片宣称为训练集。
- **整图控制焦点。** 先核主景和用地界线，主景草坪浅绿、灌丛和树冠透亮，陪景草坪及树丛逐渐转深绿。不能按地块编号切深浅，也不使用画布暗角。红线外默认轻退 20%，靠近边界更轻，保留道路、路缘和水纹。分别关闭草坪、灌丛、树冠明度曲线、场外组验图。[焦点与微弱场外背景](references/visual-hierarchy.md#整图焦点与红线外)
- 仅借鉴意向图风格时，对照色相与冷暖、明暗层级、饱和度、边缘虚实、笔触、肌理和阴影，选最相近的画法。按已选预设、配套素材和用户指定的约束出图。
- 选定预设后，同时落实图面主次、林缘与草坪颗粒、局部受光背光、功能面明度和配套细节。已有停车区域须能从整体上读出车位带、车行通道与衔接园路，保留 CAD 车位线。按已定配植方案，将预设的深绿、灰绿、亮黄绿和适用的暖叶逐一对应到树种与季相。核实图层里实际出现的树冠及株数，对照同尺度原板与成图局部后交付。[画法与细节验收](references/style-asset-selection.md#出图时怎样调用)
- 收到用户交付的分层 PSD/PSB 原始素材文件时，在制作前自动运行 `inspect-psd` 或 `landscape_inspect_psd`，将可复用候选图层按原尺寸导出到本项目，并读取 `asset-index.json`。按对象、比例和视觉一致性采用适用的供稿素材，缺项按所选预设补齐。仅作为意向图的 PSD/PSB 使用 `--visual-reference` 或 `visual_reference: true`，再以合成预览匹配风格。[PSD/PSB 分析及提取](references/psd-analysis.md)

## 选择工作路线

- **参考 CAD 换场地、按效果图在建筑底图上做方案**：先读[两种迁移流程与验收](references/landscape-transfer.md)。由助手核图和写简报，用户不必填参数。CAD 按模块分别放置、固定宽度重建；效果图分区辨意，禁止从单张透视估放线尺寸。在目标图副本用 `scripts/landscape_cli.py transfer-design` 生成分层方案及检查报告。同场地四案回读（项目附件）
- **按用户原话查设计经验**：执行 `node scripts/search_landscape_cases.js "用户原话"`，按地区、植物配置、设计风格、地被线手法、空间与图面表达查[提示词表](references/landscape-brief-prompts.md)。对照[四家设计方逐类方法](references/landscape-case-methods.md)及[离线索引](references/landscape-case-study.html)；对谷德、知末、跨院对读或最新案例先看[样本与反例](references/landscape-case-workshop.md)。选一个同类场地和一个相反条件，说明改哪条线、保哪块面、怎么量。只命中题录时先查原文，核实后按[经验回写规则](references/landscape-experience.md)写入本技能并复检。不得把他处尺寸或推测当成项目事实。

- 同一底图比选多种风格，用 `render-batch` 同时备料、预组装和验图。新城 A3 两风格实测以 `--profile balanced --workers 6 --pipeline-concurrency 2` 为起点。每种风格使用独立工作与交付目录，共享 CAD 和原生笔刷缓存。签发时选 `strict`，核对 Photoshop 重开及编辑探针。详见[并发参数与本机对照](references/parallel-photoshop.md#批量出图与复核)。
- 研读自然式配置或为住宅小区混合选用多种手法时，逐块核可种土面、主视点、树位与留白理由。在入口、宅前、庭院宽肩与草坪边分别选型，按乔木、小乔、灌木球和地面分层回查。已确认的「多层灌木线与乔木叠图」沿用原 `groups` 画法和两幅同尺开关图。全场住宅试排在单独简报中使用 `residential`，局部可直接复用原组团参数。[绿化种植手法分类、三项目逐区判读与住宅实排](references/naturalistic-planting-methods.md)
- 空白绿地新作或整体重配时，按已核用途给 `scripts/shrub_linework.py` 的 `sites` 登记全场，开敞区也给编号。以 `--report` 核所有分区的用途、可种面积、品种面、实排数量、季相和剩余问题，将乔木实尺树冠与真实通行面叠核。已有手工定稿圈线时，沿用 `groups` 画贴墙、宽肩、窄腰及短分种弧，附苗木规格可在原分种面内排株。[可运行分区简报](references/shrub-site-example.json) · [多层灌木线画法](references/shrub-linework.md) · [乔木表与树心](references/shrub-canopy.md)
- **草坪自然式地被线**：先读[空间控线与 18 个案例](references/lawn-edge-design.md)。先锁硬边，标出须覆盖的林下组团、须留草的活动面和直抵路缘的开口。按[空间简报](references/lawn-space-example.json)把这些面写进 `groups[].outer.lawn.spaces` 或单面观赏 `sites[].spaces`；用 `lawn_axis` 控制贴边组团间的连续净宽。该伸才伸、该退才退、该断就断，安静段不加波。不得默认一肩一湾、两岸镜像或沿树冠逐株描边。关树看草坪形，移一处开口复量断面，开树复核归属。同尺五案（项目附件） · [指定肩湾点的双岸简报](references/lawn-edge-example.json)
- **其他外缘及内部地被分种**：主路取长弧，园路按步行视线收放，宅前窄带顺建筑。新作自然式组团优先用 `scripts/natural_drift.py` 的 `partition_bed()` 分片：先一笔长弧，局部短弧接实已有边线，不默认套圈。复核分种面闭合、收头和种植宽度，再叠树。明确要求内偏叠图、规则式、定稿原弧则保留相应原流程。[场景、划船原线与分种示例](references/groundcover-line-methods.md) · [场景参数](references/outer-shrub-line-rules.json)
- 收到绿化施工图，先核放线网格、分区、树心、苗木表和地被原弧，再从同一份定位数据输出墨线核对图和分层彩平。原树逐株登记树心所在地被及冠缘跨越的地块；增植时可指定允许承载树心的地被品种，按实尺冠幅排布。[施工图配植、地被与竖向画法](references/planting-construction.md)
- 植物施工图按[云图乔、灌两套样图](references/yuntu-drafting.md#植物分图)分别组织骨架乔、花乔、大灌木、灌木球、地被和各自标注。只有明确指定华甬或保真复原划船原图时才调用[华甬专用工具与检查](references/huachuan-09-preset.md)，不把它的统一标注层、禁填规则或嵌字方式套到云图。
- 研读乔木种植形式或在空白底图选型时，先套合总图、乔木图和项目底图，核块内树心及苗木表。按通行、集散、停留、观景和保留条件确定开口与净空，再定孤植、对植、列植、树阵、丛植、群植或林带。住宅兼查消防、车库坡道、宅前采光和顶板条件。原图实测用于溯源，新场地按实际尺度、视线及进场与远期冠幅复核。[ZW、安康及划船社区逐区读图与乔木种植选型](references/tree-planting-methods.md)
- 研读或配置中层灌木球时，按苗木表的名称、球高与冠幅核实跨图层球块，用块内定位标记及实例变换取球心。先定通行、视线与低植留白，再依乔木、小乔和地被的关系选单点、疏列、转角球丛或入口两端收边。以设计修剪球幅复核冠缘净距、冠顶视线和修剪操作面。[划船社区五区灌木球实测与场景选型](references/shrub-ball-layout.md)
- 表现灌木丛时，按原图与苗木表核成片灌木面、按株群植和花境细分。先读贴边、宽肩、窄腰与开口，再选规则窄带、多层林缘或错落群植。施工图保留可计量面和实际株位，彩平总图突出主丛和留白，放大图在实尺边界内叠加原分种和纹理。[三套施工图的灌木丛实测与彩平对照](references/shrub-mass-representation.md)
- 在地被上画地形线时，读取同项目标高、基准、挡墙或陡坎等断线和测区范围。先在连续地形上求等高线，再沿地被边界与内孔裁切，在树冠下保留可编辑路径。项目简报可配置 `ground_terrain`，配植参数可配置 `tree_ground_species`。[树下地被与等高线的联合成图](references/planting-construction.md)

- **多 AI 架构调用与极速出图（优先入口）** 读 [Photoshop 彩平提速与多 AI 架构适配说明](references/multi-ai-and-speed.md) 和 [多 AI 架构适配总览](adapters/README.md)。无需手动配置 `NODE_PATH` 或 `.venv`，统一经由零依赖 MCP 服务 `scripts/mcp_server.py`、跨 Shell 入口 `scripts/run_skill.ps1` / `scripts/run_skill.cmd` / `scripts/run_skill.sh`、无转义 JSON 通道 `scripts/landscape_cli.py --input-json -` 或 Python SDK `call_tool()` 调用已注册的工具（环境自检、风格清单、风格匹配、CAD 分类、CAD 登记、PSD 分析、单图渲染、批量流水线渲染、回读审计与结构化局部修图）。按模型超时与用途选择 `fast`、`balanced` 或 `strict` 三档模式，多模态审图优先读取交付目录自动生成的 `*-ai-preview.jpg`。跨客户端挂载与配置同步运行 `scripts/install_adapters.py`。
- 分析或复用 PSD 时读 [PSD案例分析方法](references/psd-analysis.md) 和 [案例图层与风格](references/cases.md)。
- 查看已发表的项目原图及预设原板时，通过图册对照冠形、纹理和图面层级。图册标明每个预设的 CASE 列和素材对应关系。[来源可核的风格目录](references/style-reference-catalog.json) · [风格素材索引](assets/README.md)
- 从 CAD 制作彩平或从分层 PSD 提取矢量时，先读[双向制作流程](references/cad-psd-workflow.md)；实尺 PSD/CAD 案例见 `验证结果/PSD矢量逆向-本轮/`。
- 需要快速打通 Photoshop、并发出图或交付分层汇报彩平时，读 [并发生产与成品验收](references/parallel-photoshop.md)。`scripts/build_print_board.ps1` 从已登记的 CAD 作业编排素材生成、分层预组装、原生保存和独立验图。实际项目需要自己的几何映射、图幅与素材来源。
- 要验证 Photoshop 操作能力、扩展原生脚本或复核并发边界时，读 [Photoshop 原生能力实测](references/photoshop-native-validation.md)。其中有当前覆盖范围、逐项验收方法和可复跑的合成样例。
- Photoshop 的操作演示应以 Photoshop 原生工具和工作流为准，不把浏览器中的模拟控件或逻辑光标描述成真实 PS 操作。用户指定文本输入时，先在 Photoshop 原生点/段落文本框中完成文字、确认文字编辑，再把已确认文字复制或拖至目标画布；验收源框和目标层都是真实可编辑文字层。颜色工作流应操作 Photoshop 原生前景色拾色器与色板，并把取色结果应用到填充/形状/调整层；记录 RGB/HSB/HEX 等实际读回值。检查吸管采样、数值变更、添加色板、选择色板、目标层应用、保存重开各步。只有 JSX 字符串赋值/设色或浏览器里画出拾色器外观时，应标为脚本样例/流程示意，不得描述为用户实际完成了原生控件交互。通过 JSX/Action Manager 自动化时，只声明已经由 Photoshop 运行、状态读回和保存重开验收过的动作；未覆盖功能明确标为演示或待验证。景观样稿只是验证对象，工具步骤应可迁移到其他 Photoshop 项目。 演示研究与当前实测边界见 Photoshop 原生流程记录（项目附件）。
- 调整美感时，先在 CAD 上指定主景、次景和应当安静的区域。按意向图核对大块明度、边缘虚实和局部笔触，再决定在哪里用原生笔刷、减淡或加深。用灰度缩略图查阅读顺序，用原尺寸局部查草、水、树的质感。[构图、留白与 Photoshop 原生用笔](references/visual-hierarchy.md)
- 制定整套配色、处理品牌色/禁用色硬约束、拆解多张参考图角色或做交付前审美审查时，读 [美学决策、对比度校核与视觉验收体系](references/aesthetic-system.md) 与 [美学策略配置](references/aesthetic-strategies.json)。将配色策略（A 强调色 / B 主题色 / C 相邻色 / D 互补色 / 自定义约束）、视觉媒介与版式层级分开决策，按 100% 首稿面积预算与来源标签组织色板。用 `scripts/select_landscape_style.py` 的 `--color-strategy`、`--secondary-strategy`、`--text-density`、`--brand-color`、`--forbid-color` 和 `--ref-image role=path` 生成配方与 9 段式美学规格，`scripts/board_style.py` 自动按 WCAG 2.1 对比度兜底图名、图例与强调标号字色并保护锁定品牌色，`scripts/verify_print_board.py` 与 `scripts/aesthetic_system.py audit` 回读真实导出 PNG 与文字实测底色像素执行硬性否决与 100 分审查卡，单区补片、无损替换、文字块重排与白底抠图走 `scripts/board_patch.py`。
- 使用供稿草坪肌理时，全场草坪共用一张底纹、一个 CAD 锚点和一个铺贴尺度。先用草坪并集和孔洞制作底纹蒙版，再把主景、林缘的局部纹理放入独立的 Photoshop「叠加」组。安静区保留底纹。按意向图微调时，在相近冠幅倍率下并排看草、石、水和树冠，再重开 PSD 分别关闭局部叠加和底纹，核对草坪覆盖与硬景交界。[底纹铺法与意向图校样](references/visual-hierarchy.md) · [供稿草坪索引](references/lawn-textures.json)
- 用户要求照原板画法铺草坪时，先核明暗、颗粒和硬景收边；以同一底纹连续铺贴，排除孔洞与硬地。视觉主次由主景、次景和陪景控制，局部再叠坡面和树荫。[原板草坪与层次](references/visual-hierarchy.md#原板-case-的草坪重色与纹理)
- 用户要求沿用训练风格或项目素材时，从 `验证结果/彩平训练集质量排查/quality-audit.json` 选择已核读的全场主样，局部样本只指导所对应的细节。从 `分析成果/植物素材/assets.json` 和 `分析成果/材质库/materials.json` 按原文件哈希绑定实际像素。核看源图与成品同类局部，检查树冠、地被、铺装尺度和明暗层次。素材缺失时记录具体对象并回查来源。
- 调节树量和层次时，先从苗木表读取树种、规格、冠径、树高及尺寸所对应的时期。按实尺冠径核树位、边界退让和郁闭度。彩平树圈可按图面效果逐株或按树种调整，结合出图比例看主树、伴株、灌木分带和草坪开口。保留实尺冠幅供量测，图示倍率记入配植数据。树冠和地被取所选风格的原素材与色板。[配植参数与规范](references/planting-design.md) · [树圈校样](references/shrub-canopy.md#按图面效果调整树圈)
- 按树种、季相和冠幅选同一预设的树冠，再按原 PSD 图层与裁切位置绑定投影。原生投影附在单株层，移动时随树走。原板仅有像素的树冠保留原像素。配植表记录来源和参数，严格校验时重开 PSD 并关掉原生投影对照。[树冠与投影调用](references/style-asset-selection.md#出图时怎样调用)
- 填色时核对 CAD 源图层、曲线、孔洞和内岛。运动区、儿童区的闭合色块及指定色块要从下层材质中扣除。重开 PSD 核对矢量蒙版、边界和填充色，检查未填区域与树位。[单株原板记录](assets/plan-library/crown-effects.json)
- 用户交付分层植物素材源文件时，从提取索引核读叶冠、枝条与效果之间的偏移。需要组合图层时保留同一坐标框，再按树种和实尺冠幅配植。原位建议与新增苗木在图层、索引和清单中分别标明。[原板植物取样](references/modern-park-plants.json) · [分区种植配置](references/xincheng-reference-planting.json) · [树冠视觉复核](references/visual-hierarchy.md)
- 按施工图清线、重画多层灌木时，以原草坪边界读完整组团的主肩、窄腰和回头。先画闭合外圈，贴墙段取原墙线与墙角折点，朝草坪的自由边用相切弧。按带宽逐次内偏，内圈转角倒圆，面积或可种宽度不足的末圈并回上一层。最后在相邻圈之间画两端吸附的短圆弧分种，芯部单独成面。用 `scripts/shrub_linework.py` 输出可编辑圈线、原生 ARC 与分种填面。[原图实测、收头对照与出图参数](references/shrub-linework.md)
- 在灌木线上配乔木，先查绿化 CAD 的模型、布局及配套苗木表，按适用分区核品种、规格与株数。有表用已核表项，部分表按所覆盖的树种工作，确认无乔木表才从技能原生库选配。看草坪和园路的观赏方向，宽肩立主树，两侧错落放伴树，窄腰和视线开口按场地留白。以既有灌木面约束树心，按实尺冠幅另核硬边、保留树和邻株。[苗木表判读、乔木落位手法与两种实图](references/shrub-canopy.md)
- 多层灌木线与高/中/低乔木耦合搭配及灌木球开关，先读 [多层灌木线与高/中/低乔木搭配及灌木球开关规范](references/layered-shrub-canopy-pairing.md) 与 [结构化规则表](references/layered-shrub-canopy-rules.json)，严格保留既有「多层灌木线与乔木叠图」原画法形式（闭合外圈 `SHRUB-EDGE`、逐层内偏 `SHRUB-OFFSET-*`、跨相邻两圈短圆弧 `SHRUB-DIVIDER` 与左右同尺对照）。**多层次灌木线可按用户需要自由调整**：全局或按组团独立指定总层数（`--shrub-layers 1|2|3|4|auto`、`--group-layers G1=4,G2=3,G3=2`）、逐层带宽（`--shrub-widths`、`--group-widths`）、整体缩放（`--band-scale`）及自动/混合短圆弧分种（`--auto-dividers` / `--divider-mode manual|auto|hybrid` / `--divider-spacing` / `--divider-sagitta-ratio`），亦可在 `brief.shrub_linework` 或单组团/地块内配置。从观赏面往背景按外带低灌 → 中带中灌 → 芯部高灌递进，高乔（`high`，`TREE-HIGH`/`高乔木`）稳落芯部或深内带主肩、中乔（`mid`，`TREE-MID`/`中乔木`）错位承接翼侧、低乔（`low`，`TREE-LOW`/`低乔木`）贴中前带肩部探出。**灌木球配置为显式可选项（`include_shrub_balls: true/false`）**：开启时在宽肩前缘、外带分种缝、转角与入口两翼落位 `SHRUB-BALL`/`灌木球` 且不得顶替乔木；关闭时零球出图，通过多层阶梯灌木带与前缘低乔/自然丛生花灌防树脚发空。统一调用 `landscape_cli.py layered-planting --brief <brief.json> --output <out.dxf> --report <report.json> [--shrub-balls | --no-shrub-balls] [--shrub-layers ... | --group-layers ...] [--render-sheet <sheet.png>]` 或直接运行 `scripts/shrub_linework.py`（底层模块 `scripts/layered_canopy.py` 与 `scripts/render_layered_sheet.py`，地形彩平中层联动 `planting_strata.py`/`offline_grading.py` 的 `include_shrub_balls`）。
- 绘制龟背型地被线时，沿已登记的绿地和林缘安排长背、主次双肩或转角回抱的自由边，按原 CAD 保留道路、孔洞和硬边。校样看弧顶、收脚、连续性及小碎块，再回读 PSD 曲线手柄。用 `scripts/practice_turtleback.py` 输出九组同面积校弧图及可编辑 CAD 样线。[安康原图弧段](references/ankang-ground-arcs.json)
- 在灌木线内设计自然式花境，先按意向图辨别连续花带、宽肩回抱和错开的短弧。七个参考轮廓均属自然式，平直硬边可直接保留。用 `scripts/island_flower_border.py` 画共边，按花材实际株距检查小花团的可种宽度、窄尾与排株，优先调整局部分界。重开图纸核分种面覆盖、重叠、树心与面积表。[七处原图判读、实尺分区与排株校样](references/island-flower-borders.md)
- 根据花境照片或绿化施工图做离线组团时，按植物前后层次和现场配方组织，普通地被可按风格或项目指定形式 1–9。[实尺原图叠校](references/planting-construction.md#龟背型地被线怎样落笔) · [离线组团与花境 CAD](references/offline-grading.md)
- 球场标线从嵌套块的实际位置和旋转角提取，入口是 `scripts/recognize_sports_courts.py`（覆盖羽毛球、网球、篮球、排球、匹克球、五人制足球、门球与乒乓球台，并回传推荐固定配色）。不同球场按球种采用固定分区配色（内场主赛区、外围缓冲带、三秒区/厨房区等特色区及纯白 `#FFFFFF` 标线），在项目简报配置 `presentation.court_palettes` 或 `court_occurrences[].palette_preset`。绿道与慢跑道按蓝、紫、红、灰四色系及双色分流设色，在 `presentation.track_style` 配置色系并由 `scripts/board_style.py` 合并相邻跑道段自动生成双侧连续纯白 `#FFFFFF` 实线收边层。[球场固定配色与四色系绿道索引](references/courts-and-greenways.json) · 球场与绿道分类图板（图板需自备素材）（分类意向图原档位于 `分析成果/球场与绿道意向图/`）。对慢跑环路、树池、地形、LOGO 景墙、挡墙与石材，按 [总平对象与贴图判读](references/plan-details.md) 将图上证据对应到每一个成图对象。
- **先分清条石、坐凳、廊架、台阶与汀步。** 读 `classification.landscape_elements` 和[五类构件判读与案例](references/landscape-elements.md)。条石看用途，坐凳查坐面，廊架分屋盖与地面，台阶查平台和高差，汀步逐块留缝。核图前不把长条形当座椅、把格栅当踏步、把分离的石块连成铺装，也不按轮廓数计价。
- 出图时按已放置的 CAD 块、闭合轮廓和短标注识别管理用房、公厕、景观廊架与雕塑小品。直接绘制分层矢量主体和同向投影，按原 CAD 保留旋转、孔洞和廊架透空。文字单独出现、轮廓归属有歧义时留待核图。投影长度优先用项目高度，缺高度时标为表现估算。[设施识别与投影](references/structures-and-play.md#总平设施识别与投影)
- 使用“小清新彩色平面树”时，一张图绑定一套单株。按原 PSD 的 RGB、像素透明度和图层不透明度绘树，树冠实际直径由苗木规格决定。回读保存后的树层与原始切片，并到对应原板核对草坪、水体和地被颜色。[逐 CASE 的图层及色样坐标](assets/plan-library/cases/index.json) · [单株与石材切片](assets/plan-library/catalog.json)
- [材质及周期核查](references/materials.md)以原生 `分析成果/材质库/materials.json` 的文件哈希绑定，石材铺地按上文优先规则，植物、水体及其他原板素材不变。
- 识别儿童区时核对图层名、分组、场内短标注和闭合边界。游戏沙坑、儿童戏水池、旱喷地坪分别表现细砂、预设水面与浅水波光、湿区铺面。位图复刻时检查「游戏沙坑候选」「儿童戏水池候选」，结合图例、设施和场地边界复核，旱喷以标注或图层为据。[构架与儿童活动设施](references/structures-and-play.md#沙坑与儿童戏水池)
- **运动与儿童活动区优先采用分区配色。** 按总图预设自动选八套活动色板之一，从 CAD 已核闭合面登记主区、外圈和图案，同组使用主色、次色和点缀色。运动区强调大面和边线识别，儿童区以较明亮的地面色形成节点。两套新增明快色板参考四个公开项目的图面观察，按项目计数的探索性小样本，不代表行业频率。[案例、判读口径与局限](references/activity-palette-cases.md)。项目可用 `presentation.activity_palettes` 覆盖。球场按球种和标线配置。已有 PSD 按原分组套用同一色板，位图先核读边界和用途。[色板、选色入口与登记方法](references/structures-and-play.md#活动区彩平配色)
- 搜索 mooool 案例时读 [网站案例索引](references/web-cases.md) 并回查文章来源。用 `scripts/select_landscape_style.py "浅底低饱和小区彩平"` 匹配预设或追加 `--image <reference.png>` 对图面作初筛。指定打印比例后，配方记录对应 CASE 或原生素材。整理训练集或排查图面质量时运行 `scripts/screen_landscape_training.py`，按来源、图注和目视标签核读样本用途。
- 做 CAD 快速分类时运行 `scripts/classify_landscape_cad.py <input.dxf> --output <report.json>` 并读 [CAD 图纸预检与分类说明](references/cad-classification.md)。短对象式标注作为类别候选，规划说明中的类别词进入上下文提及，图层与块名作为独立提示，纯几何特征保持人工核读状态。此预检不替代逐对象拓扑审计或规范校核。
- 浙江项目读 [规范适用与检查](references/zhejiang-standards.md) 与 [标准来源登记表](references/standards-register.json)。按基准日期、城市、用途和项目类型筛选后再逐条核原文。
- 交付前按 [验收记录](references/acceptance.md) 区分已实测能力与未完成核验项。
- 正式彩平交付在 `verify_print_board.py` 之后必须运行 `audit_delivery_manifest.py`：用源 CAD、brief、PS 回执、proof 与审计报告指纹生成 `delivery-manifest.json`，防止旧 PSD、旧报告或缺失原生试编辑证明混入交付。该清单只做来源与完整性闸门，不替代几何、像素和图层审计。

项目级 `audit-project` 汇总同一版本下的源文件与映射指纹、尺寸/单位、注册几何、逐株配植与苗木规格、预算状态、CAD 原生回读以及 Photoshop strict 成稿；清单中的坐标系、动线/消防/无障碍、竖向、城市光水土、维护、比例和 DPI 均要登记可回查依据。缺资料集中询问并只停受影响阶段；`--allow-review` 仅用于概念阶段，不是绕过签发。

## 必须保留的工程信息

1. 明确 CAD 单位、坐标系、输出比例、像素密度、裁切框和至少一个可校核尺寸。数字模型按真实尺寸建立。打印比例单独记录。
2. CAD 与 PSD 使用共同的坐标变换和对象 ID。旋转、平移、裁切和缩放均写入项目参数。复杂变形需另有依据并记录残差。
3. 保留道路连通、出入口、建筑轮廓、铺装孔洞、水陆边界和树木中心。风格转换通过颜色、纹理、线型及效果实施，几何变化需来自明确设计要求。
4. 植物素材的画面冠幅、种植定位、树种、苗木规格分别记录。树种与种植规格来自清单或明确标注。素材名称和颜色只作为识别线索。
5. 官方规范按条文编号、表格条件、脚注、适用范围、实施日期和替代关系建立检查项。缺少测量条件时返回需补资料，保留实际几何。
6. 对源文件只读分析。每次制作采用新的交付文件，回读已保存文件核对结果。生成素材保留来源索引及对应使用条件。

## 当前能力状态

阶段成果见 [验收记录](references/acceptance.md)。商用汇报彩平与同源 PSD 矢量回程分别验收。既有 PSD 矢量回程样例通过 ezdxf 结构回读，AutoCAD 2022 原生读入曾报 `ErrorStatus=53`。[施工图转绘实测](references/planting-construction.md)
