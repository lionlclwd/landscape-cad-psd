"""Check CASE labels, cropped tree pixels, layer opacity and surface samples against the original boards."""
import argparse
import json
from pathlib import Path

from PIL import Image
from psd_tools import PSDImage

from catalog_style_cases import digest, labels, layer_at
from crown_sources import read_source_layers
from style_asset_cases import BUNDLE, INDEX, SKILL, load


def verify_sources():
    catalog=load(BUNDLE/"catalog.json")
    index=load(INDEX)
    result={"cases":{},"sheets":{}}
    trees=[dict(r,file=str(BUNDLE/r["file"]),source=str(SKILL.parent/r["source"])) for r in catalog["trees"]]
    opacities=read_source_layers(trees,check_pixels=True)
    for sheet in catalog["boards"]:
        path=SKILL.parent/sheet["source"]
        if digest(path)!=sheet["source_sha256"] or digest(SKILL.parent/sheet["preview"])!=sheet["preview_sha256"]:
            raise ValueError(f"Original board changed: {path}")
        board=PSDImage.open(path)
        merged=board.topil().convert("RGB")
        original_labels=list(labels(board))
        result["sheets"][path.name]=sheet["source_sha256"]
        for key,case in index["cases"].items():
            if case["source"]!=sheet["source"]:
                continue
            name=key.split("/")[1].upper()
            column=("ONE","TWO","THREE").index(name)
            left,right=(0,1580,3250,4961)[column:column+2]
            words={label.text.strip() for label,_ in original_labels if left<=label.left<right}
            if words!={*case["roles"],"CASE "+name}:
                raise ValueError(f"Original CASE heading or roles differ: {key}")
            tiles=[]
            for role,row in case["roles"].items():
                label=layer_at(board,row["label_layer"])
                if label.text.strip()!=role or not left<=label.left<right or not row["source_layers"]:
                    raise ValueError(f"Wrong label for {key}/{role}")
                if "tile" in row:
                    m=index["tiles"][row["tile"]]
                    file=BUNDLE/m["file"]
                    with Image.open(file) as tile:
                        original=merged.crop(m["bbox_px"])
                        if (m["case"]!=key or m["category"]!=role or digest(file)!=m["sha256"] or
                                original.size!=tile.size or original.tobytes()!=tile.convert("RGB").tobytes()):
                            raise ValueError(f"Surface sample differs: {row['tile']}")
                    tiles.append(m["id"])
            members={}
            for tree in trees:
                if tree["case"]!=key:
                    continue
                if (Path(tree["source"])!=path or digest(Path(tree["file"]))!=tree["png_sha256"] or
                        not tree["single_tree_usable"] or not layer_at(board,tree["layer_path"]).is_visible()):
                    raise ValueError(f"Incorrect original single tree: {tree['id']}")
                members[tree["id"]]=opacities[tree["id"]]
            result["cases"][key]=dict(roles=list(case["roles"]),single_crown_layer_opacity=members,tiles=tiles)
    result["counts"]=dict(sheets=len(result["sheets"]),cases=len(result["cases"]),
        legend_rows=sum(len(c["roles"]) for c in result["cases"].values()),
        single_crowns=sum(len(c["single_crown_layer_opacity"]) for c in result["cases"].values()),
        surface_samples=sum(len(c["tiles"]) for c in result["cases"].values()))
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    report=verify_sources()
    if args.output:
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n","utf8")
    print(json.dumps(report["counts"],ensure_ascii=False))
