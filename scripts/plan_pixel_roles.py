"""Identify visual candidates for editing colored landscape plans."""
from __future__ import annotations

import numpy as np
from PIL import Image
from scipy import ndimage as ndi


# The same IDs drive the masks, the review legend and the Photoshop stack.
ROLES = {
    "background": ("纸底与浅色背景", "#F1EEE8"),
    "water": ("水面候选", "#409ED7"),
    "lawn": ("草坪候选", "#BDD772"),
    "groundcover": ("灌木与地被候选", "#659D50"),
    "paving": ("灰色铺装候选", "#B4B7BB"),
    "warm_paving": ("暖色铺地与木作候选", "#D4A66C"),
    "path": ("道路与带状铺地候选", "#8F8DAD"),
    "building": ("建筑屋面候选", "#EFE1BD"),
    "tree": ("树冠候选", "#145D42"),
    "accent": ("花色与彩色场地待核", "#DF7393"),
    "linework": ("线稿与深色细节", "#30373F"),
    "unclassified": ("其他待核", "#9C79B2"),
    "sandpit": ("游戏沙坑候选", "#F6BB4C"),
    "wading_pool": ("儿童戏水池候选", "#11CFD9"),
}
IDS = {name: index for index, name in enumerate(ROLES, start=1)}


def components(mask, minimum):
    labels, count = ndi.label(mask)
    if count:
        sizes = np.bincount(labels.ravel())
        for index, slices in enumerate(ndi.find_objects(labels), 1):
            if sizes[index] >= minimum:
                yield slices, labels[slices] == index, int(sizes[index])


def _shape_candidates(classes, mask, *, plants=False):
    # Keep actual component pixels, including internal holes. A rectangle alone
    # cannot separate a courtyard, roof, pale plaza or printed sheet margin.
    minimum = max(16, mask.size // 20000)
    for slices, region, count in components(mask, minimum):
        height, width = region.shape
        short, long = sorted((width, height))
        if short < 4 or count > mask.size * .35:
            continue
        fill = count / region.size
        aspect = long / short
        if plants:
            if aspect <= 1.55 and .43 <= fill <= .91:
                classes[slices][region] = IDS["tree"]
        elif aspect >= 4 and fill >= .55:
            classes[slices][region] = IDS["path"]
        elif aspect < 3 and fill > .88 and count >= 2 * minimum:
            rows, cols = slices
            if rows.start and cols.start and rows.stop < mask.shape[0] and cols.stop < mask.shape[1]:
                classes[slices][region] = IDS["building"]


def _play_surfaces(classes, rgb, hue, saturation, value, visible):
    """Require compact textured regions and adjacent play colors for raster candidates."""
    bright = (value > 120) & visible
    warm = ((hue < 35) & (saturation >= 110)) | ((hue > 175) & (saturation >= 58))
    blue = (hue > 110) & (hue < 166) & (saturation >= 85)
    colorful_paving = (warm | blue) & bright
    if np.count_nonzero(colorful_paving) < 24:
        return

    sand = ((hue >= 16) & (hue < 33) & (saturation >= 36)
            & (saturation < 110) & (value >= 145))
    pool = (hue >= 120) & (hue < 161) & (saturation >= 24) & (value >= 75)
    luminance = np.asarray(rgb.convert("L"), dtype=np.float32)
    local_mean = ndi.uniform_filter(luminance, 7)
    local_variance = ndi.uniform_filter(luminance * luminance, 7) - local_mean * local_mean
    pool &= local_variance > 4 ** 2

    for role, colors, adjacent_paving in (
        ("sandpit", sand, colorful_paving),
        ("wading_pool", pool, warm & bright),
    ):
        mask = ndi.uniform_filter((colors & visible).astype(np.float32), 3) > .55
        mask = ndi.binary_opening(mask, iterations=4)
        for slices, region, count in components(mask, max(180, mask.size // 8000)):
            short, long = sorted(region.shape)
            if (short < 14 or long > 3 * short or count > mask.size * .16
                    or count < region.size * .4):
                continue

            nearby = tuple(slice(max(0, part.start - short), part.stop + short) for part in slices)
            adjacent_count = np.count_nonzero(adjacent_paving[nearby] & ~colors[nearby])
            if adjacent_count < count * .06:
                continue

            core = ndi.binary_erosion(region, iterations=4)
            if core.sum() < count * .3:
                continue

            patch = luminance[slices]
            horizontal = np.median(np.abs(ndi.sobel(patch, axis=1)[core]))
            vertical = np.median(np.abs(ndi.sobel(patch, axis=0)[core]))
            direction_ratio = vertical / max(1, horizontal)
            if role == "sandpit":
                relief = ndi.gaussian_filter(patch, 2)
                fine = (patch - relief)[core].std()
                broad = relief[core].std()
                if not (.6 < direction_ratio < 1.6 and 1 < fine < 15 and 1.5 < broad < 16):
                    continue
            else:
                if .77 < direction_ratio < 1.3 or max(horizontal, vertical) < 6:
                    continue
                # Keep coherent pool water where JPEG joins nearby blue paving.
                local_hue = hue[slices].astype(np.float32)
                local_value = value[slices].astype(np.float32)
                median_hue = np.median(local_hue[core])
                median_value = np.median(local_value[core])
                region &= np.abs(local_hue - median_hue) < 10
                region &= np.abs(local_value - median_value) < 38
                region &= ndi.binary_opening(region, iterations=2) | core

            keep = region & visible[slices] & (classes[slices] != IDS["linework"])
            classes[slices][keep] = IDS[role]


def segment(image):
    """Return disjoint role IDs at analysis resolution, keeping transparent pixels at zero."""
    rgb = image.convert("RGB")
    hue, saturation, value = np.asarray(rgb.convert("HSV")).transpose(2, 0, 1)
    red, green, blue = np.asarray(rgb, dtype=np.int16).transpose(2, 0, 1)
    visible = np.asarray(image.getchannel("A")) > 0
    result = np.full(value.shape, IDS["unclassified"], dtype=np.uint8)
    cool = (hue >= 115) & (hue <= 166) & (saturation >= 22) & (blue > red + 12)
    vegetation = (hue >= 35) & (hue < 115) & (saturation >= 22) & (green > blue + 10)
    warm = (hue >= 9) & (hue < 35) & (saturation >= 24) & (value > 82)
    gray = (saturation < 24) & (value > 70)
    paper = gray & (value >= 243)
    border = np.zeros_like(paper)
    border[[0, -1], :] = True
    border[:, [0, -1]] = True
    background = ndi.binary_propagation(border & paper & visible, mask=paper & visible)
    if background.sum() < max(4, value.size // 10000):
        background[:] = False
    result[gray] = IDS["paving"]
    result[background] = IDS["background"]
    result[warm] = IDS["warm_paving"]
    result[cool] = IDS["water"]
    result[vegetation] = IDS["lawn"]
    accent = ((hue < 9) | (hue > 166)) & (saturation >= 36) & visible
    result[accent] = IDS["accent"]
    result[value <= 70] = IDS["linework"]

    # Relative shade separates planting from lawns even in a muted palette.
    plants = vegetation & visible & (value > 70)
    brightness = value.astype(np.float32)
    size = max(3, min(13, min(value.shape) // 55) | 1)
    variance = ndi.uniform_filter(brightness**2, size) - ndi.uniform_filter(brightness, size)**2
    if background.sum() > value.size * .05:
        pale = gray & (value >= 215) & (variance < 12**2) & visible
        background |= ndi.binary_propagation(background, mask=pale)
        result[background] = IDS["background"]
    thin_white = paper & ~background & ~ndi.binary_opening(paper, iterations=2)
    result[thin_white] = IDS["linework"]
    if plants.any():
        light = float(np.percentile(value[plants], 80))
        dense = plants & ((value < light * .82) | (variance > 22**2))
        result[dense] = IDS["groundcover"]
        _shape_candidates(result, dense, plants=True)
        _shape_candidates(result, plants, plants=True)
    # Blossom symbols have a textured interior, unlike a solid sports surface.
    petals = accent & (variance > 14**2) & (value > 70)
    if petals.any():
        clusters = ndi.uniform_filter(petals.astype(np.float32), size + 4) > .19
        for slices, region, count in components(clusters, max(80, value.size // 3000)):
            short, long = sorted(region.shape)
            if long < 2 * short and .28 < count / region.size < .91:
                result[slices][region & accent[slices]] = IDS["tree"]
    _shape_candidates(result, gray & ~paper & ~background & visible)
    _shape_candidates(result, warm & visible)
    _shape_candidates(result, paper & ~background & ~thin_white & visible)
    _play_surfaces(result, rgb, hue, saturation, value, visible)
    result[~visible] = 0
    return result


def crown_masks(mask):
    """Find separated canopy cores inside a textured cluster and assign original pixels."""
    size = max(3, min(17, min(mask.shape) // 45) | 1)
    support = ndi.uniform_filter(mask.astype(np.float32), size) >= .28
    for slices, region, count in components(support, max(24, mask.size // 10000)):
        local = mask[slices] & ndi.binary_dilation(region, iterations=size // 2)
        if not local.any():
            continue
        distance = ndi.distance_transform_edt(np.pad(region, 1))[1:-1, 1:-1]
        peak = distance.max()
        maxima = (distance == ndi.maximum_filter(distance, max(5, int(peak)))) & (distance >= peak * .48)
        centers, number = ndi.label(maxima)
        if number < 2 or number > 12 or peak < 7 or count < 3.8 * peak**2:
            yield slices, local
            continue
        nearest = ndi.distance_transform_edt(~maxima, return_distances=False, return_indices=True)
        owner = centers[tuple(nearest)]
        for label in range(1, number + 1):
            yield slices, local & (owner == label)


def pixel_role(rgba):
    """Suggest a role only for a dominant, distinctive layer signal."""
    sample = rgba.copy() if max(rgba.size) <= 192 else rgba.resize(
        (max(1, round(192 * rgba.width / max(rgba.size))),
         max(1, round(192 * rgba.height / max(rgba.size)))), Image.Resampling.BOX)
    classes = segment(sample)
    counts = np.bincount(classes.ravel(), minlength=len(ROLES) + 1)
    total = int(counts[1:].sum())
    if total < 12:
        return None, 0
    index = int(counts[1:].argmax()) + 1
    fraction = round(float(counts[index]) / total, 3)
    role = list(ROLES)[index - 1]
    if role in ("lawn", "groundcover", "tree"):
        # A single cropped transparent round symbol often contains both light
        # and dark foliage. Measure its occupied box, not the whole canvas.
        left, top, right, bottom = sample.getchannel("A").getbbox()
        aspect = (right - left) / (bottom - top)
        fill = total / ((right - left) * (bottom - top))
        plant_count = sum(counts[IDS[name]] for name in ("tree", "groundcover", "lawn"))
        if .68 <= aspect <= 1.48 and .42 <= fill <= .91 and plant_count >= total * .7:
            return "tree", round(float(plant_count) / total, 3)
    if fraction >= .7 and role in ("water", "lawn", "groundcover", "tree", "warm_paving", "accent"):
        return role, fraction
    if fraction >= .85 and sample.getchannel("A").getextrema()[0] == 0:
        if role == "linework":
            return "dark_detail", fraction
        if role in ("paving", "background"):
            return "neutral_fill", fraction
    return None, 0
