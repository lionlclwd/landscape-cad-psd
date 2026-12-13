"""Prepare an A3 presentation from a reviewed plan job, with original assets."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from _io_utils import configure_utf8_stdio


PALETTE = {
    "site": "EEEDE4", "zones": "D9E3D1", "planting": "A9BE91",
    "landscape": "B6C4BE", "paving": "D1D3CE", "碎沙": "DFCCA7",
    "_USER": "CAD0CC", "300X600": "C3CCC9", "DOTS": "D4D0C2",
    "卵石砌体": "BEB7A3", "CROSS": "A9BE91", "ANSI31": "B6C4BE",
}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canopy(seed):
    """Draw new leaves and branches using seeded geometry, without source artwork."""
    rng = np.random.default_rng(seed)
    size = 256
    im = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(im)
    center = np.array([128.0, 128.0])
    angles = np.linspace(0, math.tau, 96, endpoint=False)
    phase = rng.uniform(0, math.tau, 4)
    radius = (106 + 6 * np.sin(angles * 7 + phase[0])
              + 5 * np.sin(angles * 11 + phase[1])
              + 3 * np.sin(angles * 19 + phase[2]))
    outline = [tuple(center + r * np.array([math.cos(a), math.sin(a)]))
               for a, r in zip(angles, radius)]
    draw.polygon(outline, fill=(66, 91, 58, 255))
    for branch in range(9):
        angle = phase[3] + branch * math.tau / 9
        end = center + rng.uniform(60, 95) * np.array([math.cos(angle), math.sin(angle)])
        draw.line([tuple(center), tuple(end)], fill=(98, 105, 62, 90), width=3)
    foliage = Image.new("RGBA", im.size)
    leaves = ImageDraw.Draw(foliage)
    for _ in range(1450):
        x, y = rng.uniform(12, 244, 2)
        if ((x-128)/109)**2 + ((y-128)/109)**2 > 1:
            continue
        light = (128-x + 128-y) / 255
        value = rng.normal(0, 9) + light * 22
        variant = seed % 4
        color = (int(np.clip(101 + variant*4 + value, 45, 188)),
                 int(np.clip(126 + variant*2 + value, 55, 194)),
                 int(np.clip(75 + value, 35, 150)), 225)
        rx, ry = rng.uniform(2.2, 7.8, 2)
        leaves.ellipse((x-rx, y-ry, x+rx, y+ry), fill=color)
    foliage.putalpha(ImageChops.multiply(foliage.getchannel("A"), im.getchannel("A")))
    im.alpha_composite(foliage)
    return im.filter(ImageFilter.GaussianBlur(0.45))


def polygon_mask(objects, size):
    mask = Image.new("L", size)
    for obj in objects:
        part = Image.new("1", size)
        for ring in obj["loops"]:
            current = Image.new("1", size)
            ImageDraw.Draw(current).polygon([tuple(p) for p in ring], fill=1)
            part = ImageChops.logical_xor(part, current)
        mask = ImageChops.lighter(mask, part.convert("L"))
    return mask


def make_trees(source):
    masters = {str(i): canopy(6010+i) for i in range(12)}
    return {"canopy-"+i: image for i, image in masters.items()}


def make_grain(source):
    size = tuple(source["size"])
    mask = polygon_mask([o for o in source["objects"] if o["group"] == "paving"], size)
    rng = np.random.default_rng(20261210)
    noise = rng.normal(0, 1, (size[1], size[0]))
    pixels = np.zeros((size[1], size[0], 4), dtype=np.uint8)
    pixels[:, :, :3] = np.where(noise[:, :, None] > 0, 255, 53)
    pixels[:, :, 3] = np.clip(np.abs(noise)*12, 0, 38).astype(np.uint8)
    pixels[:, :, 3] = (pixels[:, :, 3].astype(np.uint16)*np.asarray(mask)//255).astype(np.uint8)
    return {"paving-grain": Image.fromarray(pixels)}


def make_relief(source):
    size = tuple(source["size"])
    mask = polygon_mask([o for o in source["objects"] if o["group"] == "paving"], size)
    inside = mask.filter(ImageFilter.MinFilter(3))
    edge = ImageChops.subtract(mask, inside)
    shadow = Image.new("RGBA", size, (77, 86, 71, 0))
    shadow.putalpha(edge.point(lambda p: p*38//255))
    return {"paving-edge": shadow}


def make_shadows(source):
    im = Image.new("RGBA", tuple(source["size"]))
    drawing = ImageDraw.Draw(im)
    for tree in source["trees"]:
        x, y = tree["center"]
        r = tree["r"]
        dx, dy = r*0.24, r*0.34
        drawing.ellipse((x-r+dx, y-r+dy, x+r+dx, y+r+dy), fill=(56, 70, 54, 54))
    return {"canopy-shadows": im.filter(ImageFilter.GaussianBlur(4))}


def prepare(source_path, output, benchmark):
    started = time.perf_counter()
    source = json.loads(source_path.read_text(encoding="utf-8"))
    if output.exists() and (output / "presentation-job.json").exists():
        raise FileExistsError("Use a new output directory.")
    if source["units"] != "m" or source["cad_to_pixel"][0][0] != 8:
        raise ValueError("This presentation setup expects the reviewed 8 px/m job.")
    handles = [o["handle"] for o in source["objects"]] + [t["handle"] for t in source["trees"]]
    if len(handles) != len(set(handles)):
        raise ValueError("Duplicate source object handles.")
    for plate in source["plates"][:2]:
        if not Path(plate["png"]).is_file():
            raise FileNotFoundError(plate["png"])
    output.mkdir(parents=True, exist_ok=True)
    asset_dir = output / "assets"
    asset_dir.mkdir(exist_ok=True)
    tasks = {"original_canopies": make_trees, "paving_grain": make_grain,
             "paving_relief": make_relief, "tree_shadows": make_shadows}

    def timed(name):
        t = time.perf_counter()
        assets = tasks[name](source)
        return assets, round(time.perf_counter()-t, 4)

    sequential_seconds = None
    serial_hashes = {}
    if benchmark:
        t = time.perf_counter()
        for name in tasks:
            images, _ = timed(name)
            serial_hashes.update({key: hashlib.sha256(im.tobytes()).hexdigest()
                                  for key, im in images.items()})
            for image in images.values():
                image.close()
        sequential_seconds = time.perf_counter()-t
    t = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(zip(tasks, pool.map(timed, tasks)))
    parallel_seconds = time.perf_counter()-t
    assets, times = {}, {}
    for task, (images, seconds) in results.items():
        times[task] = seconds
        for key, image in images.items():
            if benchmark and hashlib.sha256(image.tobytes()).hexdigest() != serial_hashes[key]:
                raise ValueError("Parallel task differs from serial result: "+key)
            path = asset_dir / (key+".png")
            image.save(path)
            assets[key] = {"file": str(path.resolve()), "sha256": digest(path)}
            image.close()
    scale, offset = 1.25, [78.125, 420.0]

    def position(p):
        return [p[0]*scale+offset[0], p[1]*scale+offset[1]]

    objects = []
    for obj in source["objects"]:
        item = dict(obj)
        item["loops"] = [[position(p) for p in ring] for ring in obj["loops"]]
        item["color"] = PALETTE.get(obj.get("pattern"), PALETTE[obj["group"]])
        objects.append(item)
    trees = []
    tree_sizes = {}
    for tree in source["trees"]:
        item = dict(tree)
        item["center"] = position(tree["center"])
        item["r"] = tree["r"]*scale
        variant = int(tree["handle"], 16) % 12
        side = round(2*item["r"])
        key = (variant, side)
        if key not in tree_sizes:
            image = Image.open(assets["canopy-"+str(variant)]["file"])
            image = image.resize((side, side), Image.Resampling.LANCZOS)
            name = f"tree-{variant:02d}-{side}.png"
            path = asset_dir / name
            image.save(path)
            tree_sizes[key] = str(path.resolve())
        item.update(png=tree_sizes[key], side=side,
                    left=item["center"][0]-side/2, top=item["center"][1]-side/2,
                    asset_origin="original seeded procedural canopy")
        trees.append(item)
    plates = []
    for index, plate in enumerate(source["plates"][:2]):
        original = Image.open(plate["png"]).convert("RGBA")
        image = original.resize(tuple(round(v*scale) for v in original.size), Image.Resampling.LANCZOS)
        path = asset_dir / ("survey.png" if index == 0 else "design.png")
        image.save(path)
        plates.append({"png": str(path.resolve()), "left": position([plate["left"], plate["top"]])[0],
                       "top": position([plate["left"], plate["top"]])[1],
                       "group": "context" if index == 0 else "lines",
                       "name": "测绘参照线" if index == 0 else "CAD 设计线"})
    for key, group, name in [("paving-grain", "texture", "铺装颗粒 · 原创"),
                             ("paving-edge", "texture", "铺装边缘 · 表现效果"),
                             ("canopy-shadows", "shadows", "树冠投影 · 表现效果")]:
        image = Image.open(assets[key]["file"])
        image = image.resize(tuple(round(v*scale) for v in image.size), Image.Resampling.LANCZOS)
        path = asset_dir / (key+"-placed.png")
        image.save(path)
        plates.append({"png": str(path.resolve()), "left": offset[0], "top": offset[1],
                       "group": group, "name": name})
    controls = [dict(c, pixels=[position(p) for p in c["pixels"]])
                for c in source["dimension_checks"]]
    transform = [[10, 0, source["cad_to_pixel"][0][2]*scale+offset[0]],
                 [0, -10, source["cad_to_pixel"][1][2]*scale+offset[1]]]
    job = {"size": [4200, 2970], "dpi": 254, "profile": "sRGB IEC61966-2.1",
           "paper_mm": [420, 297], "print_scale": 1000, "pixels_per_metre": 10,
           "source_job": str(source_path.resolve()), "source_job_sha256": digest(source_path),
           "source_dwg_sha256": source["source_dwg_sha256"], "source_dxf_sha256": source["source_dxf_sha256"],
           "source_to_sheet": {"scale": scale, "translation_px": offset}, "cad_to_pixel": transform,
           "objects": objects, "trees": trees, "plates": plates, "dimension_checks": controls,
           "groups": {"context": "测绘底图", "site": "场地底色", "paving": "铺装 · 原生矢量",
                      "landscape": "景观设施 · 原生矢量", "planting": "种植区域 · 原生矢量",
                      "zones": "分区框 · 核查用", "texture": "铺装质感", "lines": "CAD 设计线",
                      "shadows": "投影 · 表现效果", "trees": "乔木示意 · 单株可编辑", "layout": "版面与图例"},
           "output": str((output/"景观总平面-A3.psd").resolve()),
           "before_png": str((output/"保存前.png").resolve()),
           "preview": str((output/"景观总平面-A3.png").resolve()),
           "native_report": str((output/"native-structure.json").resolve()),
           "constraints": ["大范围底色为中性场地表现", "9个分区框保持隐藏", "乔木冠幅沿用CAD符号直径",
                           "树种、苗木规格和工程树高待项目清单", "投影为图面效果", "指北针方向待原设计确认"],
           "asset_rights": {"canopies": "new procedural artwork created for this output",
                            "textures": "new seeded procedural grain", "cad": "user supplied project geometry"}}
    (output/"presentation-job.json").write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    performance = {"serial_prepare_seconds": sequential_seconds, "parallel_prepare_seconds": parallel_seconds,
                   "parallel_workers": 4, "task_seconds": times,
                   "serial_parallel_asset_bytes_equal": bool(benchmark),
                   "prepare_total_with_benchmark_seconds": time.perf_counter()-started,
                   "scope": "Four independent asset preparations, same seeded input and full image bytes"}
    (output/"prepare-performance.json").write_text(json.dumps(performance, indent=2), encoding="utf-8")
    print(json.dumps({"job": str(output/"presentation-job.json"), "objects": len(objects),
                      "trees": len(trees), "performance": performance}, ensure_ascii=False))


if __name__ == "__main__":
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_job", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--benchmark", action="store_true")
    args = parser.parse_args()
    prepare(args.source_job, args.output, args.benchmark)
