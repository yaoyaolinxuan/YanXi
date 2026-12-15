import unittest
from xml.etree import ElementTree as ET
from backend.library.flower import render_flower
from backend.library.materials import Problem


class FlowerTest(unittest.TestCase):
    def test_object_ids_are_unique_and_survive_reordering(self):
        rows = ["a/b,c,4", "a,b/c,1", "a/b,<&>,5"]
        def objects(lines):
            svg = render_flower({"csv": "dataset,variant,score\n" + "\n".join(lines)})
            root = ET.fromstring(svg)
            objects = root.findall(".//*[@data-edit-id]")
            ids = [e.get("data-edit-id") for e in objects]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual({e.get("data-edit-kind") for e in objects}, {"group", "text", "shape"})
            for bar in root.findall(".//*[@data-score]"):
                self.assertEqual(bar.get("data-edit-kind"), "group")
                self.assertIsNotNone(bar.find(".//*[@data-edit-kind='text']"))
                self.assertIsNotNone(bar.find(".//*[@data-edit-kind='shape']"))
            return set(ids)
        self.assertEqual(objects(rows), objects(rows[::-1]))

    def test_edit_data_reflows_and_reverses_for_mse(self):
        data = "dataset,variant,score\n甲,模型,0.2\n甲,基线,0.6\n"
        args = {"csv":data,"direction":"lower","title":"消融对比"}
        marks = lambda s: ET.fromstring(s).findall(".//*[@data-score]")
        first = marks(render_flower(args))
        self.assertGreater(float(first[0].get("data-length")),float(first[1].get("data-length")))
        changed = marks(render_flower(dict(args, csv=data.replace("0.2","0.8")+"甲,新模型,0.5\n")))
        self.assertEqual(len(changed),3)
        self.assertLess(float(changed[0].get("data-length")),float(changed[1].get("data-length")))
        self.assertIn("0.8", [m.get("data-score") for m in changed])
        self.assertIn("新模型", ET.tostring(ET.fromstring(render_flower(dict(args, csv=data+"甲,新模型,0.5\n"))),encoding="unicode"))

    def test_invalid_input_is_reported(self):
        for rows in ["甲,V,NaN","甲,V,bad","甲,V,2\n甲,V,3"]:
            with self.subTest(rows=rows), self.assertRaises(Problem):
                render_flower({"csv":"dataset,variant,score\n"+rows})
