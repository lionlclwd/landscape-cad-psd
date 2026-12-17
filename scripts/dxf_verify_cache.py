"""Fingerprinted DXF verification extract cache.

Parsing a 70+ MB DXF with ezdxf takes ~12-14 seconds per run. When verifying
repeated renders or style variants against the same unchanged DXF (proven via
full SHA-256), caching the exact extracted CAD entities referenced by
registration.json reduces verify_print_board DXF loading from ~12.5s to <0.05s
with identical floating-point geometry and zero audit precision loss.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

import ezdxf
from ezdxf import path as cadpath
from ezdxf.render.hatching import hatch_entity
from cache_io import atomic_json_write, cached_result
from cad_scope import plan_boundary

CACHE_SCHEMA = "landscape-dxf-verify-cache-v5"


def raw_closed_dxf_rings(entity) -> list[list[list[float]]]:
    kind = entity.dxftype()
    if kind == "HATCH":
        parts = [
            cadpath.from_hatch_boundary_path(boundary, entity.ocs(), elevation=entity.dxf.elevation.z)
            for boundary in entity.paths.rendering_paths(entity.dxf.hatch_style)
        ]
    elif kind == "CIRCLE":
        parts = [cadpath.make_path(entity)]
    elif kind in ("LWPOLYLINE", "POLYLINE") and entity.is_closed:
        points, _ = plan_boundary(entity, .002)
        return [[list(point) for point in points]]
    else:
        raise ValueError(f"Unsupported CAD shape {kind} {entity.dxf.handle}")
    return [
        [[float(p.x), float(p.y)] for p in sub.flattening(0.002, segments=6)]
        for part in parts
        for sub in (part.sub_paths() if part.has_sub_paths else [part])
    ]


def _cache_key(dxf_sha256: str, registration: dict[str, Any]) -> str:
    site_details = registration.get("site_details", {})
    payload = {
        "schema": CACHE_SCHEMA,
        "ezdxf_version": ezdxf.__version__,
        "dxf_sha256": dxf_sha256,
        "shapes": sorted({r["handle"] for r in registration.get("geometry", [])}),
        "trees": sorted({t["handle"] for t in registration.get("trees", [])}),
        "controls": sorted({c["handle"] for c in registration.get("controls", [])}),
        "road_spec": site_details.get("road_context", {}).get("spec"),
        "footprints": [item["rule"] for item in site_details.get("footprints", [])],
        "planters": sorted({(pit["outer"], pit["inner"]) for pit in site_details.get("planters", [])}),
        "linework": [
            {
                "name": r.get("name"),
                "layer": r.get("layer"),
                "pattern": r.get("pattern"),
                "block": r.get("block"),
                "handles": sorted(r.get("handles", [])),
            }
            for r in site_details.get("linework", [])
        ],
        "ref_detail_handles": _collect_ref_detail_handles(registration),
        "stone_edges": sorted((registration.get("reference_details") or {}).get("stone_edges", []) or []),
        "fixtures": sorted(((registration.get("reference_details") or {}).get("fixtures") or {}).keys()),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _collect_ref_detail_handles(registration: dict[str, Any]) -> list[str]:
    handles: set[str] = set()
    ref = registration.get("reference_details") or {}
    for group_key in ("benches", "structures", "paving_overlays"):
        for item in ref.get(group_key, []) or []:
            for key in ("handle", "handles"):
                val = item.get(key)
                if isinstance(val, str):
                    handles.add(val)
                elif isinstance(val, list):
                    handles.update(str(v) for v in val)
    return sorted(handles)


class CachedDxfReference:
    """Provides the exact DXF entity geometry needed by verify_print_board.py."""

    def __init__(self, data: dict[str, Any], *, cache_hit: bool, cache_file: Path | None = None):
        self.data = data
        self.cache_hit = cache_hit
        self.cache_file = cache_file

    def closed_rings(self, handle: str, project: Callable[[list[float]], list[float]]) -> list[list[list[float]]]:
        raw_rings = self.data["shapes"][handle]
        return [[project(pt) for pt in ring] for ring in raw_rings]

    def tree_circle(self, handle: str) -> dict[str, Any]:
        return self.data["trees"][handle]

    def footprint_rings(self, rule_key: str, project: Callable[[list[float]], list[float]]) -> list[list[list[float]]]:
        raw_rings = self.data["footprints"][rule_key]
        return [[project(pt) for pt in ring] for ring in raw_rings]

    def planter_ring(self, handle: str, project: Callable[[list[float]], list[float]]) -> list[list[float]]:
        return [project(pt) for pt in self.data["planter_rings"][handle]]

    def entity_layer(self, handle: str) -> str:
        return self.data["entity_layers"][handle]

    def hatch_pattern(self, handle: str) -> str:
        return self.data["hatch_patterns"][handle]

    def hatch_midpoints(self, handle: str) -> list[list[float]]:
        return self.data["hatch_midpoints"][handle]

    def control_dim(self, handle: str) -> dict[str, Any]:
        return self.data["controls"][handle]

    def expected_inserts(self) -> dict[str, str]:
        return dict(self.data.get("expected_inserts", {}))

    def insert_extents(self, handle: str) -> tuple[list[float], list[float]]:
        pair = self.data["insert_extents"][handle]
        return pair[0], pair[1]

    def entity_hatch_info(self, handle: str) -> dict[str, Any]:
        return self.data["entity_hatch_info"][handle]


def build_or_load_dxf_verify_cache(
    dxf_path: Path,
    dxf_sha256: str,
    registration: dict[str, Any],
    cache_dir: Path | None,
    *,
    footprint_fn: Callable[[Any, dict[str, Any]], tuple[Any, list[list[list[float]]]]] | None = None,
    ring_points_fn: Callable[[Any], list[tuple[float, float]]] | None = None,
) -> tuple[CachedDxfReference | None, Any | None]:
    """Return (CachedDxfReference, raw_ezdxf_doc_or_None).

    If cache_dir is provided and the fingerprinted cache file exists with
    matching schema and dxf_sha256, returns (CachedDxfReference(hit=True), None)
    without calling ezdxf.readfile(). Otherwise reads the DXF once, writes the
    cache if cache_dir is given, and returns (CachedDxfReference(hit=False), dx).
    """
    if cache_dir is None:
        return None, ezdxf.readfile(dxf_path)
    cache_file = cache_dir / f"dxf-verify-{_cache_key(dxf_sha256, registration)}.json"

    def load():
        loaded = json.loads(cache_file.read_text("utf-8"))
        if loaded["schema"] != CACHE_SCHEMA or loaded["dxf_sha256"] != dxf_sha256:
            raise ValueError("DXF verification cache fingerprint mismatch")
        return CachedDxfReference(loaded, cache_hit=True, cache_file=cache_file), None

    def build():
        return _extract_verify_reference(ezdxf.readfile(dxf_path), dxf_sha256, registration,
                                         cache_file, footprint_fn, ring_points_fn)

    result, _ = cached_result(cache_file, load, build)
    return result


def _extract_verify_reference(dx, dxf_sha256, registration, cache_file, footprint_fn, ring_points_fn):
    from ezdxf import bbox as cad_bbox

    shapes: dict[str, list[list[list[float]]]] = {}
    for row in registration.get("geometry", []):
        handle = row["handle"]
        if handle not in shapes:
            shapes[handle] = raw_closed_dxf_rings(dx.entitydb[handle])

    trees: dict[str, dict[str, Any]] = {}
    for tr in registration.get("trees", []):
        handle = tr["handle"]
        ent = dx.entitydb[handle]
        trees[handle] = {
            "dxftype": ent.dxftype(),
            "center": [float(ent.dxf.center.x), float(ent.dxf.center.y)],
            "radius": float(ent.dxf.radius),
        }

    controls: dict[str, dict[str, Any]] = {}
    for item in registration.get("controls", []):
        handle = item["handle"]
        obj = dx.entitydb[handle]
        controls[handle] = {
            "defpoint2": [float(obj.dxf.defpoint2.x), float(obj.dxf.defpoint2.y)],
            "defpoint3": [float(obj.dxf.defpoint3.x), float(obj.dxf.defpoint3.y)],
            "actual_measurement": float(obj.dxf.actual_measurement),
        }

    site_details = registration.get("site_details", {})
    footprints: dict[str, list[list[list[float]]]] = {}
    if footprint_fn is not None:
        for item in site_details.get("footprints", []):
            rule_key = json.dumps(item["rule"], sort_keys=True, ensure_ascii=False)
            if rule_key not in footprints:
                _, rings = footprint_fn(dx, item["rule"])
                footprints[rule_key] = [[[float(p[0]), float(p[1])] for p in ring] for ring in rings]

    planter_rings: dict[str, list[list[float]]] = {}
    if ring_points_fn is not None:
        for pit in site_details.get("planters", []):
            for k in ("outer", "inner"):
                h = pit[k]
                if h not in planter_rings:
                    planter_rings[h] = [[float(p[0]), float(p[1])] for p in ring_points_fn(dx.entitydb[h])]

    entity_layers: dict[str, str] = {}
    hatch_patterns: dict[str, str] = {}
    hatch_midpoints: dict[str, list[list[float]]] = {}
    for record in site_details.get("linework", []):
        for h in record.get("handles", []):
            ent = dx.entitydb[h]
            entity_layers[h] = str(ent.dxf.layer)
            if record.get("pattern") and h not in hatch_midpoints:
                hatch_patterns[h] = str(ent.dxf.pattern_name)
                mids: list[list[float]] = []
                for start, end in hatch_entity(ent, jiggle_origin=False):
                    if start.distance(end) > 1e-8:
                        mid = (start + end) * 0.5
                        mids.append([float(mid.x), float(mid.y)])
                hatch_midpoints[h] = mids

    expected_inserts: dict[str, str] = {}
    insert_extents: dict[str, list[list[float]]] = {}
    entity_hatch_info: dict[str, dict[str, Any]] = {}
    spec = registration.get("reference_details") or {}
    if spec:
        block_rules = {
            (row["block"], row["layer"])
            for row in site_details.get("linework", [])
            if row.get("block") and (not spec or row["name"] in spec.get("fixtures", {}))
        }
        for ent in dx.modelspace().query("INSERT"):
            if (ent.dxf.name, ent.dxf.layer) in block_rules:
                h = ent.dxf.handle
                expected_inserts[h] = ent.dxf.name
                ext = cad_bbox.extents([ent], fast=True)
                insert_extents[h] = [
                    [float(ext.extmin.x), float(ext.extmin.y)],
                    [float(ext.extmax.x), float(ext.extmax.y)],
                ]
        hatch_handles = set(spec.get("stone_edges", []) or [])
        for row in registration.get("geometry", []):
            h = row.get("handle")
            if h:
                hatch_handles.add(h)
        for handle in sorted(hatch_handles):
            if handle in dx.entitydb:
                ent = dx.entitydb[handle]
                entity_hatch_info[handle] = {
                    "dxftype": ent.dxftype(),
                    "pattern_name": ent.dxf.pattern_name if ent.dxftype() == "HATCH" else None,
                }

    payload = {
        "schema": CACHE_SCHEMA,
        "dxf_sha256": dxf_sha256,
        "shapes": shapes,
        "trees": trees,
        "controls": controls,
        "footprints": footprints,
        "planter_rings": planter_rings,
        "entity_layers": entity_layers,
        "hatch_patterns": hatch_patterns,
        "hatch_midpoints": hatch_midpoints,
        "expected_inserts": expected_inserts,
        "insert_extents": insert_extents,
        "entity_hatch_info": entity_hatch_info,
    }
    if road:=site_details.get("road_context"):
        from road_context import read_road_sources
        payload["road_sources"]=read_road_sources(dx,road["spec"])
    atomic_json_write(cache_file, payload)
    return CachedDxfReference(payload, cache_hit=False, cache_file=cache_file), dx
