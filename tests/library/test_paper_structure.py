import tempfile
import unittest
from pathlib import Path

import fitz

from backend.library import paper_structure
from backend.library.init_catalog import CatalogProblem


def document(*texts, sections=(), digest="f" * 64):
    return {
        "paper_id": "local:structure-example",
        "title": "River sampling methods",
        "document_id": digest,
        "pdf_url": "/api/library/documents/example/paper.pdf",
        "pages": [{"page": page, "text": text} for page, text in enumerate(texts, 1)],
        "sections": list(sections),
    }


class PaperStructureTest(unittest.TestCase):
    def test_printed_chinese_outline_preserves_hierarchy_and_excludes_other_matter(self):
        paper = document(
            "目录\n1 引言 .... 2\n2 测量方案 .... 3\n",
            "摘要\n这是摘要。\n\n1 引言\n测量有助于监测水质。",
            "2 测量方案\n本节说明抽样频率。\n\n2.1 测点分布\n测点位于河道两侧。",
            "3 结论\n实验验证了该测量方案。\n\n参考文献\n[1] 示例条目。\n\n4 补充分析\n补充数据说明。",
        )
        model = paper_structure.build_structure(paper, "paper_outline")
        steps = model["template"]["steps"]
        self.assertEqual([(step["heading"], step["number"], step["level"], step["page"]) for step in steps], [
            ("引言", "1", 1, 2), ("测量方案", "2", 1, 3), ("测点分布", "2.1", 2, 3), ("结论", "3", 1, 4),
        ])
        self.assertIn("抽样频率", steps[1]["excerpt"])
        self.assertTrue(model["blocks"][2]["reader_url"].endswith("&page=3"))

    def test_bookmark_numbers_and_real_anchor_follow_source_order(self):
        paper = document(
            "1. Introduction\nThis study examines river sediment.\n\n2. Local Conditions\nRainfall varied by month.\n"
            "\n2.1. Sampling Sites\nSampling sites covered the full river.\n\nA. Additional Analysis\nWe report raw data.",
            sections=[
                {"id": "first", "title": ". Introduction", "number": "1", "page": 1, "level": 1, "offset": .15},
                {"id": "second", "title": ". Local Conditions", "number": "2", "page": 1, "level": 1, "offset": .85},
                {"id": "third", "title": ". Sampling Sites", "number": "2.1", "page": 1, "level": 2, "offset": .25},
                {"id": "appendix", "title": "A . Additional Analysis", "number": "", "page": 1, "level": 1},
            ],
        )
        model = paper_structure.build_structure(paper, "paper_outline")
        self.assertEqual([step["heading"] for step in model["template"]["steps"]],
                         ["Introduction", "Local Conditions", "Sampling Sites"])
        self.assertTrue(model["blocks"][2]["reader_url"].endswith("&section=third"))
        self.assertIn(paper["document_id"][:12], model["blocks"][0]["block_id"])
        self.assertEqual(model["template"]["steps"][2]["source_heading"], "Sampling Sites")
        self.assertTrue(model["template"]["steps"][2]["source_url"].endswith("#page=1"))
        replaced = paper_structure.build_structure(dict(paper, document_id="e" * 64), "paper_outline")
        self.assertNotEqual(replaced["blocks"][0]["block_id"], model["blocks"][0]["block_id"])

    def test_text_only_fallback_does_not_turn_table_cells_and_line_wraps_into_chapters(self):
        paper = document("1. Introduction\nThe method was presented in late\n2022 at a research forum.\n"
                         "\n2. Resampling Strategy\nThe results are compared to prior\nMethods\nin Table 2.\n"
                         "\n2.1. Testing Protocol\nThe results support the revised process.", sections=[
                             {"id": "intro", "title": "1. Introduction", "page": 1, "level": 1},
                             {"id": "resampling", "title": "2. Resampling Strategy", "page": 1, "level": 1},
                             {"id": "tests", "title": "2.1. Testing Protocol", "page": 1, "level": 2},
                         ])
        steps = paper_structure.build_structure(paper, "paper_outline")["template"]["steps"]
        self.assertEqual([step["heading"] for step in steps], ["Introduction", "Resampling Strategy", "Testing Protocol"])

    def test_intro_roles_come_from_own_paragraphs_and_stop_at_the_next_chapter(self):
        paper = document(
            "Abstract\nThis abstract is not the introduction.\n\n1 Introduction\n"
            "River samples are widely used to track coastal pollution.\n\n"
            "Prior work has described sediment in the estuary. However, these methods fail during floods.\n\n"
            "We propose a method for measuring sediment at high flow rates.\n\n"
            "The remainder of this paper is organized as follows.\n\n"
            "2 Materials and Methods\nMeasurements are taken using a particle analyser.",
        )
        model = paper_structure.build_structure(paper, "outline")
        self.assertEqual([step["role"] for step in model["template"]["steps"]], [
            "background", "gap", "approach", "roadmap",
        ])
        self.assertIn("these methods fail during floods", model["blocks"][1]["excerpt"])
        self.assertTrue(all(block["page"] == 1 and "analyser" not in block["excerpt"] for block in model["blocks"]))
        self.assertTrue(all(step["prompt"] for step in model["template"]["steps"]))

    def test_changed_paragraphs_receive_distinct_source_ids_on_the_same_pdf(self):
        initial = "Introduction\nFlood exposure affects estuary sediments. These effects persist for years."
        adjusted = initial.replace("persist for years", "depend on soil type")
        original, = paper_structure.build_structure(document(initial), "outline")["blocks"]
        repeated, = paper_structure.build_structure(document(initial), "outline")["blocks"]
        updated, = paper_structure.build_structure(document(adjusted), "outline")["blocks"]
        self.assertEqual(original["block_id"], repeated["block_id"])
        self.assertEqual(original["excerpt"], updated["excerpt"])
        self.assertNotEqual(original["block_id"], updated["block_id"])

    def test_pdf_geometry_keeps_two_columns_and_cross_page_paragraph_in_reading_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page(width=600, height=600)
                page.insert_text((320, 105), "are difficult to measure with existing methods.")
                page.insert_text((320, 200), "However, current samplers only work with low water")
                page.insert_text((70, 58), "E. Dawson and A. Rivera", fontname="heit", fontsize=14)
                page.insert_text((40, 85), "Introduction", fontname="hebo", fontsize=16)
                page.insert_text((40, 105), "River sediments during severe flood conditions")
                page.insert_text((40, 123), "contain important records of upstream activity and")
                page = pdf.new_page(width=600, height=600)
                page.insert_text((40, 105), "levels. Their measurements fail during floods.")
                page.insert_text((40, 153), "We propose a method that samples the entire channel.")
                page.insert_text((40, 210), "Sampling Sites", fontname="hebo", fontsize=16)
                page.insert_text((40, 233), "These sites are excluded from the introduction.")
                pdf.save(path)
                paper = document(*(page.get_text() for page in pdf))
            blocks = paper_structure.build_structure(paper, "outline", pdf_path=path)["blocks"]
            outline = paper_structure.build_structure(paper, "paper_outline", pdf_path=path)["blocks"]
        self.assertEqual(len(blocks), 3)
        self.assertIn("upstream activity and are difficult", blocks[0]["excerpt"])
        self.assertEqual((blocks[1]["page"], blocks[1]["page_end"]), (1, 2))
        self.assertEqual(blocks[2]["outline_step"]["role"], "approach")
        self.assertEqual([block["title"] for block in outline], ["Introduction", "Sampling Sites"])

    def test_inline_appendix_mention_does_not_truncate_the_printed_outline(self):
        paper = document(
            "1. Introduction\nRiver sediments are sampled near the coast.\n"
            "\n2. Findings\nThe measured samples are listed in the\n"
            "Appendix, and almost all samples contain trace metals.\n",
            "3. Conclusion\nThe range of samples supports the proposed method.\n"
            "\nAppendix: Additional data\nThe raw measurements follow.\n"
            "\n4. Sampling Details\nAdditional appendix evidence.",
        )
        model = paper_structure.build_structure(paper, "paper_outline")
        self.assertEqual([step["heading"] for step in model["template"]["steps"]], ["Introduction", "Findings", "Conclusion"])

    def test_bookmarks_can_outline_an_image_only_pdf(self):
        paper = document("", "", sections=[
            {"id": "intro", "title": "1 Introduction", "page": 1, "level": 1},
            {"id": "method", "title": "2 Field Methods", "page": 2, "level": 1},
            {"id": "references", "title": "References", "page": 2, "level": 1},
        ])
        steps = paper_structure.build_structure(paper, "paper_outline")["template"]["steps"]
        self.assertEqual([(step["heading"], step["page"]) for step in steps], [("Introduction", 1), ("Field Methods", 2)])
        with self.assertRaisesRegex(CatalogProblem, "OCR"):
            paper_structure.build_structure(paper, "outline")

    def test_prose_describing_a_methods_combination_has_an_approach_role(self):
        paper = document("Introduction\nIn this study, we pair aerial imagery with seasonal estuary transects.\n"
                         "\nA New Method\nThe observations complement prior studies.", sections=[
                             {"id": "method", "title": "A New Method", "page": 1, "level": 1},
                         ])
        intro = paper_structure.build_structure(paper, "outline")["blocks"]
        self.assertEqual(len(intro), 1)
        self.assertEqual(intro[0]["outline_step"]["role"], "approach")
        outline = paper_structure.build_structure(paper, "paper_outline")["blocks"]
        self.assertEqual(outline[1]["title"], "A New Method")

    def test_unavailable_text_and_missing_headings_return_actionable_errors(self):
        with self.assertRaisesRegex(CatalogProblem, "OCR"):
            paper_structure.build_structure(document("   "), "outline")
        with self.assertRaisesRegex(CatalogProblem, "引言"):
            paper_structure.build_structure(document("Abstract\nThe authors review water indicators."), "outline")
        with self.assertRaisesRegex(CatalogProblem, "正文章节"):
            paper_structure.build_structure(document("Abstract\nThe authors review water indicators."), "paper_outline")


if __name__ == "__main__":
    unittest.main()
