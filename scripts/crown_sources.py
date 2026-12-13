"""Read the native compositing settings that are absent from RGBA cutouts."""
from collections import defaultdict
import hashlib
from pathlib import Path

import numpy as np
from PIL import Image
from psd_tools import PSDImage


def native_shadow(layer):
    effects=[e for e in layer.effects if e.enabled]
    if len(effects)!=1 or type(effects[0]).__name__!='DropShadow':
        raise ValueError('Expected one original drop shadow: '+layer.name)
    effect=effects[0]
    return dict(angle=effect.angle,distance=float(effect.distance),opacity=float(effect.opacity),
                noise=float(effect.noise),color=[round(effect.color[k]) for k in (b'Rd  ',b'Grn ',b'Bl  ')],
                size=float(effect.size),choke=float(effect.choke),blend=effect.blend_mode.value.decode().strip())


def read_source_layers(records, check_pixels=False):
    by_board=defaultdict(list)
    result={}
    for row in records:
        if row.get("source_kind") == "bundled_cutout":
            path = Path(row["file"])
            with path.open("rb") as stream:
                fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
            if fingerprint != row["png_sha256"]:
                raise ValueError("Bundled crown fingerprint changed: " + row["id"])
            with Image.open(path) as image:
                if image.format != "PNG" or list(image.size) != row["size_px"] or "A" not in image.getbands():
                    raise ValueError("Bundled cutout differs from the registered PNG: " + row["id"])
            result[row["id"]] = row["source_layer_opacity"]
            continue
        if row.get('source_kind')=='transparent_png':
            path=Path(row['source'])
            with path.open('rb') as stream:
                fingerprint=hashlib.file_digest(stream,'sha256').hexdigest()
            if path.resolve()!=Path(row['file']).resolve() or fingerprint!=row['png_sha256'] or fingerprint!=row['source_sha256']:
                raise ValueError('Original transparent PNG changed: '+row['id'])
            with Image.open(path) as original:
                if (original.format!='PNG' or list(original.size)!=row['size_px'] or
                        ('A' not in original.getbands() and 'transparency' not in original.info) or
                        original.convert('RGBA').getchannel('A').getextrema()!=(0,255)):
                    raise ValueError('Expected the registered crown size and real transparent background: '+row['id'])
            result[row['id']]=255
            continue
        by_board[row['source']].append(row)
    for path, motifs in by_board.items():
        board=PSDImage.open(path)
        channel_cache={}
        for row in motifs:
            indices=row.get('layer_path',[row.get('layer_index',0)])
            layer=board
            for index in indices:
                layer=layer[index]
                supported_shadow=(not layer.is_group() and row.get('source_shadow') and
                                  native_shadow(layer)==row['source_shadow'])
                if layer.has_mask() or layer.has_vector_mask() or (layer.has_effects() and not supported_shadow) or layer.clipping:
                    raise ValueError('Review the source mask, clipping or effects for '+row['id'])
                if layer.is_group() and (layer.opacity!=255 or layer.blend_mode.value not in (b'norm',b'pass')):
                    raise ValueError('Review the source group blending for '+row['id'])
            if layer.kind!='pixel' or layer.blend_mode.value!=b'norm' or layer.fill_opacity!=255:
                raise ValueError('Review source compositing for '+row['id'])
            if 'layer_id' in row and (layer.layer_id!=row['layer_id'] or not layer.is_visible() or
                                      layer.opacity!=row.get('layer_opacity',layer.opacity)):
                raise ValueError('Wrong source layer or compositing state for '+row['id'])
            if check_pixels:
                key=tuple(indices)
                if key not in channel_cache:
                    channel_cache[key]=layer.topil().convert('RGBA')
                x,y,r,b=row['bbox_px']
                source=channel_cache[key].crop((x-layer.left,y-layer.top,r-layer.left,b-layer.top))
                with Image.open(Path(row['file'])) as png:
                    stored=np.asarray(png.convert('RGBA'))
                actual=np.asarray(source)
                valid=stored[:,:,3]>0
                if 'layer_path' in row and not np.array_equal(actual[:,:,3],stored[:,:,3]):
                    raise ValueError('Source alpha differs from cutout '+row['id'])
                if not valid.any() or not np.array_equal(actual[valid],stored[valid]):
                    raise ValueError('Source RGBA differs from cutout '+row['id'])
            result[row['id']]=int(layer.opacity)
    return result
