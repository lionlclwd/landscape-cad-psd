# CAD 图纸预检与对象分类

## 草坡微绿地

先确认图框和单位。`classify-cad --dxf <DXF> --mapping <项目映射>` 返回 `classification.grass_mounds`；指定输出文件或 `--compact` 时摘要含 `grass_mound_count` 和 `grass_mound_scan_status`。`prepare-cad` 在 `plan-job.json` 另存各层轮廓 `ring_px`、句柄、合缝量与外圈面积，不虚增 CAD 实体、苗木或计价面积。

`scripts/grass_mounds.py` 筛选可见地形层，按米制拼接互为最近、无歧义的端点，识别连续内收的三层以上曲线。现状测量、屋面、水池、道路、铺装、球场、踏步等不升格为草坡。零散弧、过大断口、同心圆及混合用途保留人工核读。`identified_schematic` 仅代表表现识别，最外等高线不一定是坡脚；不同层的面积不能相加，也不能由层数反推绝对标高。

奉化 `3222` 红线内，`yyydx` 的 30 段线组成 4 层，外至内面积约 149.14、106.67、66.88、24.49 m²。无草地填充，按用户确认的草坡处理。出图用 `YYY景观` 内侧路缘和东南角 `yyypz / 16A06` 收边，留出两处横穿构件。原线可在 `CAD_mound_yyydx` 路径核对；`04B` 组单独控制草坡形状、草纹、受光与背光。自动识别与项目收边分别验证：其它图纸须复核当地边界和构件，不沿用奉化句柄。[项目实测脚本](../../验证结果/奉化体育公园-20261212/focus_board.py)

## 快速入口

```powershell
python scripts/classify_landscape_cad.py input.dxf --output preflight.json
```

输出文件记录实体与图层规模、文字和尺寸标注、填充模式、块名称、可能的图纸类别、标注周围最近 CAD 实体候选以及需要视觉核读的分类。`source_geometry_calibration` 仅在配套 `项目映射.json` 和已登记尺寸句柄能核实同一图纸时填写。

分类证据按以下类别分别读取。

1. 短对象式标注作为类别标签候选，并单独报告最近几何候选。文字锚点与最近图形之间的距离只用于定位，不能单独确认语义或对象边界。
2. 规划说明、技术参数和长句中的类别词进入 `annotation_context_mentions`。这只说明文字提到类别，例如“河流控制宽度”，不能据此确认设计对象存在。
3. 图层和块名作为独立提示，可支持自动筛选与图层映射。数值块名、通用图层名和复杂项目图层仍可能需要块定义、可见性及工程师确认。
4. 无名称的闭合多段线、圆、填充和图块数量只说明几何存在。预检不凭形状猜成园路、平台、水体、树种或活动设备。

## 多方案、单位冲突与红线

```powershell
python scripts/landscape_cli.py classify-cad --dxf input.dxf --mapping 项目映射.json --output preflight.json --compact
python scripts/landscape_cli.py prepare-cad --dxf input.dxf --mapping 项目映射.json --output 新登记目录
```

未指定 `--mapping` 时预检尝试读取 DXF 同目录的 `项目映射.json`。显式文件不存在会报错。核对 `source_geometry_calibration.status` 和 `mismatches` 后再读数量。`invalid_mapping`、`not_evaluated` 不是零场地结论，前者不会退回全图计数。不要把其他方案的句柄、实尺或哈希复制进新图。

- 在映射中给出 `units`（`m`、`cm`、`mm`、`in`、`ft`）和 `dimension_handles`。核对模型空间的对齐尺寸，或端点实距也等于实测值的线性尺寸。拒绝替代文字、尺寸与定义点不符的记录。有单位说明时用 `units_note_handle` 与 `required_units_text` 核原文。无说明时同时要求 `source_dxf_sha256`、有来源的文字 `units_basis` 和 `expected_dimensions`（句柄到模型单位长度的映射），至少两条端点不同的有效控制尺寸；复制或反向重复同一线段不算两条。数值自洽不证明物理单位，仍须核项目说明、指标表或已知实尺。
- 同图多个总平时用 `"scope_to_frame": true` 和 `"frame_handles": ["已核红线句柄"]`，选模型空间有效闭合多段线。边界按真实圆弧采样；`frame_areas_m2` 是各独立边界的解析面积，不是多边界并集、扣孔面积或绿地指标。多条边界按任选一条完整覆盖判断，不把内圈自动当排除区。球场按整个框核对，树按树心核对，外围道路和背景线仍按取景窗保留。一般文字、图层及候选实体统计仍是全模型范围。
- 仅将核实的树位层映射为 `geometry_layers` 中的 `trees`。`mapped_tree_scope` 列出可见平面圆的 `handles`、界外 `outside`、不可用 `excluded` 和同心重复 `duplicate_centers`。同心重复会阻止登记，不自动推断套圈是否代表多株；图块树和无表树种另核。`prepare-cad` 把红线限制传给自动球场出图，已指定的 `court_occurrences` 仍按项目人工规则复核。

## 球场证据与回读

摘要读 `sports_court_scan_status`，完整报告读 `classification.sports_courts`。文件头与核准单位分别记在 `declared_unit`、`effective_unit`，两者不符时 `unit_conflict` 为真。没有映射且本单位未命中时，会对可见的命名羽毛球、篮球图块（含嵌套与阵列）探测米、厘米、毫米候选。`check_units` 只提示核尺，不替换单位，也不代表已穷尽所有球类和单位。

`evaluated` 表示已执行扫描。`count` 含 `identified_schematic`，另报 `schematic_count`，不等同于标准比赛场地数量。逐项核 `playing_area.ids`、`evidence`、`coincident_frames` 和 `review_candidates`：

- `confirmed_markings` 表示满足识别器的标线规则，不代表施工或竞赛合规。`multi_sport_markings` 单独核叠用情况。
- `identified_schematic` 需要块名和内部几何相互支持。羽毛球示意框需短、后发球线、单打边线及分区中线；篮球练习区需篮圈与方向不同的同心罚球弧。`marking_envelope` 只是线域，自动出图不据此补一个矩形塑胶面。圆弧按实际弧段判断是否位于框内，不按圆心裁切。
- `review` 保留无充分标线或存在冲突的矩形，不计入已识别数。双线框去重不合并相邻场地。出图核对 `registration.json` 的 `courts`、路径数量及原句柄，不用推荐颜色替代场地识别。

## 目标对象族

景观条石、条石座椅、廊架、景观台阶与汀步读 `classification.landscape_elements`。先看核定范围，再查每个 `path` 的语义、闭合轮廓、原边句柄和待核原因。[五类判读、案例和计量边界](landscape-elements.md)

分类词典覆盖主/次园路、平台、台阶、构架、停车场、活动区及设施、树木及树丛/主景树/孤植树、建筑风格、小区、异形建筑、湖泊/河流/溪流/水体、假山/置石和地形。报告分别记录对象式标注候选、上下文文字提及、图层/块名提示和需核图类别。

把已知类别与具体对象关联前，核对标注锚点、最近图形的包围盒、图层开关、块嵌套、坐标系、外部参照及边界包含关系。道路类别需要网络连通、宽度和端点关系。水体类别需要连续水岸边界。树木类别需要对象中心、符号几何和定位说明。活动设施与建筑风格需要项目说明或对象明细。

## 当前样例覆盖

本轮快速检查对真实 CAD 导出样例读取到 50,706 个模型空间实体、129 个图层、3,137 个文字对象、27 个标注、107 个填充和 16,394 个图块插入。已核实单位说明为米，登记的两条尺寸为约40m和28m，配套像素密度为8 px/m。这是单个综合总图样例的计数与样例级单位检查，不是分类准确率测试。

报告中标注“河流控制宽度”进入 `annotation_context_mentions`，不作为河流对象标签。规划长句与短对象标注可同时出现在各自证据字段，互不覆盖。建筑不可逾越线进入独立的 `建筑轮廓线` 类别，不作为建筑实体。对象式标签最近的图形仍是待核候选。树位圆、植物图层和名称都不能直接证明树种、冠幅或孤植/群植意图。

## 精度验收

商业投用前需建立多项目独立验证集，覆盖新建公园、住宅、滨水、山地、商业广场、古建保护、综合管线总图以及不同 CAD 软件导出方式。按对象逐个标注类别、边界、孔洞和引用关系，采用项目隔离的训练/验收划分，统计逐类 precision、recall、漏检与误检，以及需要人工复核的比例。仅单份 DWG 的关键词命中数不能说明达到商业级准确率。

凡标注与几何关联未核实、类别歧义、重要对象无标签、图层冻结或嵌套块解析不完整的项，保持人工复核状态。将人工确认结果、来源文件哈希、坐标变换、对象句柄、判读人和复核日期写入项目记录。不要通过渲染风格或规范检查去修改源几何。
