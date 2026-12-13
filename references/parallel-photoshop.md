# 并发制作 Photoshop 汇报彩平

## 选入口

Windows Photoshop 装有 COM 自动化服务时，可在同一桌面会话用 `Photoshop.Application` 调用 JSX。用已登记的 CAD 生成成套图纸时运行 `scripts/build_print_board.ps1`。单张草图或少量图层可直接用 `scripts/invoke_photoshop.ps1` 运行 JSX。新城项目的 A3 版式和配置在 [xincheng-print.json](xincheng-print.json)。

先核对输入 DWG、DXF 和已登记几何作业的指纹、单位、图框和控制尺寸。配置中的对象句柄、代表点、面积、出图坐标、设施名称和节点取景只属于这个项目。收到新图时按实际对象重建配置。画幅、图例和节点栏的排版函数在 `prepare_print_board.py` 的 `compose` 中，当前成品模板为 A3 横版、300 ppi。其他版式可沿用预组装和 Photoshop 回读脚本。

在此样例中，总平参考为供稿《滨江湿地公园彩平》，局部参考为《现代公园》石铺装和白枝树冠。`trained_plan_assets.py` 检查训练分级、原 PSD、合成图、植物切片和材料原图的哈希。版式配置保存参考图层索引与场地色阶取样位置。乔木通过登记锚点、实际 CAD 冠幅、等比缩放和四分之一圈旋转落位。草地、砂色园路、板材和塑胶场地按各自边界贴材。视觉表现周期按本图尺度换算，施工规格需由项目材料表给出。

## 分工与计时

| 环节 | 操作与验收 |
| --- | --- |
| CAD | 在一次 DXF 读取中提取原始形状、设计线、树心和冠径。优先使用 HATCH 和闭合边线。铺色需要由线构面时核对代表点、面积、孔洞及边界，实例中把停车带按两条原弧连接，单独存放推导面。 |
| 素材 | 按原切片、朝向和冠径去重，多进程缩放已登记的树冠、制作训练库材质。供稿草坪在同一 CAD 铺贴坐标中生成连续底纹和局部叠加，各有可编辑蒙版。定向铺砖保留模数，树影取自树冠透明通道。内存有限时减少 `-Workers`。`-Benchmark` 同输入串行、并行各跑一次，对比登记的树冠与常规材质。 |
| 预组装 | `stage_layered_psd.cjs` 在 PS 外写入具有矢量蒙版的实色形状、单株树冠、核查分组、嵌入的 ICC 和定位路径。几何路径的坐标单位为成品像素。临时 PSD 的合成预览由 Photoshop 在下一步生成。 |
| Photoshop | 使用现有写入互斥锁一次提交整份作业。打开临时 PSD、生成可编辑文字、保存交付 PSD，关闭后重新打开，并导出 PNG。复核字体、尺寸、开关状态与图层数，在内存中改字、移动树冠、改矢量填色并取样确认，再关闭测试文档。 |
| 成品 | `verify_print_board.py` 从保存文件读取矢量蒙版和原生定位路径，对照 DXF 边界、孔洞和图内尺寸。逐株对比原素材变换后和 PSD 落盘的可见 RGB、透明度，复核材质层与球场原始标线。比较保存前导图、重开导图和内嵌合成图。最后并排看主样与全图，以及植物、铺装、路线交叉与球场的局部。 |

统计各段耗时，区分素材并发、分层写入、Photoshop 保存和验收。批量建空层的倍数只适用于该基准。更换硬件或图幅时重测。在 UXP 插件中，可将多个 Action Descriptor 交给 `batchPlay`，需要修改文档状态的操作进入 `executeAsModal`。此处交付脚本走 Windows COM 和 JSX。 [Adobe batchPlay](https://developer.adobe.com/photoshop/uxp/2022/ps_reference/media/batchplay/) · [Adobe executeAsModal](https://developer.adobe.com/photoshop/uxp/2022/ps_reference/media/executeasmodal/)

`strict` 临时校样按磁盘余量选 PNG 压缩等级。估算每张 4 字节/像素，工作盘可用空间达到全部校样估算量的两倍再加 1 GiB 时，`proof_png_compression=0`；不足或未指定则用 1。交付预览及其同目录的开关图始终用 1，不取消重开、逐像素对照或编辑探针。奉化 6000 × 3375 同一 PSD 在 Photoshop 25.11 以正、反顺序各测一次，PNG 1 平均 2.726 秒/张（约 18.4 MB），PNG 0 平均 0.612 秒/张（约 60.8 MB）。两种 PNG 和不压缩的 TIFF 与基线解码像素相同。为保持原有 PNG 校样路径和格式，没有把中间文件改成 TIFF。这是单张导出实测，不是全流程提速比例。

## 在本机复跑

### 批量出图与复核

`render` 默认 `balanced`，`render-batch` 默认 `fast`，旧的 `build_print_board.ps1` 默认 `strict`。风格比选需要 Photoshop 重开和 CAD 对位时，给批量命令显式传 `--profile balanced`。`--verify-level strict` 会同时生成原生校样。已有快速稿要做严格终校时，用新工作目录重出。

- `--workers` 设置全批的备料线程预算。`--pipeline-concurrency` 控制同时在制的图板数，范围 1–4。总预算 6、双路时每板最多 3 个备料线程，Node 解码和节点放大图也使用每板限额。正常备料用线程池，`--benchmark` 的对照用进程池。
- CAD 场景、DXF 回读、覆绿核查和原生笔刷按各自的输入指纹合并同一份计算。覆绿审查图随每张图板落到自己的工作目录。复现已审稿的笔触时，保留同一 `native-brush` 缓存中的 `strokes.psd` 和清单。
- Photoshop 的原生笔刷与终稿共用当前桌面会话的写入互斥锁。分别查看 `timings.writer_wait_s`、`timings.writer_execution_s` 及 `production.json` 中的 `photoshop.result`。`--lock-timeout` 限制等待写入锁的时长，运行中的 JSX 按实际完成时间返回。
- 在 CLI、SDK 和 MCP 独立提交的渲染中，正在使用的工作或交付目录会报占用。批次中部分失败时，CLI 返回非零退出码，MCP 返回 `isError`，逐板结果保留成功的交付路径。单独重跑失败风格时选新的输出目录。

本机的串并行对照、成图哈希和下一处耗时集中在新城复核记录里。实测报告

### 单图出图

Python 环境使用项目的 `.venv`，依赖 Pillow、NumPy、ezdxf、Shapely 和 psd-tools。运行时已验证 `ag-psd@34.2.5` 和 `pngjs@7.0.0`。下例将 Node 依赖放在项目工作目录。全新环境可先在那里执行 `npm install --no-save --no-package-lock --ignore-scripts ag-psd@34.2.5 pngjs@7.0.0`。

```powershell
$project = '<project-dir>'
$skillRoot = Join-Path $project 'landscape-cad-psd'
npm ci
$run = Join-Path '.' ('run-' + [guid]::NewGuid().ToString('N'))
& "$skillRoot\scripts\build_print_board.ps1" `
  -Python "$project\.venv\Scripts\python.exe" `
  -SourceJob "$project\验证结果\正式彩平-20261209\plan-job.json" `
  -Dxf "$project\验证结果\真实CAD输入\source-export.dxf" `
  -Brief "$skillRoot\references\xincheng-print.json" `
  -Work "$run\work" -Delivery "$run\delivery" -Workers 4 -Benchmark
```

新项目若尚无 `plan-job.json`，先按 [CAD 与 PSD 制作流程](cad-psd-workflow.md) 核准项目映射。项目配置的 `legend` 提供所需图例名称和对应填色，`insets` 提供取景中心、索引落点和局部放大倍率。脚本检查颜色是否来自可见几何；没有乔木时自动略过树图例、树冠组和定位路径。`build_print_board.ps1` 运行完成时写出 `production.json`、`audit.json` 和 Photoshop 回执。诊断文件及缓存留在工作目录，交付目录存放最终 PSD 和重开导出的 PNG。若输出名被占用，用新目录重跑。

## 图面与商用素材

- 道路名称、活动设施名称与图层对象按空间位置核对。保留源图关闭的分区框供核查，避免把索引框画成种植面。树冠的尺寸依据为 CAD 符号；苗木品种、栽植规格、实际阴影长度需项目资料支持。
- 工程面与表现面分组。节点标题与主图索引一一对应，同一显示文字可使用不同图层名称。项目没有已核实的真北时，可保留 CAD 坐标轴。比例尺随出图变换生成，另用图内两个方向的尺寸复核。
- 商务汇报交付登记底图、供稿切片、纹理和参考案例的来源及使用范围。源资产存在和可回贴能验证素材身份；项目商用许可另行登记其凭据。预览与 PSD 共用嵌入的输出色彩配置。跨机编辑注明字体来源。版面上的局部放大图在出图时从同一组几何、原植物母图和材质生成，修改主图后重新运行以更新。
- A3 校验同时读取像素宽高和 ppi。原生像素值使用亚像素容差，落在切图边界的亚像素差应结合原 CAD 曲线离散精度判读。用于印厂的专用纸张配置、打样和出血由实际订单决定。
