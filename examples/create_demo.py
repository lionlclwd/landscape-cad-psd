"""Generate an original synthetic park, a reviewed raster job, and a mapped CAD job."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import ezdxf
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from reverse_colored_plan import create_template


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new output directory")
    root = parser.parse_args().output.resolve()
    root.mkdir(parents=True)

    width, height = 320, 216
    lawn = [(20, 20), (300, 20), (300, 196), (20, 196)]
    paving = [(28, 108), (292, 108), (292, 132), (28, 132)]
    trees = [(78, 74), (160, 65), (245, 75)]
    radius = 13
    image = Image.new("RGB", (width, height), "#F6F3EA")
    draw = ImageDraw.Draw(image)
    draw.polygon(lawn, fill="#B6C996", outline="#727F62", width=2)
    draw.polygon(paving, fill="#E1CEB9", outline="#9D8A75", width=2)
    for x, y in trees:
        draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill="#557A4D", outline="#3D5A39", width=2)
    raster = root / "plan.png"
    image.save(raster)

    raster_job = root / "raster-job.json"
    registration = create_template(raster, raster_job)
    registration["schema_version"] = "1.0"
    registration.pop("recognition")
    reviewed = {
        "status": "accepted",
        "confidence": 1.0,
        "evidence": "Known geometry of this generated park.",
        "review": {"source_pixels_checked": True, "reviewer_role": "fixture author",
                   "reviewed_at": "2026-12-13T00:00:00Z"},
    }
    registration["objects"] = [
        dict(reviewed, id="P01", **{"class": "paving"}, loops_px=[paving]),
        *(dict(reviewed, id=f"T{index:02}", **{"class": "tree"}, center_px=center)
          for index, center in enumerate(trees, 1)),
    ]
    write_json(raster_job, registration)

    drawing = ezdxf.new("R2013", units=6)
    model = drawing.modelspace()
    for layer in ("SITE", "PAVING", "TREE", "PATH-EDGE", "CONTEXT"):
        drawing.layers.new(layer)

    def world(points):
        return [(x / 4, (height - y) / 4) for x, y in points]

    frame = model.add_lwpolyline(world(lawn), close=True, dxfattribs={"layer": "SITE"})
    paved_area = model.add_hatch(dxfattribs={"layer": "PAVING"})
    paved_area.paths.add_polyline_path(world(paving), is_closed=True)
    model.add_line((7, 24), (73, 24), dxfattribs={"layer": "PATH-EDGE"})
    model.add_line((5, 49), (75, 49), dxfattribs={"layer": "CONTEXT"})
    for center in world(trees):
        model.add_circle(center, radius / 4, dxfattribs={"layer": "TREE"})
    note = model.add_mtext("Units: meters")
    dimension = model.add_linear_dim(base=(5, 2), p1=(5, 5), p2=(75, 5), angle=0)
    dimension.render()
    dimension.dimension.dxf.actual_measurement = 70.0
    dxf = root / "site.dxf"
    drawing.saveas(dxf)
    assets = root / "plant-assets"
    assets.mkdir()
    crown = Image.new("RGBA", (96, 96))
    painter = ImageDraw.Draw(crown)
    painter.ellipse((8, 8, 87, 87), fill="#557A4D", outline="#3D5A39", width=3)
    for box in ((23, 16, 54, 48), (46, 26, 75, 57), (24, 41, 61, 75)):
        painter.ellipse(box, fill="#739659")
    crown_file = assets / "park-tree.png"
    crown.save(crown_file)
    write_json(assets / "assets.json", {
        "assets": [{"id": "DEMO-TREE", "file": crown_file.name, "png_sha256": digest(crown_file)}],
    })
    dim_handle = dimension.dimension.dxf.handle
    write_json(root / "mapping.json", {
        "units": "m", "units_note_handle": note.dxf.handle, "required_units_text": "meters",
        "source_dxf_sha256": digest(dxf), "frame_handles": [frame.dxf.handle],
        "pixels_per_unit": 4, "margin_units": 3, "dpi": 300,
        "dimension_handles": [dim_handle], "expected_dimensions": {dim_handle: 70.0},
        "geometry_layers": {"SITE": "site", "PAVING": "paving", "TREE": "trees"},
        "colors": {"site": "B6C996", "paving": "E1CEB9"},
        "stroke_layers": {
            "PATH-EDGE": {"group": "design", "rgba": [95, 89, 76, 255], "width": 1},
            "CONTEXT": {"group": "context", "rgba": [153, 145, 133, 180], "width": 1},
        },
        "asset_library": assets.name, "tree_styles": ["DEMO-TREE"],
    })
    print(root)


if __name__ == "__main__":
    main()
