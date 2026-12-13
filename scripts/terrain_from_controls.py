"""Generate a registered metric terrain surface from project grading or survey control points."""
import argparse
from pathlib import Path
from shapely.geometry import Polygon
from shapely.ops import unary_union

from construction_planting import fingerprint, read, save
from surveyed_terrain import surface


def from_controls(cfg, project_hash):
    if (cfg["project_sha256"]!=project_hash or cfg["unit"]!="m" or cfg["kind"] not in ("existing","design")
            or not cfg["datum"].strip() or not cfg["crs"].strip()):
        raise ValueError("Check project, metre units, vertical datum, coordinates and terrain kind")
    rows=cfg["points"]
    if any(not r["source"].strip() for r in rows.values()):
        raise ValueError("Each elevation needs its survey or grading reference")
    terrains=[]
    domains=[]
    for zone in cfg["zones"]:
        ids={h for tri in zone["triangles"] for h in tri}
        pts={h:rows[h]["xyz"] for h in ids}
        part=surface(pts,zone["triangles"],cfg["interval_m"],zone.get("breaklines",[]),zone.get("excluded",[]))
        domain=unary_union([Polygon([pts[h][:2] for h in tri]) for tri in zone["triangles"]])
        if any(domain.intersection(other).area>1e-6 for other in domains):
            raise ValueError("Vertical zones overlap in plan")
        domains.append(domain)
        terrains.append(part)
    if not domains:
        raise ValueError("At least one reviewed triangular domain is required")
    union=unary_union(domains)
    return dict(project_sha256=project_hash,unit="m",kind=cfg["kind"],datum=cfg["datum"],crs=cfg["crs"],
                points={h:r["xyz"] for h,r in rows.items()},point_sources={h:r["source"] for h,r in rows.items()},
                interval_m=cfg["interval_m"],area_m2=union.area,bounds=list(union.bounds),
                triangles=[f for t in terrains for f in t["triangles"]],
                contours=[dict(c,zone=i+1) for i,t in enumerate(terrains) for c in t["contours"]])


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    for arg in ("drawing","controls","output"):
        ap.add_argument(arg,type=Path)
    args=ap.parse_args()
    result=from_controls(read(args.controls),fingerprint(args.drawing))
    save(args.output,result)
