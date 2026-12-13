"""Measure planting layout against an exhaustive neighbor search on the same candidates."""
import argparse
import hashlib
import json
import math
import platform
import statistics
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import shapely
import planting_design as planting


class LinearNeighbors:
    def __init__(self, max_radius, gap):
        self.rows = []
        self.gap = gap
        self.checks = 0

    def add(self, x, y, r):
        self.rows.append((x,y,r))

    def fits(self, x, y, r):
        for cx,cy,cr in self.rows:
            self.checks += 1
            if (x-cx)**2+(y-cy)**2 < (r+cr+self.gap)**2:
                return False
        return True


def run(count, repeats, scale=1000):
    # Constant design density as the site grows. A road splits the beds, and the site has a hole.
    side = math.sqrt(count*130)
    def rect(name, x0, y0, x1, y1):
        return {"name":name,"loops":[[(x0,y0),(x1,y0),(x1,y1),(x0,y1)]]}
    site = rect("S",0,0,side,side)
    site["loops"] += rect("hole",.18*side,.20*side,.32*side,.43*side)["loops"]
    geom = {"site":[site], "fields":[rect("F",0,0,side,side)],
            "paving":[rect("R",.46*side,0,.52*side,side)]}
    settings = planting.resolve_settings(dict(beds=["F"],tree_count=count,seed=27),"lush_realistic_park",scale=scale)
    args = geom, [], [0,0,side,side], 1, settings
    def sample():
        start = time.perf_counter_ns()
        plan = planting.design_planting(*args)
        elapsed = (time.perf_counter_ns()-start)/1e6
        digest = hashlib.sha256(json.dumps([plan["trees"],plan["ground"]],sort_keys=True).encode()).hexdigest()
        return elapsed, plan, digest
    _, warm, expected = sample()
    measurements = []
    for _ in range(repeats):
        elapsed,plan,digest = sample()
        if expected!=digest or len(plan["trees"])!=count:
            raise AssertionError("Unstable layout or incomplete count")
        measurements.append(elapsed)
    median = statistics.median(measurements)
    report = dict(trees=count, asset_case=settings["style_palette"]["asset_case"]["id"],
                  median_ms=round(median,3), max_ms=round(max(measurements),3),
                  trees_per_second=round(count/median*1000), candidate_points=warm["candidates"],
                  neighbor_checks=warm["neighbor_checks"], layout_sha256=expected, samples_ms=measurements)
    if count<=1000:
        with patch.object(planting,"CrownGrid",LinearNeighbors):
            sample()
            baseline=[]
            for _ in range(repeats):
                elapsed,naive,digest=sample()
                if digest!=expected:
                    raise AssertionError("Spatial grid and exhaustive search disagree")
                baseline.append(elapsed)
        report.update(linear_median_ms=round(statistics.median(baseline),3),
                      linear_neighbor_checks=naive["neighbor_checks"],
                      end_to_end_layout_speedup=round(statistics.median(baseline)/median,2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts",type=int,nargs="+",default=[100,1000,5000,10000])
    parser.add_argument("--repeats",type=int,default=7)
    parser.add_argument("--scale",type=float,default=1000,help="Print denominator for the planting material CASE")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.repeats<1 or min(args.counts)<1:
        parser.error("Use positive counts and repeats")
    result=dict(python=platform.python_version(), numpy=np.__version__, shapely=shapely.__version__,
                geos=shapely.geos_version_string, repeats=args.repeats, warmups=1, seed=27, scale=args.scale,
                runs=[run(n,args.repeats,args.scale) for n in args.counts])
    text=json.dumps(result,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(text+"\n","utf8")
    print(text)


if __name__=="__main__":
    main()
