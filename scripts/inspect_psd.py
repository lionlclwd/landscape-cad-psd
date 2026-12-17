"""Inventory PSD/PSB source files without changing them; keep saved composites as evidence."""
from __future__ import annotations

import argparse
import collections
import gc
import hashlib
import json
import re
from tempfile import NamedTemporaryFile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from psd_tools import PSDImage

from _io_utils import configure_utf8_stdio
from activity_palettes import play_surface
from landscape_elements import ELEMENTS, element_hint


SCHEMA_VERSION = 7
ASSET_ROLES = {
    "shadow": r"阴影|投影|shadow",
    "linework": r"\b(?:base |all )?lines?\b|线框|轮廓线",
    "fountain": r"喷泉|喷雾|涌泉|\b(?:spray|fountain)\b",
    "tree_pit": r"树池|树穴|tree pit|tree grate",
    "building": r"建筑|屋面|屋顶|楼栋|房屋|building|roof",
    "structure": r"亭子|凉亭|构筑物|雨棚|shelter|pavilion",
    "parking": r"停车|车位|parking",
    "court": r"球场|运动场|篮球|网球|羽毛球|court",
    "playground": r"儿童活动|儿童游乐|playground",
    "path": r"园路|车道|人行道|道路|步道|绿道|跑道|栈道|\b(?:road|path|walkway|track|boardwalk)s?\b",
    "tree": r"乔木|树冠|冠幅|树|银杏|香樟|桂花|\btrees?\b|\bcrowns?\b|canopy",
    "groundcover": r"灌木|地被|花境|植被|竹|shrub|groundcover|planting|foliage|bamboo",
    "lawn": r"草坪|草地|草纹|lawn|grass|turf",
    "water": r"水面|水体|水纹|池底|水池|泳池|湖面|河道|溪流|water|pond|lake|pool|river",
    "paving": r"铺装|铺地|石材|地砖|pav(e|ing)|stone|concrete",
    "furniture": r"座椅|雕塑|人物|车辆|灯具|构架|bench|furniture|vehicle|sculpture|people",
    "texture": r"材质|纹理|肌理|贴图|texture|pattern",
}


def layer_role(record):
    if record.get("element_hint"):
        return record["element_hint"], "layer_name"
    for depth, name in enumerate(reversed(record["path"])):
        text = name.replace("_", " ").replace("-", " ")
        if NON_ASSET.search(text):
            break
        if surface := play_surface(text):
            return surface, "parent_group" if depth else "layer_name"
        roles = [key for key, pattern in ASSET_ROLES.items() if re.search(pattern, text, re.I)]
        if roles:
            if len(roles) > 1 and roles[0] not in ("shadow", "tree_pit", "path", "parking"):
                roles = [role for role in roles if role != "texture"]
                if len(roles) != 1:
                    break
            return roles[0], "parent_group" if depth else "layer_name"
    return None, "unclassified"


NON_ASSET = re.compile(
    r"总平|合成|效果图|意向图|参考图|线稿|标注|图例|标题|图框|底图|背景|边界|"
    r"\b(?:cad|linework|label|legend|annotation|composite|background|reference)\b", re.I
)


def write_json(path, data):
    path = Path(path)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as temporary:
            temp_path = Path(temporary.name)
            json.dump(data, temporary, ensure_ascii=False, indent=2)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def simple(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, bytes):
        return value.decode("ascii", errors="replace")
    if isinstance(value, (tuple, list)):
        return [simple(item) for item in value]
    if isinstance(value, dict):
        return {str(key): simple(item) for key, item in value.items()}
    return str(value)


def layer_record(layer, index, parent_path):
    record = {
        "index": index,
        "layer_id": layer.layer_id,
        "name": layer.name,
        "path": parent_path + [layer.name],
        "kind": layer.kind,
        "group": layer.is_group(),
        "visible": layer.visible,
        "effective_visible": layer.is_visible(),
        "opacity": layer.opacity,
        "blend_mode": simple(layer.blend_mode),
        "bbox": list(layer.bbox),
        "clipping": bool(layer.clipping),
        "mask": layer.has_mask(),
        "vector_mask": layer.has_vector_mask(),
        "effects": [],
    }
    if layer.has_mask():
        mask = layer.mask
        record["mask_details"] = {
            key: simple(getattr(mask, key, None))
            for key in ("bbox", "background_color", "disabled", "parameters")
        }
    if layer.has_vector_mask():
        record["vector_paths"] = []
        for path in layer.vector_mask.paths:
            knots = []
            for knot in path:
                knots.append({key: simple(getattr(knot, key, None)) for key in ("anchor", "preceding", "leaving")})
            record["vector_paths"].append({"closed": path.is_closed(), "knots": knots})
    try:
        for effect in layer.effects:
            values = {"type": type(effect).__name__}
            for key in ("enabled", "opacity", "blend_mode", "angle", "distance", "size", "spread", "use_global_light", "color", "scale", "aligned", "linked", "pattern", "phase"):
                if hasattr(effect, key):
                    values[key] = simple(getattr(effect, key))
            record["effects"].append(values)
    except (AttributeError, ValueError, KeyError) as error:
        record["effects_read_error"] = type(error).__name__
    if layer.kind == "type":
        record["text"] = layer.text
    if layer.kind in ('pixel', 'smartobject', 'shape', 'group') and not NON_ASSET.search(layer.name):
        hint = element_hint(layer.name)
        if hint and hint[0] in ELEMENTS:
            record['element_hint'] = hint[0]
    if layer.kind == "smartobject":
        smart = layer.smart_object
        record["smart_object"] = {key: simple(getattr(smart, key, None)) for key in ("kind", "filename", "filetype", "unique_id", "filesize")}
    return record


def export_assets(all_layers, case_dir, digest, document_size):
    directory = case_dir / "assets"
    directory.mkdir(exist_ok=True)
    assets, issues = [], []
    for layer, record in all_layers:
        if record["kind"] not in ("pixel", "smartobject", "shape") or record["clipping"]:
            continue
        if NON_ASSET.search(record["name"]):
            continue
        role, basis = layer_role(record)
        bbox = record["bbox"]
        width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if width <= 0 or height <= 0:
            continue
        if width * height > 90_000_000:
            issues.append({"layer_index": record["index"], "reason": "layer exceeds 90 million pixels"})
            continue
        masked = record["mask"] or record["vector_mask"] or record["kind"] == "shape"
        try:
            bitmap = (layer.composite(viewport=tuple(bbox), layer_filter=lambda child: child is layer)
                      if masked else layer.topil())
            if bitmap is None:
                raise ValueError("layer has no decoded image")
            with bitmap, bitmap.convert("RGBA") as rgba:
                alpha_min, alpha_max = rgba.getchannel("A").getextrema()
                if alpha_max == 0:
                    continue
                if role is None and alpha_min == 255 and width >= document_size[0] and height >= document_size[1]:
                    continue
                if rgba.size != (width, height):
                    raise ValueError("decoded image does not match the layer bounds")
                fraction = None
                if role is None:
                    from plan_pixel_roles import pixel_role
                    role, fraction = pixel_role(rgba)
                    if role:
                        basis = "pixel_candidate"
                    elif alpha_min == 255:
                        continue
                filename = f'{record["index"]:05d}.png'
                path = directory / filename
                temp_path = None
                try:
                    with NamedTemporaryFile(dir=directory, delete=False) as temporary:
                        temp_path = Path(temporary.name)
                        rgba.save(temporary, format="PNG", compress_level=1)
                    with temp_path.open("rb") as stream:
                        png_hash = hashlib.file_digest(stream, "sha256").hexdigest()
                    temp_path.replace(path)
                finally:
                    if temp_path is not None:
                        temp_path.unlink(missing_ok=True)
        except (ValueError, OSError, RuntimeError, NotImplementedError) as error:
            issues.append({"layer_index": record["index"], "reason": str(error)[:200]})
            continue
        assets.append({
            "asset_id": f'PSD-{digest[:16]}-{record["index"]:05d}',
            "file": f"assets/{filename}", "png_sha256": png_hash,
            "source_sha256": digest, "layer_index": record["index"], "layer_id": record["layer_id"],
            "layer_path": record["path"], "role": role or "unclassified",
            "role_basis": basis, "pixel_role_fraction": fraction,
            "pixel_bbox": bbox, "size_px": [width, height], "anchor_px": [width / 2, height / 2],
            "alpha": alpha_min < 255, "source_layer_opacity": record["opacity"],
            "layer_opacity_baked": masked,
            "source_blend_mode": record["blend_mode"], "source_visible": record["effective_visible"],
            "render_mode": "isolated_composite" if masked else "stored_pixels",
            "requires_native_review": bool(basis != "layer_name" or masked or record["effects"] or record.get("effects_read_error")),
            "usage_scope": "project",
        })
    return {"assets": assets, "issues": issues}


def inspect(source: Path, output: Path, thumbnail_limit: int, *, visual_reference=False):
    before = source.stat()
    with source.open("rb") as source_stream:
        digest = hashlib.file_digest(source_stream, "sha256").hexdigest()
    suffix = "--visual" if visual_reference else ""
    case_dir = output / (source.stem + "--" + digest[:10] + suffix)
    case_dir.mkdir(parents=True, exist_ok=True)
    existing = case_dir / "inventory.json"
    if existing.exists():
        try:
            cached = json.loads(existing.read_text(encoding="utf-8"))
            if (cached.get("schema_version") == SCHEMA_VERSION and cached.get("source_sha256") == digest
                    and cached.get("source") == str(source.resolve()) and cached.get("complete")
                    and cached.get("thumbnail_limit", 0) >= thumbnail_limit):
                if visual_reference:
                    return cached
                index = json.loads((case_dir / "asset-index.json").read_text(encoding="utf-8"))
                if (index["source_sha256"] == digest and not index["issues"]
                        and all((case_dir / asset["file"]).is_file() for asset in index["assets"])):
                    return cached
        except (OSError, ValueError, KeyError):
            pass
    psd = PSDImage.open(source)
    report = {
        "schema_version": SCHEMA_VERSION, "source": str(source.resolve()), "source_sha256": digest,
        "bytes": before.st_size, "width": psd.width, "height": psd.height,
        "depth": psd.depth, "color_mode": psd.color_mode.name,
        "channels": psd.channels, "analysis_dir": str(case_dir.resolve()),
        "preview_source": "saved Photoshop merged composite",
        "thumbnail_source": "individual stored pixels, without group blending or layer effects",
        "thumbnail_limit": thumbnail_limit, "layers": [], "warnings": [],
    }
    resources = {}
    for key, value in psd.image_resources.items():
        key_name = getattr(key, "name", str(key))
        if any(term in key_name.upper() for term in ("RESOLUTION", "GLOBAL_ANGLE", "GLOBAL_ALTITUDE", "VERSION_INFO")):
            if key_name == "RESOLUTION_INFO":
                resources[key_name] = {key: getattr(value.data, key) for key in ("horizontal", "horizontal_unit", "width_unit", "vertical", "vertical_unit", "height_unit")}
                resources[key_name]["horizontal_value"] = value.data.horizontal / 65536
                resources[key_name]["vertical_value"] = value.data.vertical / 65536
            elif key_name == "VERSION_INFO":
                resources[key_name] = {key: simple(getattr(value.data, key)) for key in ("version", "has_composite", "writer", "reader", "file_version")}
            else:
                resources[key_name] = simple(value.data)
    report["resources"] = resources
    all_layers = []

    def visit(container, parents):
        for layer in container:
            index = len(report["layers"])
            record = layer_record(layer, index, parents)
            report["layers"].append(record)
            all_layers.append((layer, record))
            if layer.is_group():
                visit(layer, parents + [layer.name])

    visit(psd, [])
    composite = psd.topil()
    if composite is None and visual_reference and psd.width * psd.height <= 90_000_000:
        try:
            composite = psd.composite(ignore_preview=True)
            report["preview_source"] = "isolated file composite rendered by psd-tools"
        except (ValueError, OSError, RuntimeError, NotImplementedError) as error:
            report["warnings"].append(f"Composite preview unavailable: {str(error)[:200]}")
    if composite is None:
        report["warnings"].append("No saved composite. Native Photoshop rendering is required.")
    else:
        if "A" in composite.getbands():
            background = Image.new("RGB", composite.size, "white")
            background.paste(composite, mask=composite.getchannel("A"))
            composite.close()
            composite = background
        else:
            composite = composite.convert("RGB")
        composite.save(case_dir / "composite.jpg", quality=94)
        composite.thumbnail((1800, 1400))
        composite.save(case_dir / "overview.jpg", quality=92)
        quantized = composite.quantize(colors=12)
        palette = quantized.getpalette()
        total = composite.width * composite.height
        report["composite_palette"] = [
            {"rgb": palette[idx * 3:idx * 3 + 3], "pixel_fraction": round(count / total, 5)}
            for count, idx in sorted(quantized.getcolors(), reverse=True)
        ]
        quantized.close()
        composite.close()

    thumb_dir = case_dir / "layers"
    thumb_dir.mkdir(exist_ok=True)
    thumbs = []
    # Sample semantic names first; always keep the full metadata inventory.
    ranked = [] if visual_reference else sorted(all_layers, key=lambda pair: (not bool(re.search(r"树|乔|灌|花|草|水|铺|路|建筑|阴影|停车|tree|water|road|building", pair[0].name, re.I)), pair[1]["index"]))
    for layer, record in ranked:
        if len(thumbs) >= thumbnail_limit:
            break
        if layer.is_group() or layer.kind not in ("pixel", "smartobject", "type"):
            continue
        width, height = layer.width, layer.height
        if width <= 0 or height <= 0 or width * height > 90_000_000:
            continue
        try:
            bitmap = layer.topil()
            if bitmap is None:
                continue
            bitmap.thumbnail((360, 260))
            filename = f'{record["index"]:05d}.png'
            bitmap.save(thumb_dir / filename)
            record["raw_thumbnail"] = "layers/" + filename
            thumbs.append((bitmap.copy(), record))
            bitmap.close()
        except (ValueError, OSError, NotImplementedError) as error:
            record["thumbnail_error"] = str(error)[:200]
    if thumbs:
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 14)
        except OSError:
            font = ImageFont.load_default(size=14)
    for page_start in range(0, len(thumbs), 24):
        page = thumbs[page_start:page_start + 24]
        sheet = Image.new("RGB", (1600, ((len(page) + 3) // 4) * 320), "#ededed")
        draw = ImageDraw.Draw(sheet)
        for offset, (bitmap, record) in enumerate(page):
            x, y = (offset % 4) * 400, (offset // 4) * 320
            draw.rectangle((x + 10, y + 8, x + 390, y + 278), fill="#ffffff")
            sheet.paste(bitmap, (x + 20, y + 15), bitmap if "A" in bitmap.getbands() else None)
            draw.text((x + 12, y + 282), f'{record["index"]:05d} {record["name"][:23]}', font=font, fill="black")
            draw.text((x + 12, y + 302), f'{record["kind"]} / opacity {record["opacity"]} / {record["blend_mode"]}', font=font, fill="black")
        sheet.save(case_dir / f"layer-sheet-{page_start // 24 + 1:02d}.jpg", quality=90)
        sheet.close()
    for bitmap, _ in thumbs:
        bitmap.close()
    report["asset_index"] = None
    if not visual_reference:
        index = export_assets(all_layers, case_dir, digest, (psd.width, psd.height))
        index.update(schema_version=1, source=report["source"], source_sha256=digest)
        report["asset_index"] = str((case_dir / "asset-index.json").resolve())
        report["asset_count"] = len(index["assets"])
        report["asset_issue_count"] = len(index["issues"])
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError("Source changed during inventory; rerun after copying has finished.")
    if not visual_reference:
        write_json(case_dir / "asset-index.json", index)
    report["counts"] = {
        "layers_including_groups": len(report["layers"]),
        "kinds": dict(collections.Counter(item["kind"] for item in report["layers"])),
        "masks": sum(item["mask"] for item in report["layers"]),
        "vector_masks": sum(item["vector_mask"] for item in report["layers"]),
        "effects": sum(bool(item["effects"]) for item in report["layers"]),
    }
    report["complete"] = True
    write_json(existing, report)
    lines = [f"# {source.name}", "", f"{psd.width} × {psd.height} px | {psd.color_mode.name} | {psd.depth} bit", "", "图层按源文件读取顺序记录。缩略图为单图层存储像素，完整显示效果见 composite.jpg。", ""]
    for item in report["layers"]:
        indent = "  " * (len(item["path"]) - 1)
        lines.append(f'{indent}- [{item["index"]:05d}] {item["name"]} · {item["kind"]} · {item["blend_mode"]} · {item["opacity"]}/255 · visible={item["effective_visible"]} · mask={item["mask"]} · vector={item["vector_mask"]}')
    (case_dir / "layers.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    del psd, all_layers
    gc.collect()
    return report


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--thumbnails", type=int, default=48)
    parser.add_argument("--visual-reference", action="store_true", help="Inspect a visual reference without exporting any layer images")
    args = parser.parse_args()
    if args.thumbnails < 0:
        parser.error("--thumbnails must be non-negative")
    if not args.source.exists():
        parser.error(f"source does not exist: {args.source}")
    args.output.mkdir(parents=True, exist_ok=True)
    sources = [args.source] if args.source.is_file() else sorted((p for p in args.source.rglob("*") if p.suffix.lower() in (".psd", ".psb")), key=lambda p: p.stat().st_size)
    summaries = []
    failures = []
    for source in sources:
        try:
            report = inspect(source, args.output, 0 if args.visual_reference else args.thumbnails,
                             visual_reference=args.visual_reference)
            summaries.append({key: report.get(key) for key in (
                "source", "source_sha256", "width", "height", "analysis_dir", "counts", "asset_index",
                "asset_count", "asset_issue_count",
            )})
        except Exception as error:
            failures.append({"source": str(source), "type": type(error).__name__, "error": str(error)[:500]})
            print(json.dumps(failures[-1], ensure_ascii=False), flush=True)
    result = {"cases": summaries, "failures": failures}
    write_json(args.output / ("visual-catalog.json" if args.visual_reference else "catalog.json"), result)
    if failures:
        raise SystemExit(1)
    if len(summaries) == 1:
        result.update(done=summaries[0]["source"], output=summaries[0]["analysis_dir"], counts=summaries[0]["counts"])
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
