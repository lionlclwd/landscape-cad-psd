import io
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plan_pixel_roles import IDS, segment
from replicate_plan import replicate
from psd_tools import PSDImage


class PlaySurfacePixelTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)

    @staticmethod
    def fixture(rectangular=False):
        rng = np.random.default_rng(42)
        height, width = 220, 360
        y, x = np.mgrid[:height, :width]
        pixels = np.empty((height, width, 3), dtype=np.uint8)
        pixels[:] = (132, 160, 104)

        drawing = Image.fromarray(pixels)
        painter = ImageDraw.Draw(drawing)
        painter.rectangle((5, 25, 35, 195), fill="#CF7258")
        painter.rectangle((325, 25, 355, 195), fill="#CF7258")
        pixels = np.asarray(drawing).copy()

        fine = rng.normal(0, 9, (height, width))
        relief = ndi.gaussian_filter(rng.normal(0, 14, (height, width)), 2)
        sand = ((x - 95) / 44) ** 2 + ((y - 110) / 44) ** 2 <= 1
        if rectangular:
            sand = (abs(x - 95) <= 40) & (abs(y - 110) <= 30)
        sand_rgb = np.array((211, 183, 144)) + fine[sand, None] + relief[sand, None]
        pixels[sand] = np.clip(sand_rgb, 0, 255).astype(np.uint8)

        water = ((x - 262) / 56) ** 2 + ((y - 110) / 39) ** 2 <= 1
        waves = 17 * np.sin((y - 110) * 2 * np.pi / 8) + rng.normal(0, 1.3, (height, width))
        colors = (34, 130, 190)
        for channel, color in enumerate(colors):
            pixels[:, :, channel][water] = np.clip(color + waves[water], 0, 255).astype(np.uint8)
        return Image.fromarray(pixels)

    def test_sandpit_and_pool_survive_jpeg_with_surrounding_play_surface(self):
        original = self.fixture()
        stream = io.BytesIO()
        original.save(stream, format="JPEG", quality=78)
        compressed = Image.open(stream).convert("RGBA")

        original_roles = segment(original.convert("RGBA"))
        jpeg_roles = segment(compressed)
        self.assertEqual(original_roles[110, 95], IDS["sandpit"])
        self.assertEqual(original_roles[110, 262], IDS["wading_pool"])
        self.assertEqual(jpeg_roles[110, 95], IDS["sandpit"])
        self.assertEqual(jpeg_roles[110, 262], IDS["wading_pool"])
        self.assertNotEqual(jpeg_roles[40, 172], IDS["sandpit"])
        self.assertNotEqual(jpeg_roles[40, 172], IDS["wading_pool"])

    def test_flat_sports_field_and_water_do_not_become_sand_or_pool(self):
        image = Image.new("RGB", (320, 180), "#5A8E52")
        drawing = ImageDraw.Draw(image)
        drawing.rectangle((155, 20, 175, 155), fill="#CF7258")
        drawing.rectangle((20, 20, 150, 160), fill="#258CC3")
        drawing.ellipse((180, 35, 290, 145), fill="#258CC3")
        roles = segment(image.convert("RGBA"))
        self.assertFalse(np.any(roles == IDS["sandpit"]))
        self.assertFalse(np.any(roles == IDS["wading_pool"]))

    def test_plain_plan_does_not_trigger_play_surface_candidates(self):
        image = Image.new("RGB", (240, 160), "#78A658")
        ImageDraw.Draw(image).rectangle((20, 25, 110, 130), fill="#C8AD83")
        ImageDraw.Draw(image).rectangle((115, 25, 150, 130), fill="#CF7258")
        roles = segment(image.convert("RGBA"))
        self.assertFalse(np.any(roles == IDS["sandpit"]))
        self.assertFalse(np.any(roles == IDS["wading_pool"]))

    def test_rectangle_and_island_in_editable_raster_output(self):
        image = self.fixture(rectangular=True)
        ImageDraw.Draw(image).ellipse((252, 100, 272, 120), fill="#B6CB82")
        target = self.folder / "playground.png"
        image.save(target)
        output = self.folder / "raster-output"
        result = replicate(target, output)
        self.assertEqual(result["verification"], "visible_rgba_exact")
        with Image.open(output / "roles.png") as roles:
            self.assertEqual(roles.getpixel((95, 110)), IDS["sandpit"])
            self.assertEqual(roles.getpixel((230, 110)), IDS["wading_pool"])
            self.assertNotEqual(roles.getpixel((262, 110)), IDS["wading_pool"])
        names = {layer.name for layer in PSDImage.open(output / result["editable"])}
        self.assertIn("游戏沙坑候选", names)
        self.assertIn("儿童戏水池候选", names)
