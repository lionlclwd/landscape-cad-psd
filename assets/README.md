# 素材与数据

本目录随仓库提供样式索引、取样色值和校核规则。取样色值可离线用于风格查询。原板忠实渲染需要使用者提供具备相应使用权的纹理、树冠及源文件，并按项目清单登记哈希。

- `style-previews/` 提供 13 张按公开预设绘制的原创合成公园配图，采用仓库的 MIT 许可。生成脚本为 `scripts/build_style_gallery.py`。[选样图册](../references/style-gallery.md)
- `plan-library/catalog.json` 和 `plan-library/cases/index.json` 给出可选原板库的文件位置、图层归属和指纹。
- `stone-materials/` 包含来自 ambientCG 和 Poly Haven 的 20 张 CC0-1.0 石材贴图。每张对应的来源、授权页和哈希保存在 `catalog.json`。使用另一个已核石材目录时可设置 `LANDSCAPE_STONE_CATALOG`。
- `assets/shimao-yuntu.zip` 和 `assets/huachuan-09/symbols-and-fills.dxf` 是专用施工图样式预设的外部资源位置。请使用经授权的原版，并通过脚本的指纹校验。
- `training.library_root` 相对于出图简报所在目录解析。指定工作目录下应有项目素材索引和相应源文件。CAD 映射中的 `asset_library` 可用绝对路径，或者相对于映射文件指定。
- 本仓库用合成场地和原创程序化树冠演示调用，运行 `python examples/create_demo.py demo-output` 即可生成文件。

仓库原创源码与文档采用 [MIT](../LICENSE)。公开案例索引中的链接指向各来源网站，权利归相应权利人。商业项目的私有底图、第三方原板、贴图、项目图册及本地日志不随仓库分发。
