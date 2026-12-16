import base64
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from backend.library import init_catalog, materials
from backend.shared import workspace


PAPER_ID = "arxiv:hep-th/9711200"
BLOCK_ID = "p2-b1"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a1k8AAAAASUVORK5CYII=")


class SourceClipsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "library.db"
        materials.initialize(self.db)
        workspace.initialize(self.db)

    def test_legacy_arxiv_image_and_clip_point_to_the_registered_source(self):
        init_catalog.upsert_paper(self.db, {
            "id": PAPER_ID, "short_name": "AdS/CFT", "title": "The Large N Limit",
            "year": 1997, "venue": "arXiv 1997",
        })
        image = self.root / "data/papers/arxiv-hep-th/9711200/img/p2-b1.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(PNG)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute(
                "INSERT INTO blocks(paper_id,id,page,bbox,kind,img,en) VALUES (?,?,?,?,?,?,?)",
                (PAPER_ID, BLOCK_ID, 2, "[0, 0, 1, 1]", "text", image.relative_to(self.root).as_posix(), "Registered excerpt."),
            )
        source = workspace.block_source(self.db, PAPER_ID, BLOCK_ID)
        _, clip = materials.collect(self.db, {"paper_id": PAPER_ID, "block_id": BLOCK_ID, "type": "source_clip"})
        self.assertEqual(clip["image_url"], source["image_url"])
        self.assertEqual(clip["template"]["excerpt"], "Registered excerpt.")
        reader = parse_qs(urlsplit(clip["reader_url"]).fragment.split("?", 1)[1])
        self.assertEqual(reader, {"paper": [PAPER_ID], "block": [BLOCK_ID]})
        params = parse_qs(urlsplit(clip["image_url"]).query)
        with patch.object(workspace, "ROOT", self.root):
            result = workspace.block_image(self.db, params["paper_id"][0], params["block_id"][0])
        self.assertEqual(result.read_bytes(), PNG)

    def test_unknown_block_never_synthesizes_an_excerpt(self):
        with self.assertRaises(materials.Problem) as caught:
            workspace.block_source(self.db, "doi:10.1234/example", "p1-b1")
        self.assertEqual(caught.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
