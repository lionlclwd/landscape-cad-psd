# Photoshop 原生能力实测

本机 Photoshop 25.11.0 在 960 × 640 px、72 ppi、RGB 8 位 sRGB 合成样例中通过 13 个模块。覆盖文档、嵌套组、像素填色、可编辑文字、选区求交与反选、羽化和 Alpha 通道、命名路径、缩放和平移、正片叠底与不透明度、剪贴及像素蒙版、嵌入智能对象、像素层高斯模糊、反相调整层与 PSD/PNG 重开导出。独立审计通过 160 项，保存前后 614,400 个 RGBA 像素全部一致。

## 验收方法

- 使用独立工作副本和新输出目录。先读回操作参数与目标状态，再关闭重开原生 PSD。用 psd-tools 读图层和类型，用 Pillow 核对保存前后像素及固定坐标的预期颜色。COM 回执只代表调用返回，能力结果来自原生断言和独立验收。
- 读取百分比不透明度时按 PSD 的 8 位精度比较。65% 在本样例中落盘为 166/255。新建像素蒙版后切回 RGB 复合通道再读合成颜色。
- 创建调整层前检查活动路径、选区与通道。需要全图调整时明确全画布选区并避免活动路径干扰。反相启用和关闭分别导出，独立检查七处采样点的预期颜色与反相值。脚本即时采样曾读到旧画面。
- 素材准备、文件整理和独立验图可以分给多个进程。Photoshop 写入经 `scripts/invoke_photoshop.ps1` 的同名互斥锁依次执行，一次提交同一文档的一批相关动作。锁只约束使用该入口的进程，超时参数只限制等锁时间。
- 为每份作业记录 jobId、原生执行时间和产物。检查并发提交时执行区间有无重叠，逐份重开。跨作业比较以解码后 RGBA 为准，另记录 PNG 文件哈希。Photoshop 的 iTXt 元数据在不同作业间可变。

## 本轮结果

两份同时提交的作业在同一 Photoshop 写入锁下依次完成，执行区间间隔 183 ms，各通过 13 个模块和 160 项独立检查。两份重开 PNG 的 RGBA 相同。重复提交到已有输出目录被拒绝，五个既有产物的 SHA-256 保持一致。

12 张 512 × 512 合成图以串行、2 进程和 4 进程各测 3 轮，中位数分别为 0.254、0.267 和 0.213 秒。像素与 PNG SHA-256 一致。该结果适用于本样例的备料负载，真实项目应按素材规模与内存再测。

智能对象替换和外链、曲线及其他调整层、原生图层样式、智能滤镜、修复、CMYK/多位深、UXP 与 COM 卡死恢复仍待实测。后续按功能建立可重复的样例，记录软件版本、参数、实际效果和失败行为。

## 复跑

`<项目素材>` 保存原生测试与独立审计脚本。以下使用已安装 Skill 的写入入口和项目 Python 环境。

```powershell
$skill = '.'
$lab = '<photoshop-lab>'
$python = '.\.venv\Scripts\python.exe'
$run = Join-Path "$lab\results" ('ps-native-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $run | Out-Null
@{jobId=(Split-Path $run -Leaf); outDir=$run} | ConvertTo-Json | Set-Content "$run\job.json"
& "$skill\scripts\invoke_photoshop.ps1" -ScriptPath "$lab\photoshop\native-capability-probe.jsx" -JobPath "$run\job.json" -ReceiptPath "$run\receipt.json"
& $python "$lab\photoshop\verify_outputs.py" --run-dir $run --out "$run\audit.json"
```

原生样例、并发校验与备料数据位于 `<项目素材>`。完整能力索引位于 `<项目素材>`。
