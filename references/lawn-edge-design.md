# 自然式草坪地被线｜让空间决定曲线

用于新作或获准重配的草坪与低地被交界。**张力看长线能否带住短转折，控制力看收放是否发生在指定位置。** 先把树冠、花色、分种线全关掉。只剩两块颜色时，仍应能看出草坪往哪儿延伸、从哪儿进去、在哪儿停。定稿原弧、规则活动场和实测硬边不走自由造型。

## 新作先画空间面，不先定波数

用户只说风格或意向时，按[原话提示词](landscape-brief-prompts.md)找使用条件，读[案例如何变成控制面](landscape-case-methods.md)。已有参考 CAD 或效果图时按[换场地流程](landscape-transfer.md)区分保形、重新求解和目标场地新作。

![同一草坪五案。C、D 仅移动留草窗口，E 对照控制面和实际自由边。](lawn-space-atlas.png)

图中 **橙色是最少要种到的地方，青色是草坪至少要伸到的地方**。它们都不是待描的轮廓。先关掉内部色块，看哪一片草坪可直接使用，再查树下、座前和接脚。上图五案均为算法生成的 CAD 读样，不是机构原图。

| 读到的空间 | 落笔动作 | 不能替代它的做法 |
|---|---|---|
| 主树组、小乔和林下有连续下层 | **进**：圈实际需要地被的下盘，同向需求就近合成宽肩。主势尽量一笔通过，让弱组团附在侧翼 | 不能给每个树冠等距外扩；允许草坪孤植树直接落草 |
| 座前、观景窗口、草坪向树下的停留面 | **退**：给完整留草面。进深由用途和横向展开共同决定，换位置就随之换湾 | 不把每个视线三角都挖空；低植可通视时只限高 |
| 景亭尽端、长草径或一片可集体活动的腹地 | **留**：轴向连通，顺长边把转向拉开。没有有效空间变化时可近直，不补对称次肩 | 不把等距节拍或场地长度当设计原因 |
| 草坪必须贴到路缘、两组之间需要贯通 | **断**：两头分别收脚，草面到边。若原本就是通行铺装，先按硬边扣除 | 不用一根极窄地被带把两片强行连起来 |

**空间数据优先于手势。** 在现场底图核实场地用途、观察方向、树组归属、通行与活动净区。无法判断树干是落草还是落地被、开口是否必须贯通时，先问清或并列标明方案假设。不能把照片里看似存在的宽度或 CAD 缺口当作已知尺寸和用途。

## 可执行的空间控线

```bash
python scripts/landscape_cli.py layered-planting --brief references/lawn-space-example.json --output space.dxf --report space.json
```

[七处控制面简报](lawn-space-example.json)对应图 E。`spaces` 的每项含唯一 `id`、`role` 和米制 GeoJSON `geometry`（`Polygon` 或 `MultiPolygon`）。`bed` 是本组必须包含的范围，`lawn` 是不得种入的留草面。两者都用**净区内**的面，不要把已扣除的通行面或树穴再写一遍。只提供最小需要范围，形体交给求解；不是把整张意向图描成面。

- **精确贴边、原生圆弧**：`groups[].outer.frontage` 仍为同一实测边上的起点、途经点、终点。直边用 `outer.lawn.depth_m` 给普通段的参考进深，不给 `free`；折转硬边或已有大势时，改用少量 `outer.free` 引导点，不同时给 `depth_m`。空间法要求自由边能沿两接脚连线的方向连续前进，明显回折须拆岸。`outer.lawn.spaces` 可单用、同向多处或交替使用，不要求成对。`lawn_axis` 的净宽矩形在空间模式中先参与两岸求解，最后再核整片草坪。`lawn_axis` 保留作自动控制面 ID。草到实边时分开给 `frontage`，如 B 的三段 `[1,19]`、`[30,62]`、`[69,94]`，中间分别空 11 m、7 m。住宅 `residential` 在 `sites[].shrub_groups[].outer.lawn` 登记。
- **单面场地自动配植**：`lawn_edge`、`entrance`、`sports_park`、`woodland` 在 `sites[].spaces` 用相同面，配 `view_from_m`，必要时给 `bearing_deg`。以各连通净块的实际断面定大势，按 `cover` 配平面积。留草贯通后缘可自动分片；内部孔洞依硬边扣回，不逐孔起波。无额外面时仍响应地块的展宽、收窄和边缘缺口，等宽矩形则保持安静。`sightlines.mode=open` 已扣除，`low` 只限高度，`trees` 不自动视作须包地被。场地方案的面积按分种面核，拟弧轮廓用于计算图；要控制相切、肩湾锁点、半径及整笔张力，走前一条原生母线路线。
- **如何形成张力**：`scripts/lawn_space.py` 使用局部米制坐标。把每个控制面与相邻断面间的整条窄带相交，得到向草坪伸出的下限与退回的上限，避免漏掉细小控制面。由长到短逐级传播尚未满足的进退量，同方向只取最强要求，不叠加成串小包。`outer_shrub_curve.py` 再按共切圆弧求解，对临近控制面施加单侧净距约束；**不强迫弧顶经过树心或多边形顶点**。最后对整面复核，既查本组缺植，也查其他组团闯入留草。冲突、定稿原弧混用或面积无解时停止，不删条件凑形。
- **怎么验收**：读 `outer_curve_audit.lawn.spaces` 或 `sites[].lawn_space.parts[].spaces` 的 `violation_m2`，并复量 CAD。多净块时同一 ID 可分块记账。还要看空地能否连成一片、主景能否带住次景、哪段主动安静。断面进深是从实边量到地被自由边的距离，不是分弧数量、反弯次数或轴段净宽。

**同场地单变量校样**：C、D 同为 96 × 30 m，只将林下窗口平移 36 m。距左端 25.5 m 处的地被进深由 3.63 变 7.29 m，61.5 m 处由 6.98 变 3.65 m；主树组处（42 m）由 14.29 变 14.27 m。变的是窗口，主树组仍稳。若改了窗口，湾仍在旧站位，或远端一起摆动，先查空间登记和观赏方向，不要改波数。

## 需要指定肩湾时再点控

![同一地块的四种原创试画：长肩、错峰、收放、短插](lawn-edge-atlas.png)

四图均从原生圆弧计算，不是机构原图。第一图只设一处长肩，不要求反弯；第二图给两侧各一肩一湾；第三图把收口放在入口附近；第四图拆成不相接的植床，让草坪直接接边。图中净宽沿同一居中轴段计算，不能据此给四种手法排优劣。

1. **定空，不先画满边。** 从主视点向目的地画草坪轴，单独标出活动腹地、进出口、应保留的直达路缘段、低植视口和不能动的树石。把真实禁种面写入 `protected`。用 `lawn_axis` 检查一段等宽净空；扇形视锥、养护机具回转和乔木净空仍须另核。
2. **只锁必须控制的转向。** 在主景、树组有纵深的地方落主肩，向草坪凸；把草坪需要向林下延伸的位置定为深湾，向种植面凹。主肩前留一段长引线，过肩再收；深湾让转向分散到更长的行程。对岸先回应留白，不照镜子。没有明确点控要求时不点肩湾。
3. **按走向给少量 `free` 点。** 从 `frontage` 起点走向终点，依次给接脚方向、肩、湾、次肩和收脚所需的点；不把每棵树、每种植物或投影边缘都设成必经点。先移动肩湾改变开合，再调 `tension` 消掉突然转舵，不能靠光顺补救错误构图。
4. **小尺度服从大尺度。** 入口一收一放，宽处换种，短花带在转折前退尽，远端可直接留草。用 `natural_drift.partition_bed()` 在定好的母线内先画一条长的开放分种线，短线接实后停。末端不足一行时并回邻片，不能拉出零宽针尖。明确指定多层内偏才画环带。

| 场地 | 优先动作 | 同尺复核 |
|---|---|---|
| 中庭或活动草坪 | 先保连续核心；两侧主肩沿观赏方向错开，让一侧的湾承接另一侧的肩 | 看最窄处而不是最大内接圆；草坪不能只剩一条漏斗 |
| 沿林长边 | 用一个长肩承接一组树，湾只在林下可进入或可观赏处出现 | 关掉树冠看线，开树冠看纵深；树干可直接落草 |
| 花境草径 | 在行进转向前只让一岸先探出，另一岸延后；侧翼局部放开 | 脚下留连续可维护草面，不能由透视照片推断净宽 |
| 园路、台地或仪式轴 | 容许直线、圆弧和明确交角；仅在可种土面内部做进退 | 一条线只能承担一个明确角色，别把路缘、地形脊线当草灌边 |

### 指定点位的双岸简报

在技能根目录运行[完整双岸简报](lawn-edge-example.json)。这是 66 × 40 m 的原创构图例，不是对任何公开项目的描摹。`widths_m: []` 只出母线，不默认套圈。

```bash
python scripts/landscape_cli.py layered-planting --brief references/lawn-edge-example.json --output lawn.dxf --report lawn.json
```

- `groups[].outer.frontage` 是同一已核边上的起点、途经点、终点。`free` 不重复端点。新作单段贴边 `large_lawn` / `park` 自动启用草坪光顺；明确写 `outer.lawn` 而未定场景时使用 `large_lawn`。`preserve`、`vertices_xyb_m`、`source`、规则式、裁片或多段贴边不要混用控线对象。
- `outer.lawn: {"shoulder":1,"bay":3,"hold_m":0.2,"tension":0.8}`：下标从 **0** 起，分别指 `free` 第 2、4 点。这两个可选字段分别标识一个需要锁点的主肩、主湾，**不是曲线起伏数量**。其他进退由 `spaces` 控面，二者可并用。点控和空间控均锁定捕捉后的两端。`hold_m` 是设计点到**实际自由弧**的允许偏差，默认 0.20 m，不是施工放样误差，更不是对整条曲线的限制。点位须落在相应凸/凹弧段，不要求是某个坐标轴的数学极值。
- `tension` 范围 0–1，默认 0.65。低值偏向原手势，高值更重视渐变，**不等于直接放大弓高**。先看默认，再用相同点试 0.3 / 0.85。若宽腹被拉瘪或第二个转折失焦，先挪引导点或降低张力。候选弧数会切换，单项指标不保证随参数单调改变。
- 选填 `groups` 简报顶层 `lawn_axis: {"points_m":[[11,20],[55,20]],"width_m":14,"min_stagger_m":20}`。用实际草坪的一条**直轴**，起止断面之间必须留得下宽 14 m、以轴居中的平头矩形。`min_stagger_m` 可省，指定正值则两岸都须有落在此轴段上的主肩投影；所有相对主肩中最近的一对错开至少 20 m。本例数值不是通用定额。多条弯折轴分段调用 `outer_shrub_curve.audit_lawn_axis(spec, domain, groups)`，传 `cad_linework()` 核过的原生母线组。
- 净宽、错峰或显式肩湾无解时停止该次出图，检查坐标、点序、硬边、轴段和实际需求；不能自动缩小净宽、调换肩湾或删约束。没有明确空间依据时不填错峰下限。非草坪场景沿用[外圈及分种规则](groundcover-line-methods.md)。

**独立复量双岸示例。** 在技能根目录用同一 Python 环境执行。只适用于该示例无孔洞、无其他地类的米制计算图；真实项目需按原坐标和单位扣回保护面、设施与其他占地。

```python
import sys, ezdxf
from shapely.geometry import Polygon, box
sys.path.insert(0, 'scripts')
from outer_shrub_curve import sample_ring

doc = ezdxf.readfile('lawn.dxf')
edges = doc.modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
assert doc.units == 6 and len(edges) == 2 and not doc.audit().has_errors
grass = box(0, 0, 66, 40)
for edge in edges:
    bed = Polygon(sample_ring(edge.get_points('xyb'), .00005))
    assert edge.closed and bed.is_valid and grass.covers(bed)
    grass = grass.difference(bed)
assert grass.covers(box(11, 13, 55, 27))
print(round(grass.area, 1))
```

## 如何判断曲线有没有劲

- **先过可行性。** 母线定向后让种植面在左，正转为凸肩、负转为凹湾。在相切圆弧的共同切向与弧长上求解；控制点投到有限弧而非延长圆。除最近点的转向外，再向前后各看半个 `min_inflection_span_m`（大草坪各 1.9 m，端部截至接脚），两侧净转向须一致、合计至少 2°，防止用几乎平直的小反弯冒充主肩。先检查整圈有效、可种域、漂移、弧长和半径，再比线形。
- **看收放而非段数。** 对自由边取有符号曲率 `κ = 转角(弧度) / 弧长 = ±1/R`。求解时降低短距离内的大幅曲率变化，并弱约束整体弯曲量。选优同时考虑偏离手势、弧数、反弯次数、最大曲率跳变及总变差。长引线与紧肩之间的过渡应顺，但不能把湾抹平。原生复合圆弧是 **G1 相切，不宣称 G2**。
- **读 `outer_curve_audit.lawn`。** `controls` 给实落点、偏差和局部转角；`stroke_lengths_m`、`stroke_turns_deg` 把同向弧合为一笔，不把分种拆点当新节奏。连续三笔的长短比和绝对转角比均小于 1.25 时 `repeated_strokes` 提醒回看均分波。看 `max_curvature_jump_per_m`（最大相邻曲率差绝对值）和 `curvature_variation_per_m`（其总和），只比较**同尺度、同底图、同收头**的自由边；不跨硬边相减。降低数值不能凌驾于控制点和空间要求。
- **读每个组报告的 `lawn_axis`。** `clear_width_m` 取两侧最近边距的较小值乘二，裁到轴段两端之间，按圆弧离散误差每侧预扣 0.25 mm；不是任意方向的最窄宽度。`shoulder_stagger_m` 是实落点的轴向距离，不是弧长或两点直距。只算同一连通草坪边界上、向轴垂直投影不穿其他地块的主肩；无可比点为 `null`。`open_patch_m2` 是可种域扣除组团后包含轴的连通余面，只有其余面确为草坪时才能叫草坪面积。
- **最后回读。** `review` 不能作为合格。关树看轮廓、叠分种核交点和面积、开树复核净高和采光。米制计算 DXF 不是正式施工图；毫米制按[云图灌木图](yuntu-drafting.md#植物分图)保留 bulge、开放分种线和实体 `ZIGZAG` 倍率，转 DWG 后复量。参数见[技能试算表](outer-shrub-line-rules.json)，不是设计单位公布的半径、比例或工程规范。

## 公开案例索引与读图依据

2026-12-12 核读项目官网与设计方供稿。木藕图号按正文图片从 1 计，网站调整时优先找图名或图注。以下是读图后的设计转译，不代表各机构使用同一算法。原图留在来源站，不把摄影透视、树荫或色块像素当施工坐标。

| 案例与可定位图位 | 观察 → 画法 |
|---|---|
| [Tom Stuart-Smith Studio · Surrey Garden](https://www.tomstuartsmith.co.uk/projects/surrey-garden)｜草径尽端草亭、右侧修剪绿篱，图片指纹 `ffb7c91456dca925` | 远端亭子组织视线，近侧草本向草径探出，草径仍读成一条完整的长向空间。先保草径，枝叶层次不转译为每隔几米挖一道湾。 |
| [Tom Stuart-Smith Studio · Oxfordshire Garden](https://www.tomstuartsmith.co.uk/projects/oxfordshire-garden)｜球丛与镜面建筑、跨草地台阶，`2f41e88f510445e1`、`c084b9a84e14d758` | 修剪球散落在草面上，右侧另有连续花境，台阶承担硬质收口。落草的独立球不自动并进花境，直边不为迁就圆球改成波纹。 |
| [蓝调国际 · 武汉联投半岛公园](https://mooool.com/wuhan-lian-tou-peninsula-park-by-blues.html)｜总平 `1-5.png`、吊床 `1-20-ykt.jpg` | 总平左下大草面连续，右侧活动节点密，吊床前是实铺面。大面留整，小节点分别核出入、停留和种植，不能把跑道弧线搬成地被线。 |
| [华南理工大学建筑设计研究院 · 华工南正门及周边](https://mooool.com/beautifying-the-campus-a-landscape-improvement-project-at-south-china-university-of-technologys-south-gate-area-and-surrounding-area-by-architecture-design-research-institute-south.html)｜分析轴测 `01-10-k0i.jpg` | 主门视轴上排列摄影点，侧翼另有穿行、停留与骑行。先分直达轴和侧向活动口，后定可种区；这是空间组织依据，不把分析图标成已建草灌实线。 |
| [山水比德 · 长沙龙湖春江郦城大区](https://mooool.com/changsha-longfor-%c2%b7-chunjiang-licheng-district-by-guangzhou-s-p-i-design-co-ltd.html)｜图 42 `DJI_0453`、31 `DJI_0277` | 总俯瞰中两栋楼之间的草坪向下部横向展开；水杉林下草面连续。先定长向贯通与侧向扩张，白色园路另锁，不对树干逐个起包。 |
| [致舍景观 Z’scape · 三亚观岚花园](https://mooool.com/garden-dream-nature-painting-sanya-guanlan-garden-by-zscape.html)｜图 48–49 疏林草地 | 左侧低丛从树下向草坪伸，右侧几株树直接落草。只在有下层群落的一侧起肩，另一侧允许长留白。 |
| [未名设计与北京远洋景观规划设计院深圳分公司 · 文心公园](https://mooool.com/revitalization-of-wenxin-park-shenzhen-by-wmla.html)｜图 8 `002-31`、11 `002-10` | 俯瞰冠缘探入草坪，人视座席前仍开敞。把观察点、草坪面积和林下净空作为校核项，不用冠缘代地被边。 |
| [AUBE 欧博 · 深圳人才公园二期](https://mooool.com/shenzhen-talent-park-phase-ii-by-aube-conception.html)｜图 25 活力草坪轴测、22 `01-22-rue` | 园路右侧白花带在近处较宽，向弯道退尽，草面连续。花境只占一截，另一侧观赏草不能隔路并到同一片。 |
| [MYP 迈柏 · 无锡三水汇科技生态公园](https://mooool.com/wuxi-sanshuihui-tech-ecology-park-by-myp.html)｜图 11–12 微地形、17 生态草坪 | 几丛草本斜探入草面，间隔处草皮抵路。依实际高差与水分分段起落，不把湿生带沿路复制。 |
| [SED 新西林 · 蛇口时光草坪公园](https://mooool.com/time-lawn-park-of-shekou-by-sed.html)｜图 2 `02-051-scaled` | 健身区与白色步道之间弯带，深色灌草靠一侧，另一侧留低草过渡。先锁两条铺装边，再在有纵深的一段做偏心植带。 |
| [MVVA · Brooklyn Bridge Park](https://www.mvvainc.com/projects/brooklyn-bridge-park)｜Pier 3 `200610efrossard_bbpark_pier3_3537`，[园方说明](https://brooklynbridgepark.org/places-to-see/lawns/central-lawn/) | 低栅草甸之间由窄口进入开阔草坪，远景落在天际线。先核入口再一次放开，别重新夹腰；围护功能与可通行宽度分开核。 |
| [Piet Oudolf · Hauser & Wirth](https://oudolf.com/garden/hauser-and-wirth)｜照片 07、08 | 07 左侧草径沿一束宿根转弯，右侧是另一条碎石道；08 草径被前景遮后再显。用一侧长引线带转向，给低草径留完整走廊。 |
| [Reed Hilderbrand · Rowdy Meadow](https://www.reedhilderbrand.com/projects/rowdy-meadow)｜`2439_N130` 与 `Ribbon Planting` 三联图 | 围墙菜园左侧植带顺一个长势收束，多束分种在里面合分。原设计含折面，借的是主次关系，不声称原曲线相切。 |
| [West 8 · Jubilee Gardens](https://www.west8.com/projects/jubilee-gardens/)｜2012 总平中央草坪、伦敦眼俯瞰 | 红色图斑集中在右上端、下斜边、左下端，断开处留草。只借局部探入的节奏；浅色花岗石路径不可当软边，图斑不等于竣工品种。 |
| [纬图 WTD · 华润光谷润璟公园](https://mooool.com/china-resources-wuhan-optics-valley-runjing-park-by-wtd.html)｜图 10 `03-14`、19 `03-15` | 长缓肩向右上退湾，短边再收；近景可见实体浅色收边。借开合，不对硬质交点强行光顺。 |
| [中国建筑西南设计研究院 · 悦清公园](https://mooool.com/yueqing-park-by-cswadi.html)｜图 18 社区活动大草坪 | 蓝色跑道内整幅草地承担活动。保留跑道和连续活动面，不为自然感挖几道小湾。 |
| [Nelson Byrd Woltz · Lakeshore Park](https://nbwla.com/work/lakeshore-park)｜`DJI_0023` Mound | 对称弧路夹持中间草坪，开口正对集散面。保留轴线，不强制错肩。 |
| [Dan Pearson Studio · 十胜千年森林](https://www.danpearsonstudio.com/tokachi-millennium-forest/)｜Earth Garden `DSC2779-copy` 与 Meadow Garden 说明 | 前者波浪是地形起伏，后者才涉及大笔宿根群落。先分平面和竖向，不能把明暗分界描成地被波纹。 |

**两次图面核对，可按原图复查。** 左上为原点，不校透视，不换算米。Rowdy Meadow 1200 × 799 图（SHA-256 前 16 位 `c1977e08b2c929b7`），在图高 1/4、1/2、3/4，右侧植带临草一边约落在图宽 52%、50%、42% 处：读到的是先蓄后收。Jubilee Gardens 1664 × 2200 总平（`f3340facedcf93cf`），在 y=1140、1300、1400 取中央草坪两路间横截，净跨像素区间分别为 `[514,1167)`、`[537,984)`、`[519,805)`，首个连续红段起点 x=1045、835、746，约在净跨 81%、67%、79%。判图用连续至少 10 px，灰路 RGB 极差 <32，红块 R>100 且比 G、B 各高 >40。只说明此段中间探入较深，不拿这些比例生成其他场地。
