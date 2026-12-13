"""Compare registered material windows in a Photoshop export and its project reference."""
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from board_patch import load_font
from trained_plan_assets import file_hash


def sample_window(image, center, width, output_width):
    x, y = center
    half = width / 2
    box = (x-half, y-half, x+half, y+half)
    if not (0 <= box[0] < box[2] <= image.width and 0 <= box[1] < box[3] <= image.height):
        raise ValueError(f'Material sample outside the image at {center}')
    return image.resize((output_width, output_width), Image.Resampling.LANCZOS, box)


def material_statistics(window):
    lum = window.convert('L')
    values = np.asarray(lum, dtype=np.float32)
    residual = values - np.asarray(lum.filter(ImageFilter.GaussianBlur(2)))
    return dict(rgb_median=np.median(np.asarray(window), axis=(0, 1)).round().astype(int).tolist(),
                luminance_p10_p90=np.percentile(values, [10, 90]).round(1).tolist(),
                fine_contrast_rms=round(float(np.sqrt(np.mean(residual**2))), 2))


def compare_materials(registration, preview, output):
    review = registration['presentation']['reference_review']
    reference = next((r for r in registration['library']['references'] if r['role'] == '用户指定风格'), None)
    if reference is None:
        raise ValueError('Material comparison requires a registered training.reference_image')
    if file_hash(reference['file']) != reference['sha256']:
        raise ValueError('The visual reference differs from the registered source')
    ratio = review['scale']
    if not math.isfinite(ratio) or ratio <= 0:
        raise ValueError('Reference-to-sheet viewing scale must be positive')
    factor, ox, oy = registration['source_to_sheet']
    rows = review['samples']
    side = 120
    cell = 186
    sheet = Image.new('RGB', (110 + cell*len(rows), 424), '#F5F4EE')
    draw = ImageDraw.Draw(sheet)
    font = load_font(17)
    ink = '#293B32'
    draw.text((14, 13), '材质对照', fill=ink, font=font)
    draw.text((14, 115), '意向图', fill=ink, font=font)
    draw.text((14, 303), '成稿', fill=ink, font=font)
    result = {}
    with Image.open(reference['file']) as original, Image.open(preview) as saved:
        images = original.convert('RGB'), saved.convert('RGB')
        for index, (name, sample) in enumerate(rows.items()):
            label = sample['label']
            left = 100 + index*cell
            draw.text((left, 13), label, fill=ink, font=font)
            sx, sy = sample['source_xy']
            target = (round(ox+factor*sx), round(oy+factor*sy))
            width = sample['measure_px']
            if not isinstance(width, int) or not 3 <= width <= side:
                raise ValueError('Invalid material measurement window for '+label)
            result[name] = dict(reference_xy=sample['reference_xy'], sheet_xy=target, measure_px=width)
            for image, center, scale, row, key in zip(images, (sample['reference_xy'], target),
                                                       (ratio, 1), (46, 236), ('reference', 'board')):
                window = sample_window(image, center, side/scale, side)
                # Statistics come from a clean central patch; the contact sheet retains its surroundings.
                start = (side-width)//2
                measured = window.crop((start, start, start+width, start+width))
                result[name][key] = material_statistics(measured)
                sheet.paste(window.resize((176, 176), Image.Resampling.LANCZOS), (left, row))
    sheet.save(output, quality=94, subsampling=0)
    return dict(reference_sha256=reference['sha256'], reference_to_sheet_scale=ratio,
                sheet=str(Path(output).resolve()), samples=result)
