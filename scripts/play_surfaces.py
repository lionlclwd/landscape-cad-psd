"""Editable play surface details, with the selected board's water sample underneath."""
import hashlib

import numpy as np
from PIL import Image, ImageFilter

from activity_palettes import face_evidence, play_surface
from site_light import mask_for
from trained_plan_assets import bbox, layer_record


TEXTURES = {'sandpit': '游戏沙坑 · 细砂', 'wading_pool': '儿童戏水池 · 浅水波光',
            'splash_pad': '旱喷 · 湿区防滑面', 'elastic': '儿童活动区 · 弹性颗粒'}


def add_pool_sample(cfg, geom, selection):
    if not any(play_surface(face_evidence(obj)) == 'wading_pool'
               for group in ('paving', 'landscape', 'extra') for obj in geom.get(group, [])):
        return
    roles = selection.get('roles', {})
    role = 'PARK-WATER' if 'PARK-WATER' in roles else 'WATER'
    asset = roles.get(role, {}).get('tile')
    rule = dict(name='儿童戏水池水面', groups=['activities'], play_surface='wading_pool',
                layout='tile', display_repeat_m=5, opacity=.78, case_role=role)
    if not asset:
        candidates = selection.get('profile_materials', {}).get('water')
        if not candidates:
            return
        asset = candidates[0]
        rule['native_material_role'] = 'water'
    cfg['training']['surfaces'].append(dict(rule, asset=asset))


def texture_pixels(mask, surface, ppm, seed):
    """Paper-scale stipple and relief. Spacing is graphic, not a material specification."""
    rng = np.random.default_rng(seed)
    w, h = mask.size
    grain = rng.standard_normal((h, w), dtype=np.float32)
    if surface in ('sandpit', 'wading_pool'):
        width = max(2, round(w / max(3, ppm * .42)))
        height = max(2, round(h / max(3, ppm * .32)))
        noise = Image.fromarray(rng.standard_normal((height, width), dtype=np.float32))
        relief = np.asarray(noise.resize((w, h), Image.Resampling.BICUBIC))
        edge = 1 - np.asarray(mask.filter(ImageFilter.GaussianBlur(max(1, ppm * .12)))) / 255
        if surface == 'sandpit':
            strength = 27 * grain + 19 * relief - 215 * edge
            dark, light = (140, 90, 45), (255, 249, 221)
        else:
            y, x = np.ogrid[:h, :w]
            phase = (y + .12 * x) / max(1, ppm * .058) + 2.6 * relief
            glint = np.maximum(np.cos(phase), 0) ** 6
            strength = 72 * glint + 14 * relief + 128 * edge - 9
            dark, light = (28, 101, 132), (230, 254, 255)
    else:
        strength = grain * (32 if surface == 'elastic' else 18)
        dark, light = (42, 47, 50), (255, 253, 239)
    pixels = np.empty((h, w, 4), dtype=np.uint8)
    pixels[:, :, :3] = np.where((strength > 0)[:, :, None], np.uint8(light), np.uint8(dark))
    pixels[:, :, 3] = np.where(np.asarray(mask), np.minimum(130, np.abs(strength)), 0)
    return Image.fromarray(pixels)


def play_texture_layers(geom, ppm, out):
    faces = geom.get('activities', [])
    barriers = [obj for group in ('court_base', 'hardscape_paving', 'walls', 'wall_tops', 'rocks', 'planter_rims')
                for obj in geom.get(group, [])]
    layers = []
    for index, face in enumerate(faces):
        surface = face.get('play_surface')
        if not surface or 'locked_color' in face:
            continue
        box = bbox(face['loops'])
        mask = mask_for([face], faces[index+1:] + barriers, box)
        if not mask.getbbox():
            continue
        inset = mask.filter(ImageFilter.MinFilter(3))
        if inset.getbbox():
            mask = inset
        handle = face['name'].split()[0]
        seed = int.from_bytes(hashlib.sha256(handle.encode()).digest()[:4], 'big')
        texture = texture_pixels(mask, surface, ppm, seed)
        if texture.getbbox():
            item = layer_record(texture, box, out / f'play-{index}.png', handle + ' ' + TEXTURES[surface])
            layers.append(dict(item, play_surface=surface))
    return layers
