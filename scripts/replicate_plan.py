"""Reproduce one colored plan as a layered Photoshop working file."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont, ImageOps
from psd_tools import PSDImage

from inspect_psd import inspect, write_json
from plan_pixel_roles import IDS, ROLES, crown_masks, segment
from select_landscape_style import (
    build_replication_recipe, image_features, load_profiles, match_image_styles, screen_reference_image,
)


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _review(image, classes, path):
    palette = [(255, 255, 255)] + [ImageColor.getrgb(color) for _, color in ROLES.values()]
    mapped = Image.fromarray(np.asarray(palette, dtype=np.uint8)[classes])
    base = Image.new("RGB", image.size, "white")
    base.paste(image, mask=image.getchannel("A"))
    overlay = Image.blend(base, mapped, .76)
    present = [key for key in ROLES if np.any(classes == IDS[key])]
    sheet = Image.new("RGB", (image.width + 236, max(image.height, 32 * len(present) + 32)), "white")
    sheet.paste(overlay)
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 15)
        labels = {key: ROLES[key][0] for key in present}
    except OSError:
        font = ImageFont.load_default(size=15)
        labels = {key: key.replace("_", " ") for key in present}
    for index, key in enumerate(present):
        x, y = image.width + 16, 16 + 32 * index
        draw.rectangle((x, y + 2, x + 16, y + 18), fill=ROLES[key][1])
        draw.text((x + 26, y), labels[key], fill="#222B33", font=font)
    sheet.save(path, compress_level=1)


def _regions(image, classes):
    rgb = np.asarray(image)[:, :, :3]
    counts = np.bincount(classes.ravel(), minlength=len(IDS) + 1)
    rows = []
    for key, index in IDS.items():
        if not counts[index]:
            continue
        mask = classes == index
        pixels = rgb[mask]
        color = np.median(pixels, axis=0).astype(np.uint8)
        rows.append(dict(role=key, name=ROLES[key][0], id=index, evidence="visual_candidate",
                         bbox=Image.fromarray(mask).getbbox(), pixels=int(counts[index]),
                         hex="".join(f"{value:02X}" for value in color)))
    return rows


def _partitions(classes, rows):
    for row in rows:
        mask = classes == row["id"]
        if row["role"] == "tree":
            # Isolated crowns are individually movable. Keep tiny fragments
            # and dense masses together so a textured plan has a bounded stack.
            for index, (slices, component) in enumerate(crown_masks(mask), 1):
                if index > 128:
                    break
                bounds = Image.fromarray(component).getbbox()
                if not bounds:
                    continue
                mask[slices][component] = False
                y, x = slices
                left, top, right, bottom = bounds
                crop = (x.start + left, y.start + top, x.start + right, y.start + bottom)
                yield row, crop, component[top:bottom, left:right], f" {index:03d}"
        bounds = Image.fromarray(mask).getbbox()
        if bounds:
            x, y, right, bottom = bounds
            yield row, bounds, mask[y:bottom, x:right], ""


def _write_layers(image, classes, rows, path):
    # The merged RGB channels in a transparent PSD use a white matte.
    alpha = image.getchannel("A")
    merged = Image.new("RGB", image.size, "white")
    merged.paste(image, mask=alpha)
    merged.putalpha(alpha)
    psd = PSDImage.frompil(merged)
    layers = []
    for row, bounds, mask, suffix in _partitions(classes, rows):
        tile = np.asarray(image.crop(bounds)).copy()
        tile[~mask] = 0
        bitmap = Image.fromarray(tile)
        x, y = bounds[:2]
        layer = psd.create_pixel_layer(bitmap, name=row["role"], top=y, left=x)
        layer.name = row["name"] + suffix
        layers.append(dict(role=row["role"], name=layer.name, bbox=bounds, pixels=int(mask.sum())))
    # Every pixel belongs to exactly one layer. Serialize the prepared merged
    # channels directly to avoid a full float compositor pass over every plane.
    psd._record.layer_and_mask_information.layer_info.layer_count = -len(layers)
    with path.open("wb") as stream:
        psd._record.write(stream)
    del psd, layer, merged
    reopened = PSDImage.open(path)
    restored = Image.new("RGBA", image.size)
    for layer, expected in zip(reopened, layers, strict=True):
        if layer.name != expected["name"] or tuple(layer.bbox) != expected["bbox"] or not layer.is_visible():
            raise ValueError("Photoshop layer structure changed on readback")
        restored.alpha_composite(layer.topil(), dest=layer.bbox[:2])
    difference = ImageChops.difference(restored, image)
    difference.paste((0, 0, 0, 0), mask=alpha.point(lambda a: 0 if a else 255))
    if difference.getbbox(alpha_only=False) or restored.getchannel("A").tobytes() != alpha.tobytes():
        raise ValueError("Layer readback differs from visible source pixels")
    return layers


def _style(preview, rows, output):
    features = image_features(preview)
    screening = screen_reference_image(features)
    profiles = load_profiles(Path(__file__).resolve().parents[1] / "references" / "style-profiles.json")
    matches = match_image_styles(features, profiles)
    style = dict(screening=screening, matches=[{key: row[key] for key in ("id", "name", "score", "matched_cues")}
                                               for row in matches], recipe=None)
    if matches:
        mapping = dict(background="paper_bg", lawn="site_base", groundcover="planting",
                       water="water", paving="paving", warm_paving="warm_paving", accent="accent")
        minimum = sum(row["pixels"] for row in rows) * .005
        colors = {mapping[row["role"]]: row["hex"] for row in rows
                  if row["role"] in mapping and row["pixels"] >= minimum}
        recipe = build_replication_recipe(profiles, [], matches, [], features, screening, brand_colors=colors)
        style["recipe"] = "style-recipe.json"
        write_json(output / style["recipe"], recipe)
    return style


def _source_layers(source, stage, destination):
    report = inspect(source, stage, 0)
    case = Path(report["analysis_dir"])
    index = json.loads(Path(report["asset_index"]).read_text("utf-8"))
    relative = case.relative_to(stage)
    report["analysis_dir"] = str(destination / relative)
    report["asset_index"] = str(destination / relative / "asset-index.json")
    write_json(case / "inventory.json", report)
    visible = [row for row in index["assets"] if row["source_visible"] and row["source_layer_opacity"]]
    summary = dict(inventory=(relative / "inventory.json").as_posix(),
                   assets=(relative / "asset-index.json").as_posix(), issues=len(index["issues"]),
                   visible_asset_roles=dict(Counter(row["role"] for row in visible)),
                   role_evidence=dict(Counter(row["role_basis"] for row in visible)))
    return report, summary, case / "overview.jpg"


def _flat_image(source):
    if source.suffix.lower() in (".psd", ".psb"):
        document = PSDImage.open(source)
        flat = document.topil() if document.has_preview() else document.composite(ignore_preview=True)
        if flat is None:
            raise ValueError("Missing composite. Save a merged Photoshop preview and retry.")
        return flat.convert("RGBA")
    with Image.open(source) as original:
        return ImageOps.exif_transpose(original).convert("RGBA")


def _pixel_map(image, classes):
    visible = np.asarray(image.getchannel("A")) > 0
    if not visible.any():
        raise ValueError("No visible plan pixels")
    mapped = np.array(Image.fromarray(classes).resize(image.size, Image.Resampling.NEAREST))
    mapped[~visible] = 0
    mapped[visible & (mapped == 0)] = IDS["unclassified"]
    return mapped


def _transfer(reference, target, stage):
    from plan_appearance import transfer_appearance

    reference.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    reference.save(stage / "reference.png", compress_level=1)
    source_map = segment(reference)
    source_rows = _regions(reference, source_map)
    style = _style(stage / "reference.png", source_rows, stage)
    if style["screening"]["abstain"]:
        raise ValueError("Reference lacks legible color regions")
    target = Path(target).resolve()
    digest = _digest(target)
    original = _flat_image(target)
    sample = original.copy()
    sample.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    sample.save(stage / "before.png", compress_level=1)
    classes = _pixel_map(original, segment(sample))
    image, measurements = transfer_appearance(reference, source_map, original, classes)
    if _digest(target) != digest:
        raise RuntimeError("Target changed during analysis")
    measurements.update(target_sha256=digest, reference_size=reference.size)
    write_json(stage / "appearance.json", measurements)
    return image, classes, style


def replicate(source, output, target=None):
    started = time.perf_counter()
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError(f"Choose a new output directory: {output}")
    suffix = source.suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".psd", ".psb"):
        raise ValueError("Expected a PNG, JPG, WebP, PSD or PSB plan")
    before = source.stat()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary) / "result"
        stage.mkdir()
        native = False
        source_layers = None
        if suffix in (".psd", ".psb") and target is None:
            inventory, source_layers, overview = _source_layers(source, stage, output)
            digest = inventory["source_sha256"]
            content = [row for row in inventory["layers"] if not row["group"]]
            native = len(inventory["layers"]) > 1 or any(
                row["kind"] != "pixel" or row["mask"] or row["vector_mask"] or row["effects"]
                or row["opacity"] != 255 or not row["effective_visible"] for row in content)
            if native:
                editable = "replica" + suffix
                shutil.copyfile(source, stage / editable)
                if _digest(stage / editable) != digest:
                    raise ValueError("Source Photoshop document changed during replication")
                size = (inventory["width"], inventory["height"])
                image = Image.open(overview).convert("RGBA") if overview.exists() else None
            else:
                image = _flat_image(source)
        else:
            digest = _digest(source)
            image = _flat_image(source)

        layers, rows, style = [], [], None
        mode = "native_copy" if native else "pixel_layers"
        if image is not None:
            if target is not None:
                image, classes, style = _transfer(image, target, stage)
                mode = "style_transfer"
            sample = image.copy()
            sample.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            sample.save(stage / "preview.png", compress_level=1)
            if target is None:
                classes = segment(sample)
                if not native:
                    classes = _pixel_map(image, classes)
            if not native:
                size = image.size
                rows = _regions(image, classes)
                editable = "replica.psb" if max(size) > 30000 else "replica.psd"
                layers = _write_layers(image, classes, rows, stage / editable)
            else:
                rows = _regions(sample, classes)
            class_map = Image.fromarray(classes)
            class_map.save(stage / "roles.png", compress_level=1)
            _review(sample, np.asarray(class_map.resize(sample.size, Image.Resampling.NEAREST)), stage / "review.png")
            if style is None:
                style = _style(stage / "preview.png", rows, stage)
        after = source.stat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise RuntimeError("Source changed during analysis")
        result = dict(status="ok", mode=mode,
                      output=str(output), editable=editable, size_px=size, source_sha256=digest,
                      verification="sha256_identical" if native else "visible_rgba_exact",
                      layer_count=len(inventory["layers"]) if native else len(layers),
                      source_layers=source_layers, style=style, role_map_size=class_map.size if rows else None,
                      visual_roles=[row["role"] for row in rows],
                      review="review.png" if rows else None, elapsed_seconds=round(time.perf_counter() - started, 3))
        if target is not None:
            result.update(appearance="appearance.json", verification="rendered_rgba_exact")
        write_json(stage / "recognition.json", dict(result, regions=rows, layers=layers))
        stage.rename(output)
    return result
