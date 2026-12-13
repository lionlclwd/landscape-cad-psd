"""Export inspected PSD Bezier paths to editable DXF polylines with error and readback evidence."""
import argparse
import json
import math
from pathlib import Path

import ezdxf
import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import LineString, Point

from _io_utils import configure_utf8_stdio


def point_segment_distance(p, a, b):
    delta = b-a
    divisor = float(delta@delta)
    t = 0 if divisor == 0 else max(0, min(1, float((p-a)@delta)/divisor))
    return float(np.linalg.norm(p-(a+t*delta)))


def flatten(control, tolerance, depth=0):
    p0,p1,p2,p3 = control
    if max(point_segment_distance(p1,p0,p3), point_segment_distance(p2,p0,p3)) <= tolerance:
        return [p0,p3]
    if depth >= 24:
        raise ValueError("Bezier flattening did not converge")
    a,b,c = (p0+p1)/2,(p1+p2)/2,(p2+p3)/2
    d,e = (a+b)/2,(b+c)/2
    f = (d+e)/2
    return flatten([p0,a,d,f],tolerance,depth+1)[:-1] + flatten([f,e,c,p3],tolerance,depth+1)


def main():
    configure_utf8_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("inventory", type=Path)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--tolerance-px", type=float, default=0.15)
    p.add_argument("--calibration", type=Path)
    a = p.parse_args()
    if not math.isfinite(a.tolerance_px) or a.tolerance_px <= 0:
        p.error("Tolerance must be finite and positive")
    d = json.loads(a.inventory.read_text(encoding="utf-8"))
    w,h = d["width"],d["height"]
    calibration = {"units":"pixel", "pixel_to_cad":[[1,0,0],[0,-1,h]], "status":"uncalibrated",
                   "evidence":"Source PSD has no verified world-scale control points"}
    if a.calibration:
        calibration = json.loads(a.calibration.read_text(encoding="utf-8"))
        if calibration.get("units") not in ("m","mm") or not calibration.get("evidence"):
            raise ValueError("Physical units require calibration evidence")
        controls = calibration.get("control_points",[])
        if len(controls)<3:
            raise ValueError("At least three non-collinear control points are required for physical export")
    matrix = np.array(calibration["pixel_to_cad"],dtype=float)
    if matrix.shape != (2,3) or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix[:,:2]))<1e-12:
        raise ValueError("Invalid pixel-to-CAD matrix")
    linear = matrix[:,:2]
    gram = linear.T@linear
    if not np.allclose(gram,np.eye(2)*gram[0,0],rtol=1e-7,atol=1e-10):
        raise ValueError("Nonuniform scale/shear requires a separate rectification workflow")
    if a.calibration:
        pixels=np.array([c["pixel"] for c in controls],dtype=float)
        coords=np.array([c["cad"] for c in controls],dtype=float)
        if not np.isfinite(pixels).all() or not np.isfinite(coords).all() or np.linalg.matrix_rank(pixels-pixels[0])<2:
            raise ValueError("Control points must be finite and non-collinear")
        residuals=np.linalg.norm(pixels@linear.T+matrix[:,2]-coords,axis=1)
        allowed=float(calibration["max_residual_cad_units"])
        if not math.isfinite(allowed) or allowed<0 or max(residuals)>allowed:
            raise ValueError("Calibration residual exceeds declared tolerance")
        calibration["measured_residuals"]=residuals.tolist()
    a.output.mkdir(parents=True, exist_ok=True)
    doc=ezdxf.new("R2013")
    doc.units={"pixel":0,"m":6,"mm":4}[calibration["units"]]
    doc.appids.new("LANDSCAPE_SOURCE")
    msp=doc.modelspace()
    records=[]
    overlay=Image.open(a.inventory.parent/"composite.jpg").convert("RGB")
    draw=ImageDraw.Draw(overlay)
    all_points=[]
    for layer in d["layers"]:
        if not layer.get("effective_visible"):
            continue
        for pi,path in enumerate(layer.get("vector_paths",[])):
            knots=path["knots"]
            if len(knots)<2:
                continue
            # PSD path coordinates are normalized [y,x] in DOCUMENT space.
            xy=lambda pair: np.array([pair[1]*w,pair[0]*h],dtype=float)
            vertices=[]
            dense=[]
            segment_count=len(knots) if path["closed"] else len(knots)-1
            for si in range(segment_count):
                k0,k1=knots[si],knots[(si+1)%len(knots)]
                control=[xy(k0["anchor"]),xy(k0["leaving"]),xy(k1["preceding"]),xy(k1["anchor"])]
                points=flatten(control,a.tolerance_px)
                vertices.extend(points if not vertices else points[1:])
                p0,p1,p2,p3=control
                for t in np.linspace(0,1,501):
                    dense.append((1-t)**3*p0+3*(1-t)**2*t*p1+3*(1-t)*t*t*p2+t**3*p3)
            trace=LineString(vertices)
            measured=max(trace.distance(Point(p)) for p in dense)
            if measured>a.tolerance_px+1e-6:
                raise AssertionError("Dense curve validation failed")
            if path["closed"]:
                assert np.linalg.norm(vertices[0]-vertices[-1])<1e-6
                vertices=vertices[:-1]
            coordinates=np.array(vertices)@linear.T+matrix[:,2]
            layer_name=f"L-PSD-{layer['index']:04d}"
            if layer_name not in doc.layers:
                doc.layers.new(layer_name,dxfattribs={"color":(layer['index']%6)+1})
            entity=msp.add_lwpolyline(coordinates,close=path["closed"],dxfattribs={"layer":layer_name})
            entity.set_xdata("LANDSCAPE_SOURCE",[(1000,d["source_sha256"]),(1071,layer["index"]),(1071,pi)])
            record={"handle":entity.dxf.handle,"layer":layer_name,"source_layer_index":layer["index"],
                    "source_layer_id":layer["layer_id"],"source_path":layer["path"],"path_index":pi,
                    "closed":path["closed"],"vertices":len(vertices),"coordinates":coordinates.tolist(),
                    "sampled_curve_error_px":measured,"semantic_status":"review source path before assigning engineering class"}
            records.append(record)
            points=[tuple(v) for v in vertices]
            draw.line(points+([points[0]] if path["closed"] else []),fill="#ee0077",width=5)
            all_points.extend(points)
    if not records:
        raise ValueError("No visible vector paths; raster contours require a different reconstruction workflow")
    result=a.output/("psd-paths-"+calibration["units"]+".dxf")
    doc.saveas(result)
    read=ezdxf.readfile(result)
    audit=read.audit()
    assert not audit.errors and not audit.fixes
    assert len(read.modelspace())==len(records)
    max_readback=0
    for e,r in zip(read.modelspace(),records):
        assert e.dxftype()=="LWPOLYLINE" and bool(e.closed)==r["closed"] and e.dxf.layer==r["layer"]
        assert len(e)==r["vertices"]
        max_readback=max(max_readback,float(np.max(np.abs(np.array(list(e.get_points("xy")))-r["coordinates"]))))
    assert max_readback < 1e-8
    xs,ys=zip(*all_points)
    box=(max(0,int(min(xs)-150)),max(0,int(min(ys)-150)),min(w,int(max(xs)+150)),min(h,int(max(ys)+150)))
    crop=overlay.crop(box);crop.thumbnail((1500,1500));crop.save(a.output/"overlay.jpg",quality=95)
    report={"source":d["source"],"source_sha256":d["source_sha256"],"calibration":calibration,
            "dxf":result.name,"objects":records,"flattening_tolerance_px":a.tolerance_px,
            "verification":{"dxf_audit_errors":0,"dxf_audit_fixes":0,"entities":len(records),
                            "max_readback_coordinate_error":max_readback,"native_cad_verified":False},
            "overlay_crop_px":box,"scope":"visible PSD vector paths only; excludes raster scene objects and construction inference"}
    (a.output/"verification.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"file":str(result),"entities":len(records),"units":calibration["units"],
                      "max_curve_error_px":max(r["sampled_curve_error_px"] for r in records),"readback_error":max_readback},ensure_ascii=False))


if __name__=="__main__":
    main()
