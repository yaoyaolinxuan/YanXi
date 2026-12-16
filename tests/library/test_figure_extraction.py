import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import fitz
from PIL import Image

from backend.library.figure_extraction import (
    discover_figures, extract_figure_region, extract_figures, extract_selected_figure,
)


class FigureExtractionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pdf = self.root / "paper.pdf"
        self.output = self.root / "figures"

    def test_vector_and_raster_columns_are_independent(self):
        with fitz.open() as document:
            page = document.new_page(width=500, height=550)
            page.insert_text((35, 35), "This paragraph refers to Fig. 3 in the running text.")
            page.draw_rect((40, 70, 215, 190), color=(0, 0, 0), fill=(0.9, 0.8, 0.8))
            page.insert_text((60, 140), "Editable label")
            photo = io.BytesIO()
            Image.new("RGB", (40, 30), "navy").save(photo, "PNG")
            page.insert_image((285, 70, 460, 190), stream=photo.getvalue())
            page.insert_text((40, 209), "Fig. 1. A vector panel.")
            page.insert_text((285, 209), "Figure 2: A bitmap panel.")
            page.insert_text((35, 315), "Table 1: An unrelated table.")
            page.draw_rect((35, 324, 215, 400), color=(0, 0, 0))
            document.save(self.pdf)
        manifest = extract_figures(self.pdf, self.output)
        first, second = manifest["figures"]
        self.assertEqual((first["label"], second["label"]), ("Figure 1", "Figure 2"))
        self.assertLess(first["bbox"][2], 0.5)
        self.assertGreater(second["bbox"][0], 0.5)
        self.assertTrue(first["editable"])
        self.assertFalse(second["editable"])
        svg = ElementTree.parse(self.output / first["svg_file"])
        shape, = svg.findall(".//*[@data-edit-kind='shape']")
        self.assertEqual(shape.tag.rsplit("}", 1)[-1], "path")
        label, = svg.findall(".//*[@data-edit-kind='text']")
        self.assertEqual(label.text, "Editable label")
        image = ElementTree.parse(self.output / second["svg_file"])
        self.assertIsNotNone(image.find(".//*[@data-edit-kind='image']"))
        self.assertEqual(manifest, extract_figures(self.pdf, self.output))
        with Image.open(self.output / first["image_file"]) as preview:
            self.assertEqual(preview.info["Source page"], "1")
            self.assertEqual(preview.info["Caption"], "Fig. 1. A vector panel.")

    def test_manual_crop_uses_rotated_viewport_coordinates(self):
        with fitz.open() as document:
            page = document.new_page(width=200, height=300)
            page.draw_rect((30, 190, 90, 260), fill=(0, 1, 0))
            page.insert_text((36, 222), "Rotate")
            page.insert_text((120, 90), "Outside")
            page.set_rotation(90)
            document.save(self.pdf)
        self.assertEqual(extract_figures(self.pdf, self.output)["figures"], [])
        figure = extract_figure_region(self.pdf, self.output, 1, [0.1, 0.1, 0.4, 0.5])
        with Image.open(self.output / figure["image_file"]) as preview:
            red, green, blue = preview.getpixel((preview.width // 2, preview.height // 2))
            self.assertGreater(green, max(red, blue))
        svg = (self.output / figure["svg_file"]).read_text(encoding="utf-8")
        self.assertIn("Rotate", svg)
        self.assertNotIn("Outside", svg)
        self.assertEqual(figure, extract_figure_region(self.pdf, self.output, 1, figure["bbox"]))
        with self.assertRaises(ValueError):
            extract_figure_region(self.pdf, self.output, 1, [0, 0.4, 0.4, 0.4])

    def test_caption_on_next_page_preserves_both_source_pages(self):
        with fitz.open() as document:
            page = document.new_page(width=400, height=500)
            page.draw_rect((30, 330, 360, 485), fill=(0.65, 0.82, 0.45))
            page.insert_text((40, 400), "Figure illustration")
            page = document.new_page(width=400, height=500)
            page.insert_text((30, 62), "Figure 1: A caption on the next page.")
            document.save(self.pdf)
        figure, = extract_figures(self.pdf, self.output)["figures"]
        self.assertEqual((figure["page"], figure["caption_page"]), (1, 2))
        self.assertGreater(figure["bbox"][1], 0.60)

    def test_cache_recovers_missing_assets_and_ids_follow_pdf_versions(self):
        with fitz.open() as document:
            page = document.new_page(width=300, height=300)
            page.draw_rect((40, 90, 240, 190), fill=(0.4, 0.6, 0.2))
            page.insert_text((40, 70), "Figure 1: Caption above the graphic.")
            document.save(self.pdf)
        first, = extract_figures(self.pdf, self.output)["figures"]
        manual = extract_figure_region(self.pdf, self.output, 1, first["bbox"])
        asset = self.output / first["image_file"]
        asset.unlink()
        self.assertEqual(extract_figures(self.pdf, self.output)["figures"], [first])
        self.assertTrue(asset.is_file())
        self.assertTrue((self.output / manual["svg_file"]).is_file())
        with fitz.open(self.pdf) as document:
            document[0].insert_text((40, 270), "Updated edition")
            document.saveIncr()
        second, = extract_figures(self.pdf, self.output)["figures"]
        self.assertNotEqual(second["id"], first["id"])
        self.assertTrue(asset.is_file())

    def test_discovery_does_not_render_and_selection_only_renders_one_figure(self):
        with fitz.open() as document:
            for number in (1, 2):
                page = document.new_page(width=300, height=300)
                page.draw_rect((0, 80, 240, 160), fill=(0.4, 0.6, 0.2))
                page.insert_text((40, 180), f"Figure {number}: A chart on page {number}.")
            document.save(self.pdf)
        with patch("backend.library.figure_extraction.render_svg") as render:
            candidates = discover_figures(self.pdf)["figures"]
            render.assert_not_called()
        first, selected = candidates
        self.assertEqual(selected["bbox"][0], 0)
        self.assertNotIn("image_file", selected)
        self.assertNotIn("svg_file", selected)
        self.assertFalse(self.output.exists())
        figure = extract_selected_figure(self.pdf, self.output, selected)
        self.assertEqual(figure["id"], selected["id"])
        self.assertEqual(sorted(file.name for file in self.output.iterdir()), [
            figure["id"] + ".json", figure["image_file"], figure["svg_file"],
        ])
        self.assertFalse((self.output / (first["id"] + ".svg")).exists())
        with patch("backend.library.figure_extraction.render_svg") as render:
            self.assertEqual(extract_selected_figure(self.pdf, self.output, selected), figure)
            render.assert_not_called()
        with self.assertRaises(ValueError):
            extract_selected_figure(self.pdf, self.output, dict(selected, page=1))

    def test_visible_unsupported_graphic_falls_back_to_the_preview_as_a_bitmap_layer(self):
        with fitz.open() as document:
            page = document.new_page(width=300, height=300)
            page.draw_rect((40, 80, 240, 160), fill=(0.4, 0.6, 0.2))
            document.save(self.pdf)
        empty_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 300"/>'
        with patch.object(fitz.Page, "get_svg_image", return_value=empty_svg):
            figure = extract_figure_region(self.pdf, self.output, 1, [0.1, 0.1, 0.9, 0.6])
            white = extract_figure_region(self.pdf, self.output, 1, [0.1, 0.7, 0.9, 0.9])
        self.assertEqual(figure["content_kind"], "raster")
        self.assertFalse(figure["editable"])
        self.assertEqual(figure["object_counts"]["image"], 1)
        svg = ElementTree.parse(self.output / figure["svg_file"])
        image, = svg.findall(".//*[@data-edit-kind='image']")
        href = image.get("{http://www.w3.org/1999/xlink}href")
        self.assertTrue(href.startswith("data:image/png;base64,"))
        self.assertEqual(base64.b64decode(href.split(",", 1)[1]), (self.output / figure["image_file"]).read_bytes())
        self.assertEqual(white["content_kind"], "empty")
        self.assertFalse(white["editable"])


if __name__ == "__main__":
    unittest.main()
