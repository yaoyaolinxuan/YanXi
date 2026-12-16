"""Converter regression tests and real Chromium download checks, all isolated from user data."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "frontend" / "library" / "js"
try:
    import websocket
except ImportError:
    websocket = None
else:
    from writer_cdp import browser, wait

BROWSER = next((str(p) for p in (
    os.environ.get("CHROME"), os.environ.get("CHROME_BIN"), shutil.which("chromium"), shutil.which("google-chrome"),
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
) if p and Path(p).is_file()), None)


def fixture():
    entry = dict(type="article", title="A_{B} & C", authors=["A & B", "K. {C}"], venue="T&J", year=2026,
                 doi="10.123/a_b", arxiv_id="")
    cited = dict(kind="citation", citekey="ref_demo", paper_id="p1", entry=entry)
    other = dict(kind="citation", citekey="ref_other", paper_id="p2", entry=dict(entry, title="An unrelated paper"))
    source = dict(name="Demo", experiment_id="trial", source="local", version=1, metric="MSE")
    card = dict(id=91, paper_id="p1", paper_name="Survey", note="PRIVATE", page=8, block_id="p8-b1")
    chart = dict(kind="chart", card=card, edits={"title": {"text": "Edited_42%"}}, spec={"title": "old"},
                 experiment=dict(source, modified=True, config={"token": "PRIVATE"}))
    blocks = [
        dict(kind="text", text=""), dict(kind="heading", title="实验", level=1, hint="PRIVATE",
            source={"paper_id": "p1", "material_id": 25, "page": 8, "url": "C:/PRIVATE"}),
        dict(kind="text", text="50%_A & B "), cited, dict(kind="text", text=" 以 "),
        dict(kind="formula", display=False, latex="x_i^2"), dict(kind="text", text=" 计算。"), chart,
        dict(kind="text", text=""), dict(kind="heading", title="子节", level=2),
        dict(kind="text", text="如前所述"), cited, dict(kind="text", text="。"),
        dict(kind="formula", display=True, latex=r"\frac{1}{n}\sum_{i=1}^{n}(y_i-\hat{y}_i)^2"),
        dict(kind="text", text=""), dict(source, kind="experiment_table", version=2,
            columns=["数据集", "模型", "MSE"], cells=[["SiteA", "Ours", "0.342"]]),
        dict(kind="text", text=""), dict(kind="heading", title="结论", level=1),
        dict(kind="text", text="只在整稿"), other, dict(kind="text", text="。"),
    ]
    return dict(title="Export", paper_ids=["PRIVATE"], blocks=blocks, ai_notes="PRIVATE")


@unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
class SerializationTests(unittest.TestCase):
    def test_conversion(self):
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            (workspace / "package.json").write_text('{"type":"module"}', encoding="utf-8")
            for name in ("draft-serialize.js", "formula.js"):
                shutil.copyfile(WEB / name, workspace / name)
            test = (ROOT / "tests" / "frontend" / "draft_conversion.mjs").read_text(encoding="utf-8")
            code = "const snapshot=" + json.dumps(fixture()) + ";\n" + test
            run = subprocess.run(["node", "--input-type=module"], cwd=root, input=code, encoding="utf-8",
                                 capture_output=True, timeout=20)
            self.assertEqual(0, run.returncode, run.stderr)


@unittest.skipUnless(BROWSER and websocket, "Requires Chromium and websocket-client")
class DownloadTests(unittest.TestCase):
    def setUp(self):
        from backend.library import server
        temp = tempfile.TemporaryDirectory(prefix="writer-export-")
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.downloads = root / "downloads"
        self.downloads.mkdir()
        page = root / "check.html"
        page.write_text('<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,"><link href="/style.css" rel="stylesheet">')
        files = patch.dict(server.FILES, {"/check.html": (page, "text/html; charset=utf-8")})
        files.start()
        self.addCleanup(files.stop)
        http = server.make_server(0, root / "test.db")
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.base = base = f"http://127.0.0.1:{http.server_port}"
        env = patch.dict(os.environ, {"CHROME": BROWSER})
        env.start()
        self.addCleanup(env.stop)
        chrome = browser(base, self.downloads)
        self.browser = b = chrome.__enter__()
        self.addCleanup(chrome.__exit__, None, None, None)
        b.cmd("Page.navigate", url=base + "/check.html")
        b.when("location.pathname==='/check.html' && document.readyState==='complete'")
        b.eval("window.doc=" + json.dumps(fixture()) + "; true")
        b.eval("""(async()=>{
          window.out=await import('/draft-export.js');
          const {editedSVG}=await import('/vector-editor.js');
          const svg='<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50">'+
            '<text x="5" y="25" data-edit-id="title" data-edit-kind="text">old</text></svg>';
          window.chart=doc.blocks[7];
          chart.svg=editedSVG(svg,chart.edits);
        })()""")

    def take(self, filename):
        path = self.downloads / filename
        wait(lambda: path.is_file() and path.stat().st_size)
        return path

    def test_export_controls_and_packages(self):
        b = self.browser
        dialog = "#draft-export-dialog"
        b.eval("out.openExportDialog(doc, b=>b.svg,1); true")
        self.assertIn("第 1 版", b.eval(f"document.querySelector('{dialog}').innerText"))
        self.assertTrue(b.eval(f"document.querySelector('{dialog} button.primary').disabled"))
        b.click("#export-confirm")
        b.click("#export-sources")
        b.click(dialog + " button", "下载工程")
        with zipfile.ZipFile(self.take("Export-实验.zip")) as package:
            self.assertIsNone(package.testzip())
            self.assertEqual(set(package.namelist()), {"paper.tex", "figures/figure-001.png",
                             "figures/figure-001.svg", "references.bib", "sources.md"})
            tex = package.read("paper.tex").decode()
            bib = package.read("references.bib").decode()
            sources = package.read("sources.md").decode()
            self.assertNotIn("只在整稿", tex)
            self.assertIn(r"\subsection{子节}", tex)
            self.assertIn(r"\frac{1}{n}", tex)
            self.assertIn("0.342", tex)
            self.assertEqual(re.findall(r"\\cite\{([^}]+)\}", tex), ["ref_demo", "ref_demo"])
            self.assertEqual(re.findall(r"@\w+\{([^,]+),", bib), ["ref_demo"])
            self.assertIn("第 8 页", sources)
            self.assertIn("数据手改", sources)
            self.assertIn("第 2 版", sources)
            self.assertNotIn(b"PRIVATE", b"".join(package.read(f) for f in package.namelist()))
            paths = re.findall(r"\\includegraphics[^{}]*\{([^}]+)\}", tex)
            self.assertEqual(paths, ["figures/figure-001.png"])
            for p in paths:
                self.assertTrue(package.read(p).startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertIn(b"Edited_42%", package.read(p.replace(".png", ".svg")))

        b.eval("""for (const [el,value] of [['#export-scope','full'],['#export-format','md']]) {
          const n=document.querySelector(el);n.value=value;n.dispatchEvent(new Event('change'));
        } true""")
        b.click("#export-confirm")
        b.click("#export-sources")
        b.click(dialog + " button", "下载工程")
        with zipfile.ZipFile(self.take("Export-md.zip")) as package:
            md = package.read("paper.md").decode()
            self.assertIn("只在整稿", md)
            self.assertIn("## 参考文献", md)
            self.assertIn("(figures/figure-001.png)", md)
            self.assertIn("ref_other", md)
            self.assertNotIn("sources.md", package.namelist())

        b.click(dialog + " button", "关闭")
        b.eval("out.exportDraft({title:'Refs',blocks:[doc.blocks[3]]},'tex').then(()=>true)")
        with zipfile.ZipFile(self.take("Refs.zip")) as package:
            self.assertEqual(set(package.namelist()), {"paper.tex", "references.bib"})
        b.eval("out.exportDraft({title:'Simple',blocks:[doc.blocks[2]]},'tex').then(()=>true)")
        self.assertIn(r"50\%\_A \& B", self.take("Simple.tex").read_text(encoding="utf-8"))
        b.eval("out.exportFigure(chart.svg,'Single')")
        for fmt in ("svg", "png", "zip"):
            self.assertEqual(b.eval("out.exportFigure(chart.svg.replace('Edited_42%', '/opt/hidden/data.csv'),"
                                    f"'Private', '{fmt}').then(()=>false, e=>e.code)"), "private_figure")
        with zipfile.ZipFile(self.take("Single.zip")) as package:
            self.assertIn(b"graphicx", package.read("figure.tex"))
            self.assertIn(b"figures/figure-001.png", package.read("figure.md"))
            self.assertIn(b"Edited_42%", package.read("figures/figure-001.svg"))
            self.assertIn("figures/figure-001.png", package.namelist())

        b.eval("Object.defineProperty(navigator,'clipboard',{value:undefined});out.copyText('copy fallback','safe.md')")
        b.when("document.querySelector('#copy-text-dialog textarea').value==='copy fallback'")
        b.click("#copy-text-dialog button", "下载文件")
        self.assertEqual(self.take("safe.md").read_text(), "copy fallback")
        b.click("#copy-text-dialog button", "关闭")
        b.eval("out.openExportDialog({title:'Missing',blocks:[doc.blocks[1],chart]},()=>{throw Error('PRIVATE')});true")
        b.click(dialog + " button", "下载工程")
        b.when("document.querySelector('#draft-export-dialog').innerText.includes('素材 91')")
        b.click("#export-incomplete")
        b.click(dialog + " button", "下载待补草稿")
        draft = self.take("Missing（待补）.tex").read_text(encoding="utf-8")
        self.assertIn("待补", draft)
        self.assertNotIn("includegraphics", draft)
        self.assertNotIn("PRIVATE", draft)
        self.assertFalse(b.errors, b.errors)


    def test_experiment_review_rechecks_versions(self):
        from backend.library import experiments
        db = self.root / "test.db"

        def save(rows, previous=None):
            data = {"name": "Review", "files": [{"name": "measure.csv", "content": rows}]}
            path = []
            if previous:
                path = [previous["id"], "versions"]
                data["version"] = previous["version"]
            return experiments.route(db, "POST", path, {}, data)[1]

        first = save("model,dataset,MSE,seq_len\nBase,A,0.382,96\nOurs,A,0.351,96")
        second = save("model,dataset,MSE,seq_len\nOurs,A,0.342,48\nBase,A,0.382,48", first)
        b = self.browser
        b.cmd("Page.navigate", url=self.base + "/#experiments")
        b.when("location.hash==='#experiments' && document.readyState==='complete'")
        b.eval("window.original=" + json.dumps(first) + ";window.target=" + json.dumps(second) + "; true")
        b.eval("""(async()=>{
          const {compareExperiment}=await import('/experiment-review.js');
          window.note={kind:'experiment_note',experiment_id:original.id,source:'import',name:original.name,
            version:1,note_type:'analysis',text:'Edited 0.351',direction:'lower',metric:'MSE',customized:true,rows:original.rows};
          window.draft={id:'A',blocks:[note]};
          window.updates=[];
          window.preview=()=>compareExperiment({block:note,index:0,latest:target,getDraft:()=>draft,
            buildNext:(item,block)=>({...block,version:item.version,text:'New '+item.version}),
            commit:block=>updates.push(block)});
          await preview();
        })()""")
        content = b.eval("document.querySelector('.exp-compare').innerText")
        self.assertIn("seq_len", content)
        self.assertIn("文字手改", content)
        self.assertIn("0.342", content)
        self.assertNotIn("0.382", content)
        self.assertIn("Edited 0.351", content)
        b.click(".exp-compare button", "保留原版本")
        b.when("!document.querySelector('.exp-compare')")
        self.assertEqual(b.eval("updates.length"), 0)

        b.eval("preview()")
        third = save("model,dataset,MAE,seq_len\nOurs,A,0.369,48\nBase,A,0.394,48", second)
        b.click(".exp-compare button", "更新这一项")
        b.when("document.querySelector('.exp-compare').innerText.includes('已变化')")
        self.assertEqual(b.eval("updates.length"), 0)
        b.click(".exp-compare button", "关闭")
        b.when("!document.querySelector('.exp-compare')")
        b.eval("window.target=" + json.dumps(third) + "; preview()")
        b.when("document.querySelector('.exp-compare').innerText.includes('缺少 MSE')")
        self.assertFalse(b.eval("!!document.querySelector('.exp-compare .primary')"))
        self.assertEqual(b.eval("note.text"), "Edited 0.351")
        b.click(".exp-compare button", "关闭")
        b.when("!document.querySelector('.exp-compare')")
        fourth = save("model,dataset,MSE,seq_len\nOurs,A,0.31,96", third)
        b.eval("window.target=" + json.dumps(fourth) + "; preview()")
        b.eval("draft={id:'B',blocks:[note]};true")
        b.click(".exp-compare button", "更新这一项")
        b.when("document.querySelector('.exp-compare').innerText.includes('已变化')")
        self.assertEqual(b.eval("updates.length"), 0)
        self.assertFalse(b.errors, b.errors)
        self.assertFalse(b.bad_assets, b.bad_assets)
