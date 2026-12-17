# 素材与数据

本目录提供 13 套内置预设的树冠、枝条、地表、水面和铺装切片。公开切片保留素材 ID、文件哈希和可用的原图层参数，采用仓库的 [MIT 许可](../LICENSE)。

- `style-previews/` 的 WebP 上方展示分类素材，下方嵌入 648 × 388 像素彩平小样。同名 PNG 可单独下载彩平小样。[选样图册](../references/style-gallery.md)
- `plan-library/preset-assets.json` 按预设 ID 列出素材文件与预览。清单内的材质和树冠路径相对于 `plan-library/`，小样路径相对于仓库根目录。[素材清单](plan-library/preset-assets.json)
- 49 个单株切片各有一条来源记录，含 41 个原生投影和 8 个仅用原像素的切片。`shadow: null` 表示源图层未启用投影。[单株与原生投影](plan-library/crown-effects.json)
- `stone-materials/` 包含来自 ambientCG 和 Poly Haven 的 20 张 CC0-1.0 石材贴图。每张对应的来源、授权页和哈希保存在 `catalog.json`。使用另一个已核石材目录时可设置 `LANDSCAPE_STONE_CATALOG`。
- `assets/shimao-yuntu.zip` 和 `assets/huachuan-09/symbols-and-fills.dxf` 是专用施工图样式预设的外部资源位置。请使用经授权的原版，并通过脚本的指纹校验。
- 出图简报可设置 `training.asset_source` 为 `bundled` 以调用内置素材。省略 `training.library_root` 时默认使用内置素材。需调用项目素材时，使用 `project` 并设置相对于简报的 `training.library_root`。CAD 映射中的 `asset_library` 可用绝对路径，或相对于映射文件指定。
- 本仓库用合成场地和原创程序化树冠演示调用，运行 `python examples/create_demo.py demo-output` 即可生成文件。

公开案例索引中的链接指向各来源网站，权利归相应权利人。预设对应的完整彩平 PSD 由原始项目保存。
