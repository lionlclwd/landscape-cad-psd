# 自定义景观彩平预设

将 [预设模板](../templates/custom-style-preset.json) 复制到项目目录。设置自己的 `id` 和 `name`，从 [选样图册](style-gallery.md) 取一个内置 ID 填入 `base_style`。每份 JSON 可在多个项目中复用。

- `palette` 可包含 `paper_bg` 纸底、`site_base` 草坪、`planting` 种植、`paving` 铺装、`warm_paving` 暖色铺装、`water` 水面、`accent` 强调色。用 HEX 色值。
- `shadow.opacity` 取 0–1，`shadow.blur_px` 取 0–40 像素。仅覆盖显式填写的原生投影参数。对只有像素的预设，显式指定投影时启用独立的树冠投影组。
- `linework_scale` 取 0.4–2.5，用于调整出图简报内的线宽。
- 省略的表现参数沿用基础预设。基础预设提供树冠、纹理、指北针与素材来源。

```bash
python scripts/landscape_cli.py validate-preset ./campus-sage.json
python scripts/landscape_cli.py render --style-recipe ./campus-sage.json --source-job ./plan-job.json --dxf ./site.dxf --brief ./brief.json --work ./work-campus --delivery ./delivery-campus
```

MCP 可调用 `landscape_validate_preset`，传入 JSON 的 `file`。通过后在 `landscape_render_board` 的 `style_recipe` 传入同一路径。仅选择内置预设时用 `style`。出图登记记录自定义 ID、基础风格和已校验的参数。原生 PSD 的环境与项目素材要求见 [双向制作流程](cad-psd-workflow.md)。
