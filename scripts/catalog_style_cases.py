"""Index the labeled legend rows and extract original single crowns and clean surface samples."""
import hashlib
import json
from pathlib import Path

from PIL import Image
from psd_tools import PSDImage
from style_asset_cases import BUNDLE,INDEX,RULES,SKILL


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def layer_at(board,path):
    layer=board
    for index in path:
        layer=layer[index]
    return layer


def labels(group,indices=()):
    for i,layer in enumerate(group):
        at=indices+(i,)
        if layer.is_group():
            yield from labels(layer,at)
        elif layer.kind=="type":
            yield layer,at


def save(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n","utf8")


def main():
    rules=json.loads(RULES.read_text("utf8"))
    catalog_path=BUNDLE/"catalog.json"
    catalog=json.loads(catalog_path.read_text("utf8"))
    trees={r["id"]:r for r in catalog["trees"]}
    index={"cases":{},"tiles":{}}
    INDEX.parent.mkdir(exist_ok=True)
    for i,sheet in enumerate(rules["scales"]):
        source=next(b for b in catalog["boards"] if Path(b["source"]).stem=="SCALE "+sheet)
        path=SKILL.parent/source["source"]
        if digest(path)!=source["source_sha256"] or digest(SKILL.parent/source["preview"])!=source["preview_sha256"]:
            raise ValueError("Original sheet fingerprint changed: "+sheet)
        board=PSDImage.open(path)
        composite=board.topil().convert("RGB")
        words=list(labels(board))
        for column,(case,spec) in enumerate(rules["sheets"][sheet].items()):
            lo,hi=[0,1580,3250,4961][column:column+2]
            tags={l.text.strip():(l,p) for l,p in words if lo<=l.left<hi}
            case_id=sheet+"/"+case
            group=index["cases"][case_id]={**source,"name":spec["name"],"roles":{}}
            drawn=set(tags)-{"CASE "+case.upper()}
            if drawn!=set(spec["roles"]):
                raise ValueError(f"{case_id} original legend mismatch: {drawn^set(spec['roles'])}")
            for role,paths in spec["roles"].items():
                tag,tag_path=tags[role]
                paths=[list(map(int,p.split("-"))) for p in paths]
                nearby=[layer_at(board,p) for p in paths]
                local=[l for l in nearby if lo<=l.left and l.right<=hi and l.width<1500 and l.height<700]
                stamp=dict(label_layer=list(tag_path),source_layers=paths)
                if local:
                    stamp["sample_bbox"]=[min(l.left for l in local),min(l.top for l in local),
                                          max(l.right for l in local),max(l.bottom for l in local)]
                group["roles"][role]=stamp
                if role in spec["tiles"]:
                    bounds=spec["tiles"][role]
                    tile_id="CASE-"+sheet+"-"+case+"-"+role.lower().replace(" (","-").replace(")","")
                    target=INDEX.parent/(tile_id+".png")
                    sample=composite.crop(bounds)
                    sample.save(target)
                    stamp["tile"]=tile_id
                    index["tiles"][tile_id]=dict(id=tile_id,file=target.relative_to(BUNDLE).as_posix(),sha256=digest(target),
                        case=case_id,category=role,uniform_swatch=bool(sample.getcolors(1)),
                        source=source["source"],source_sha256=source["source_sha256"],bbox_px=bounds)
            for name, turf in spec.get("turf", {}).items():
                raw_layer = turf["layer"]
                layer_path = [int(p) for p in str(raw_layer).split("-")] if isinstance(raw_layer, str) else [int(raw_layer)]
                layer = layer_at(board, layer_path)
                bounds = turf["bbox"]
                box = (bounds[0] - layer.left, bounds[1] - layer.top,
                       bounds[2] - layer.left, bounds[3] - layer.top)
                if layer_path not in group["roles"][turf["role"]]["source_layers"]:
                    raise ValueError(f"Turf layer path mismatch: {case_id}/{name}")
                use_composite = bool(turf.get("composite"))
                if use_composite:
                    rgb_sample = composite.crop(bounds)
                else:
                    sample = layer.topil().convert("RGBA").crop(box)
                    alpha_min = sample.getchannel("A").getextrema()[0]
                    if layer.opacity < 255 or alpha_min < 255:
                        if not turf.get("blend_white") and alpha_min < 240:
                            raise ValueError(f"Turf crop has transparent pixels without blend_white: {case_id}/{name}")
                        if layer.opacity < 255:
                            a = sample.getchannel("A").point(lambda v, op=layer.opacity: (v * op + 127) // 255)
                            sample.putalpha(a)
                        bg = Image.new("RGBA", sample.size, (255, 255, 255, 255))
                        rgb_sample = Image.alpha_composite(bg, sample).convert("RGB")
                    else:
                        rgb_sample = sample.convert("RGB")
                asset = "CASE-" + sheet + "-" + case + "-turf-" + name
                target = INDEX.parent / (asset + ".png")
                rgb_sample.save(target)
                turf_entry = dict(tile=asset, role=turf["role"], repeat_m=turf["repeat_m"])
                if "opacity" in turf:
                    turf_entry["opacity"] = float(turf["opacity"])
                if "shade_opacity" in turf:
                    turf_entry["shade_opacity"] = float(turf["shade_opacity"])
                group.setdefault("turf", {})[name] = turf_entry
                index["tiles"][asset] = dict(id=asset, file=target.relative_to(BUNDLE).as_posix(),
                    sha256=digest(target), case=case_id, category=turf["role"], source=source["source"],
                    source_sha256=source["source_sha256"], layer_path=layer_path, bbox_px=bounds)
            for text in spec["single"]:
                crop=spec.get("single_crops",{}).get(text,{})
                indices=list(map(int,crop.get("layer",text).split("-")))
                layer=layer_at(board,indices)
                key=f"TREE-{sheet}-{text}"
                if key not in trees or crop:
                    target=BUNDLE/"trees"/f"{sheet}-{text}.png"
                    bounds=crop.get("bbox",list(layer.bbox))
                    pixels=layer.topil().convert("RGBA")
                    if crop:
                        left,top,right,bottom=bounds
                        if not (layer.left<=left<right<=layer.right and layer.top<=top<bottom<=layer.bottom):
                            raise ValueError(f"{key} crop lies outside its source layer")
                        pixels=pixels.crop((left-layer.left,top-layer.top,right-layer.left,bottom-layer.top))
                    pixels.save(target)
                    trees[key]=dict(id=key,file=target.relative_to(BUNDLE).as_posix(),png_sha256=digest(target),
                        source=source["source"],source_sha256=source["source_sha256"],layer_path=indices,
                        layer_name=layer.name,bbox_px=bounds,scale_range=list(map(int,sheet.split("-"))),
                        visual_style=spec["name"],single_tree_usable=True,defringe_mode="none")
                row=trees[key]
                row["case"]=case_id
                row["profiles"]=[name for name,source_id in rules["profiles"].items() if source_id==case_id]
                if not (BUNDLE/row["file"]).is_file() or not layer.visible:
                    raise ValueError("Unavailable single crown "+key)
    catalog["trees"]=list(trees.values())
    save(catalog_path,catalog)
    save(INDEX,index)
    print(len(index["cases"]),"cases,",sum(len(c["roles"]) for c in index["cases"].values()),"legend rows,",
          len(trees),"single crowns,",len(index["tiles"]),"surface samples")


if __name__=="__main__":
    main()
