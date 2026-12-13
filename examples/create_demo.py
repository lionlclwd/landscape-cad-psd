"""Generate an original synthetic park DXF and its reviewed CAD mapping."""

import argparse
import hashlib
import json
from pathlib import Path

import ezdxf
from PIL import Image, ImageDraw

def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new output directory")
    root = parser.parse_args().output.resolve()
    root.mkdir(parents=True)

    lawn = [(5, 49), (75, 49), (75, 5), (5, 5)]
    paving = [(7, 27), (73, 27), (73, 21), (7, 21)]
    trees = [(19.5, 35.5), (40, 37.75), (61.25, 35.25)]
    radius = 3.25

    drawing = ezdxf.new("R2013", units=6)
    model = drawing.modelspace()
    for layer in ("SITE", "PAVING", "TREE", "PATH-EDGE", "CONTEXT"):
        drawing.layers.new(layer)

    frame = model.add_lwpolyline(lawn, close=True, dxfattribs={"layer": "SITE"})
    paved_area = model.add_hatch(dxfattribs={"layer": "PAVING"})
    paved_area.paths.add_polyline_path(paving, is_closed=True)
    model.add_line((7, 24), (73, 24), dxfattribs={"layer": "PATH-EDGE"})
    model.add_line((5, 49), (75, 49), dxfattribs={"layer": "CONTEXT"})
    for center in trees:
        model.add_circle(center, radius, dxfattribs={"layer": "TREE"})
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
