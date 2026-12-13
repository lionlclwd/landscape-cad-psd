"""Rebuild editable, registered landscape plan geometry from a generated PSD."""
import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import ezdxf
from ezdxf import path as ezpath
from PIL import Image, ImageDraw
from psd_tools import PSDImage
from psd_tools.psd.vector import Path as PhotoshopPath
from shapely.geometry import GeometryCollection, Polygon
from shapely.ops import polygonize, unary_union
from shapely.validation import make_valid

from _io_utils import configure_utf8_stdio


LAYERS = {
    'site': 'L-SITE',
    'zones': 'L-ZONE',
    'paving': 'L-PAVING',
    'landscape': 'L-LANDSCAPE',
    'planting': 'L-PLANTING',
}


def even_odd_geometry(polygons):
    polygons = [make_valid(polygon) for polygon in polygons]
    edges = [polygon.boundary for polygon in polygons]
    faces = list(polygonize(unary_union(edges)))
    filled = []
    for face in faces:
        probe = face.representative_point()
        if face.area > 1e-8 and sum(poly.covers(probe) for poly in polygons) % 2:
            filled.append(face)
    if not filled:
        raise ValueError('Vector paths do not enclose a valid even-odd fill.')
    region = filled[0]
    for face in filled[1:]:
        region = region.union(face)
    return region


def closed_ring(points):
    ring = list(points)
    if len(ring) > 2 and ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def digest(file):
    return hashlib.file_digest(file.open('rb'), 'sha256').hexdigest()


def find_accoreconsole(explicit=None):
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f'accoreconsole.exe not found: {candidate}')
    from_path = shutil.which('accoreconsole.exe')
    if from_path:
        return Path(from_path)
    autodesk_root = Path(r'C:\Program Files\Autodesk')
    if autodesk_root.is_dir():
        matches = sorted(autodesk_root.glob('AutoCAD */accoreconsole.exe'), reverse=True)
        if matches:
            return matches[0]
    raise FileNotFoundError('Could not locate AutoCAD accoreconsole.exe; pass --accoreconsole.')


def verify_with_autocad(dxf_path, expected_counts, accoreconsole_path=None):
    exe = find_accoreconsole(accoreconsole_path)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as temp_dir:
        td = Path(temp_dir)
        out_txt = td / 'native-check.txt'
        scr = td / 'native-verify.scr'
        scr.write_text(
            '(setvar "FILEDIA" 0)\n'
            '(setvar "CMDECHO" 0)\n'
            '_.AUDIT\n_Y\n'
            f'(setq f (open "{out_txt.as_posix()}" "w"))\n'
            '(write-line "NATIVE_OPEN_OK" f)\n'
            '(setq s1 (ssget "X" \'((0 . "LWPOLYLINE"))))\n'
            '(setq s2 (ssget "X" \'((0 . "HATCH"))))\n'
            '(setq s3 (ssget "X" \'((0 . "CIRCLE"))))\n'
            '(write-line (strcat "LWPOLYLINE=" (if s1 (itoa (sslength s1)) "0")) f)\n'
            '(write-line (strcat "HATCH=" (if s2 (itoa (sslength s2)) "0")) f)\n'
            '(write-line (strcat "CIRCLE=" (if s3 (itoa (sslength s3)) "0")) f)\n'
            '(close f)\n'
            '_.QUIT\n_Y\n',
            encoding='ascii',
        )
        proc = subprocess.run(
            [str(exe), '/i', str(Path(dxf_path).resolve()), '/s', str(scr),
             '/isolate', 'LANDSCAPE_PSD_VERIFY', str(td / 'userdata')],
            capture_output=True,
            timeout=90,
        )
        stdout = (
            proc.stdout.decode('utf-16-le', errors='replace')
            if b'\x00' in proc.stdout
            else proc.stdout.decode('utf-8', errors='replace')
        )
        if proc.returncode != 0 or 'ErrorStatus' in stdout or not out_txt.is_file():
            tail = stdout[-800:].strip()
            raise ValueError(f'AutoCAD Core Console failed (rc={proc.returncode}): {tail}')
        parsed = {}
        lines = [line.strip() for line in out_txt.read_text(encoding='utf-8').splitlines() if line.strip()]
        if not lines or lines[0] != 'NATIVE_OPEN_OK':
            raise ValueError(f'AutoCAD verification script did not reach completion: {lines}')
        for line in lines[1:]:
            if '=' in line:
                key, val = line.split('=', 1)
                parsed[key] = int(val)
    if parsed != expected_counts:
        raise ValueError(f'AutoCAD native entity count mismatch: actual={parsed}, expected={expected_counts}')
    audit_match = (
        re.search(r'共发现\s*(\d+)\s*个错误，已修复\s*(\d+)\s*个', stdout)
        or re.search(r'Total errors found\s+(\d+)\s+fixed\s+(\d+)', stdout, re.I)
    )
    if not audit_match:
        raise ValueError('AutoCAD AUDIT summary line was not found in Core Console output.')
    errors, fixes = int(audit_match.group(1)), int(audit_match.group(2))
    deleted_match = (
        re.search(r'已删除\s*(\d+)\s*个对象', stdout)
        or re.search(r'Erased\s+(\d+)\s+objects', stdout, re.I)
    )
    deleted = int(deleted_match.group(1)) if deleted_match else 0
    if errors != 0 or fixes != 0 or deleted != 0:
        raise ValueError(f'AutoCAD AUDIT reported errors={errors}, fixes={fixes}, deleted={deleted}.')
    return {
        'status': 'passed',
        'executable': str(exe),
        'audit_errors': errors,
        'audit_fixes': fixes,
        'deleted_objects': deleted,
        'entity_counts': parsed,
        'elapsed_seconds': round(time.perf_counter() - started, 3),
    }


def get_tree_paths(psd, name, width, height, job_trees):
    matches = [resource.data for key, resource in psd.image_resources.items() if key == 2000]
    if len(matches) != 1:
        raise ValueError(f'Expected one native Photoshop path set, received {len(matches)}.')
    path_set = PhotoshopPath.frombytes(matches[0])
    if len(path_set) != len(job_trees) + 2:
        raise ValueError('Photoshop native path set contains a different number of locator paths.')
    result = []
    for record in path_set[2:]:
        if hasattr(record, '__len__') and len(record) == 3:
            # Photoshop stores each knot as (y, x). Values are normalized to [0, 1].
            result.append([[float(point.anchor[1]) * width,
                            float(point.anchor[0]) * height] for point in record])
    return result


def layer_for_group(group_name):
    for key, title in {
        'site': '项目范围 · 中性底色',
        'paving': '铺装 · CAD 填充',
        'landscape': '景观 · CAD 填充',
        'planting': '种植池 · CAD 填充',
        'zones': '分区 · 原图关闭',
    }.items():
        if group_name == title:
            return key
    return None


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('psd', type=Path)
    parser.add_argument('job', type=Path)
    parser.add_argument('source_dxf', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--verify-autocad', action='store_true',
                        help='Run AutoCAD Core Console native open, AUDIT and entity-count verification.')
    parser.add_argument('--accoreconsole', type=Path,
                        help='Optional explicit path to accoreconsole.exe.')
    args = parser.parse_args()
    job = json.loads(args.job.read_text('utf-8'))
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    target = output / '景观彩平逆向.dxf'
    if target.exists():
        raise FileExistsError(target)
    if digest(args.psd) != digest(Path(job['output'])):
        raise ValueError('The PSD does not match the job registration file.')
    psd = PSDImage.open(args.psd)
    width, height = psd.size
    sx, _, tx = job['cad_to_pixel'][0]
    _, sy, ty = job['cad_to_pixel'][1]
    pixels_per_unit = sx
    source = ezdxf.readfile(args.source_dxf)

    def px_to_cad(x, y):
        return ((x - tx) / sx, (y - ty) / sy)

    def ring_from_shape(shape_path):
        # Raster-free vector masks are serialized on the same pixel grid as the PSD.
        return closed_ring(px_to_cad(knot.anchor[1] * width, knot.anchor[0] * height)
                           for knot in shape_path)

    doc = ezdxf.new('R2010')
    doc.units = ezdxf.units.M
    doc.header['$INSUNITS'] = ezdxf.units.M
    if 'LANDSCAPE_PSD' not in doc.appids:
        doc.appids.add('LANDSCAPE_PSD')
    msp = doc.modelspace()
    style_colors = {'L-SITE': 7, 'L-ZONE': 92, 'L-PAVING': 8,
                    'L-LANDSCAPE': 9, 'L-PLANTING': 3, 'L-TREE': 3}
    for name, color in style_colors.items():
        doc.layers.new(name, dxfattribs={'color': color})
    objects_by_handle = {obj['handle']: obj for obj in job['objects']}
    source_shape_index = {}
    for obj in job['objects']:
        entity = source.entitydb[obj['handle']]
        if entity.dxftype() == 'HATCH':
            polygons = [Polygon(closed_ring(px_to_cad(*point) for point in ring))
                        for ring in obj['loops']]
            source_shape_index[obj['handle']] = even_odd_geometry(polygons)
        else:
            source_shape_index[obj['handle']] = Polygon(
                closed_ring(px_to_cad(*point) for point in obj['loops'][0]))
    residuals, emitted, hole_counts, hatch_readbacks = [], {}, {}, {}
    for group in psd:
        if not group.is_group():
            continue
        kind = layer_for_group(group.name)
        if kind is None:
            continue
        dxf_layer = LAYERS[kind]
        for layer in group:
            if layer.kind != 'shape' or not layer.vector_mask:
                raise ValueError(f'Editable vector shape expected in {group.name}/{layer.name}.')
            handle = layer.name.split(' ', 1)[0]
            obj = objects_by_handle.get(handle)
            if obj is None or obj['group'] != kind:
                raise ValueError(f'No matching source CAD object for PSD layer {layer.name}.')
            loops = [ring_from_shape(contour) for contour in layer.vector_mask.paths]
            polys = [Polygon(ring) for ring in loops if len(ring) >= 3]
            if len(polys) != len(loops):
                raise ValueError(f'Invalid region topology in PSD layer {layer.name}.')
            source_geom = source_shape_index[handle]
            painted = even_odd_geometry(polys)
            pixel_error = painted.hausdorff_distance(source_geom) * pixels_per_unit
            reverse_error = source_geom.hausdorff_distance(painted) * pixels_per_unit
            residual = max(pixel_error, reverse_error)
            residuals.append({'handle': handle, 'group': kind,
                              'symmetric_boundary_residual_px': residual})
            emitted[handle] = 0
            result_polys = [painted] if painted.geom_type == 'Polygon' else list(painted.geoms)
            hole_counts[handle] = sum(len(poly.interiors) for poly in result_polys)
            attrs = {'layer': dxf_layer, 'color': style_colors[dxf_layer]}
            if hole_counts[handle]:
                hatch = msp.add_hatch(dxfattribs=attrs)
                hatch.set_solid_fill(color=style_colors[dxf_layer], style=0)
                for polygon in result_polys:
                    hatch.paths.add_polyline_path(polygon.exterior.coords, flags=1)
                    for inner in polygon.interiors:
                        hatch.paths.add_polyline_path(inner.coords, flags=0)
                hatch.set_xdata('LANDSCAPE_PSD', [(1000, handle), (1000, group.name),
                                                  (1000, layer.name)])
                hatch_readbacks[handle] = len(hatch.paths)
                emitted[handle] = 1
            else:
                for polygon in result_polys:
                    boundary = msp.add_lwpolyline(polygon.exterior.coords, close=True, dxfattribs=attrs)
                    boundary.set_xdata('LANDSCAPE_PSD', [(1000, handle), (1000, group.name),
                                                         (1000, layer.name)])
                    emitted[handle] += 1
    if set(emitted) != set(objects_by_handle):
        missing = sorted(set(objects_by_handle) - set(emitted))
        raise ValueError(f'PSD layer handles missing from reconstruction: {missing}.')

    tree_records = get_tree_paths(psd, job['native_control_name'], width, height,
                                  job['trees'])
    source_trees = {tree['handle']: tree for tree in job['trees']}
    if len(tree_records) != len(source_trees):
        raise ValueError(f'Tree path count mismatch: PSD {len(tree_records)}, CAD {len(source_trees)}.')
    tree_offsets, tree_handles = [], set()
    for record, tree in zip(tree_records, job['trees']):
        if len(record) != 3:
            raise ValueError(f'Expected three-knot CAD center path for {tree["handle"]}.')
        east, center, north = (px_to_cad(*point) for point in record)
        src_x, src_y = tree['source_center']
        source_radius = tree['r'] / pixels_per_unit
        dx, dy = center[0] - src_x, center[1] - src_y
        radius_px = max(math.dist(center, east), math.dist(center, north)) * pixels_per_unit
        radius_px_error = abs(radius_px - tree['r'])
        offset_px = math.hypot(dx, dy) * pixels_per_unit
        circle = msp.add_circle(center, source_radius, dxfattribs={'layer': 'L-TREE', 'color': 3})
        circle.set_xdata('LANDSCAPE_PSD', [(1000, tree['handle']),
                                           (1000, 'source center locator')])
        tree_handles.add(tree['handle'])
        tree_offsets.append({'handle': tree['handle'], 'center_residual_px': offset_px,
                             'radius_residual_px': radius_px_error})
    if tree_handles != set(source_trees):
        raise ValueError('Tree source ID set does not match the PSD locator set.')

    frame = source.entitydb[job['frame_handles'][0]]
    left, top = min(x for x, _ in frame.get_points('xy')), max(y for _, y in frame.get_points('xy'))
    doc.set_modelspace_vport(height=height / pixels_per_unit, center=(left, top))
    doc.saveas(target)

    readback = ezdxf.readfile(target)
    audit = readback.audit()
    saved = readback.modelspace()
    counts = {handle: 0 for handle in emitted}
    dxf_shapes = {handle: [] for handle in emitted}
    for handle in emitted:
        for entity in saved:
            data = entity.get_xdata('LANDSCAPE_PSD') if entity.xdata else None
            if data and data[0].value == handle:
                counts[handle] += 1
                if entity.dxftype() == 'HATCH':
                    for boundary in entity.paths.rendering_paths(entity.dxf.hatch_style):
                        value = ezpath.from_hatch_boundary_path(
                            boundary, entity.ocs(), elevation=entity.dxf.elevation.z)
                        for subpath in value.sub_paths() if value.has_sub_paths else [value]:
                            points = [(float(v.x), float(v.y)) for v in subpath.flattening(0.0001)]
                            if len(points) >= 3:
                                dxf_shapes[handle].append(Polygon(closed_ring(points)))
                else:
                    points = list(entity.get_points('xy'))
                    if len(points) >= 3:
                        dxf_shapes[handle].append(Polygon(closed_ring(points)))
    trees_read = [entity for entity in saved if entity.dxf.layer == 'L-TREE']
    if counts != emitted or len(trees_read) != len(source_trees):
        raise ValueError('DXF readback is missing keyed editable objects.')
    dxf_residuals = {}
    for handle, shapes in dxf_shapes.items():
        dxf_residuals[handle] = even_odd_geometry(shapes).hausdorff_distance(
            source_shape_index[handle]) * pixels_per_unit
    max_region_error = max(v['symmetric_boundary_residual_px'] for v in residuals)
    max_tree_error = max(v['center_residual_px'] for v in tree_offsets)
    if max_region_error > 0.15:
        raise ValueError(f'PSD region geometry differs from source CAD beyond 0.15 px ({max_region_error:.3f}).')
    if max_tree_error > 0.15:
        raise ValueError(f'PSD tree centers differ from CAD beyond 0.15 px ({max_tree_error:.3f}).')
    max_dxf_error = max(dxf_residuals.values())
    if max_dxf_error > 0.05:
        raise ValueError(f'Saved DXF differs from source CAD beyond 0.05 px ({max_dxf_error:.3f}).')
    preview = Image.open(job['preview']).convert('RGBA')
    overlay = Image.new('RGBA', preview.size)
    pen = ImageDraw.Draw(overlay)

    def canvas_point(point_value):
        return (float(point_value[0]) * sx + tx, float(point_value[1]) * sy + ty)

    for entity in saved:
        if entity.dxf.layer not in (set(LAYERS.values()) | {'L-TREE'}):
            continue
        if entity.dxftype() == 'CIRCLE':
            cx, cy = canvas_point(entity.dxf.center)
            radius = entity.dxf.radius * pixels_per_unit
            pen.ellipse((cx-radius, cy-radius, cx+radius, cy+radius),
                        outline=(0, 143, 177, 235), width=2)
        elif entity.dxftype() == 'HATCH':
            for boundary in entity.paths.rendering_paths(entity.dxf.hatch_style):
                value = ezpath.from_hatch_boundary_path(
                    boundary, entity.ocs(), elevation=entity.dxf.elevation.z)
                for subpath in value.sub_paths() if value.has_sub_paths else [value]:
                    points = [canvas_point(v) for v in subpath.flattening(0.0001)]
                    if len(points) >= 3:
                        pen.line(points + [points[0]], fill=(0, 143, 177, 220), width=2)
        elif entity.dxftype() == 'LWPOLYLINE':
            points = [canvas_point(point_value) for point_value in entity.get_points('xy')]
            if len(points) >= 3:
                if entity.closed:
                    points.append(points[0])
                pen.line(points, fill=(0, 143, 177, 220), width=2)
    overlay_path = output / 'CAD读回叠加.png'
    Image.alpha_composite(preview, overlay).save(overlay_path)
    native_autocad = None
    if args.verify_autocad:
        expected_native = {
            'LWPOLYLINE': sum(1 for e in saved if e.dxftype() == 'LWPOLYLINE'),
            'HATCH': sum(1 for e in saved if e.dxftype() == 'HATCH'),
            'CIRCLE': sum(1 for e in saved if e.dxftype() == 'CIRCLE'),
        }
        native_autocad = verify_with_autocad(target, expected_native, args.accoreconsole)
    report = {
        'source_psd': str(args.psd.resolve()), 'source_dxf': str(args.source_dxf.resolve()),
        'psd_sha256': digest(args.psd), 'dxf_sha256': digest(target),
        'document_pixels': [width, height], 'dpi': job['dpi'], 'cad_unit': 'm',
        'pixel_to_cad': job['pixel_to_cad'], 'editable_region_objects': len(emitted),
        'editable_tree_centers': len(tree_offsets), 'hatch_objects_with_holes':
            sum(1 for n in hole_counts.values() if n),
        'hatch_boundaries_by_source_handle': hatch_readbacks,
        'max_region_symmetric_boundary_residual_px': max(
            value['symmetric_boundary_residual_px'] for value in residuals),
        'max_tree_center_residual_px': max(value['center_residual_px'] for value in tree_offsets),
        'max_tree_radius_residual_px': max(value['radius_residual_px'] for value in tree_offsets),
        'max_saved_dxf_boundary_residual_px': max_dxf_error,
        'saved_dxf_boundary_residuals_px': dxf_residuals,
        'dxf_readback_audit': {'errors': len(audit.errors), 'fixes': len(audit.fixes)},
        'native_autocad_audit': native_autocad,
        'cad_readback_overlay': str(overlay_path.resolve()),
        'readback_entity_counts': {'regions': len(counts), 'tree_circles': len(trees_read)},
        'unused_decoration_in_source_dxf': True,
        'limitations': ['Stylistic PSD canopies do not determine tree species or nursery stock size.',
                        'Roads and paving are reconstructed where source PSD vector fills exist.',
                        'Local WCS is retained without a survey control transformation.'],
        'regions': residuals, 'tree_centers': tree_offsets,
    }
    (output / '逆向验收.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), 'utf-8')
    summary = {key: report[key] for key in ('editable_region_objects',
                                            'editable_tree_centers',
                                            'max_region_symmetric_boundary_residual_px',
                                            'max_tree_center_residual_px',
                                            'max_tree_radius_residual_px')}
    if native_autocad is not None:
        summary['native_autocad_audit'] = native_autocad
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
