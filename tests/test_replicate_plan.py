import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw
from psd_tools import PSDImage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from landscape_cli import call_tool
from plan_pixel_roles import IDS, segment
from replicate_plan import replicate
from select_landscape_style import image_features, load_profiles, match_image_styles


class PlanRecognitionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.out = self.folder / "output"

    def test_gallery_content_after_resize_and_jpeg_recompression(self):
        profiles = load_profiles(ROOT / "references/style-profiles.json")
        for profile in profiles["profiles"]:
            with self.subTest(profile=profile["id"]):
                sample = ROOT / "assets/style-previews" / (profile["id"] + ".png")
                target = self.folder / "renamed.jpg"
                with Image.open(sample) as image:
                    image.convert("RGB").resize((360, 216)).save(target, quality=72)
                ranked = match_image_styles(image_features(target), profiles)
                self.assertEqual(ranked[0]["id"], profile["id"])

    def test_transparency_placement_and_disjoint_objects(self):
        source = self.folder / "彩平.png"
        plan = Image.new("RGBA", (440, 260))
        pen = ImageDraw.Draw(plan)
        pen.rectangle((20, 15, 400, 235), fill="#B6CB82")
        pen.rectangle((30, 80, 390, 103), fill="#C09968")
        pen.rectangle((42, 129, 120, 184), fill="#DBDBDB")
        pen.rectangle((190, 124, 387, 219), fill=(36, 140, 204, 130))
        pen.rectangle((210, 149, 229, 168), fill=(0, 0, 0, 0))
        for x in (60, 130, 200):
            pen.ellipse((x, 25, x + 40, 65), fill="#456831")
        plan.save(source)
        result = call_tool("landscape_replicate_plan", {"source": str(source), "output": str(self.out)})
        self.assertEqual(result["verification"], "visible_rgba_exact")
        with Image.open(self.out / "roles.png") as roles:
            for x, y, role in ((30, 28, "lawn"), (311, 97, "path"), (80, 40, "tree"),
                               (80, 147, "building"), (366, 145, "water")):
                self.assertEqual(roles.getpixel((x, y)), IDS[role])
            self.assertEqual(roles.getpixel((214, 151)), 0)
        psd = PSDImage.open(self.out / result["editable"])
        self.assertEqual(sum(layer.name.startswith("树冠候选 ") for layer in psd), 3)
        canvas = Image.new("RGBA", plan.size)
        for layer in psd:
            canvas.alpha_composite(layer.topil(), dest=layer.bbox[:2])
        self.assertEqual(canvas.tobytes(), plan.tobytes())
        with self.assertRaises(FileExistsError):
            replicate(source, self.out)

    def test_native_copy_group_evidence_hidden_shadow_and_unnamed_pixels(self):
        source = self.folder / "原板.psd"
        doc = PSDImage.new("RGBA", (300, 260))
        group = doc.create_group()
        group.name = "乔木"
        group.create_pixel_layer(Image.new("RGBA", (40, 40), "olive"), name="Layer 1", left=25, top=70)
        shadow = group.create_pixel_layer(Image.new("RGBA", (40, 40), "black"))
        shadow.name = "树冠投影"
        shadow.visible = False
        doc.create_pixel_layer(Image.new("RGBA", (100, 54), "#379BB8"), name="Layer 2")
        doc.save(source)
        report = replicate(source, self.out)
        self.assertEqual((self.out / report["editable"]).read_bytes(), source.read_bytes())
        details = report["source_layers"]
        self.assertEqual(details["visible_asset_roles"], {"tree": 1, "water": 1})
        assets = json.loads((self.out / details["assets"]).read_text("utf-8"))["assets"]
        self.assertEqual([(item["role"], item["role_basis"]) for item in assets],
                         [("tree", "parent_group"), ("shadow", "layer_name"), ("water", "pixel_candidate")])
        self.assertEqual(assets[0]["pixel_bbox"], [25, 70, 65, 110])
        self.assertTrue(all((self.out / details["assets"]).parent.joinpath(row["file"]).is_file() for row in assets))

    def test_merged_only_psd_splits_and_blank_alpha_does_not_publish(self):
        source = self.folder / "flat.psd"
        plan = Image.new("RGB", (120, 80), "#AAC883")
        ImageDraw.Draw(plan).rectangle((70, 0, 119, 79), fill="#318FCC")
        PSDImage.frompil(plan).save(source)
        result = replicate(source, self.out)
        self.assertEqual(result["mode"], "pixel_layers")
        self.assertEqual(set(result["visual_roles"]), {"water", "lawn"})
        transparent = self.folder / "empty.png"
        Image.new("RGBA", (30, 30)).save(transparent)
        with self.assertRaisesRegex(ValueError, "No visible"):
            replicate(transparent, self.folder / "failed")
        self.assertFalse((self.folder / "failed").exists())

    def test_colored_surface_is_not_a_flowering_tree(self):
        plan = Image.new("RGBA", (600, 460), "white")
        ImageDraw.Draw(plan).rectangle((100, 120, 450, 300), fill="#C0557F")
        self.assertNotIn(IDS["tree"], segment(plan))

    def test_style_transfer_uses_target_layout_and_keeps_unmatched_marks(self):
        reference = self.folder / "reference.png"
        plan = Image.new("RGB", (240, 160), "#BCCD8A")
        ImageDraw.Draw(plan).rectangle((121, 0, 239, 159), fill="#508AAD")
        ImageDraw.Draw(plan).line((120, 0, 120, 159), fill="white")
        plan.save(reference)
        target = self.folder / "target.png"
        drawing = Image.new("RGBA", (320, 240), "#96B250")
        pen = ImageDraw.Draw(drawing)
        pen.rectangle((0, 0, 319, 88), fill="#228BAF")
        pen.rectangle((30, 150, 145, 186), fill="#D84A67")
        pen.rectangle((270, 150, 300, 210), fill=(0, 0, 0, 0))
        drawing.save(target)
        report = call_tool("landscape_replicate_plan", dict(source=str(reference), target=str(target), output=str(self.out)))
        self.assertEqual(report["mode"], "style_transfer")
        measured = json.loads((self.out / "appearance.json").read_text("utf-8"))
        self.assertEqual(measured["shoreline"]["target_width_px"], 1)
        self.assertEqual(set(measured["matched"]), {"water", "lawn"})
        with Image.open(self.out / "preview.png") as output:
            self.assertEqual(output.size, drawing.size)
            self.assertEqual(output.getpixel((10, 20)), (80, 138, 173, 255))
            self.assertEqual(output.getpixel((260, 100)), (188, 205, 138, 255))
            self.assertEqual(output.getpixel((40, 160)), drawing.getpixel((40, 160)))
            self.assertEqual(output.getchannel("A").tobytes(), drawing.getchannel("A").tobytes())
