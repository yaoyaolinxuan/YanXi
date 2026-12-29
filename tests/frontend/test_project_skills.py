"""Check the read-only capability index against the shipped workbench."""
import ast
import json
import re

from backend.library.static_assets import FILES, LIBRARY


ROOT = LIBRARY.parents[1]
SCRIPT = LIBRARY / "js/project-skills.js"
CATALOGUE = LIBRARY / "project-skills.json"
ROUTES = {
    "papers": "#papers",
    "graph": "#papers?scope=all&expand=1",
    "reading": "#source",
    "original": "#source?mode=original",
    "results": "#experiments",
    "writing": "#write",
}


def test_static_index_and_navigation():
    assert FILES["/project-skills.js"][0] == SCRIPT
    assert FILES["/project-skills.json"][0] == CATALOGUE
    assert FILES["/project-skills.json"][1].startswith("application/json")
    page = (LIBRARY / "index.html").read_text(encoding="utf-8")
    assert page.count('id="project-skills-open"') == 1
    assert 'src="/project-skills.js"' in page
    script = SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r'\bapi\(([^)]*)\)', script) == ['"/project-skills.json"']
    assert "innerHTML" not in script
    assert "fetch(" not in script
    routes = dict(re.findall(r'\["(\w+)",\["[^"]+","([^"]+)"\]\]', script))
    assert routes == ROUTES
    for route in routes.values():
        assert f'href="{route.split("?")[0]}"' in page


def test_public_features_and_sources():
    entries = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    assert len(entries) == len({item["id"] for item in entries})
    assert {item["target"] for item in entries} == set(ROUTES)
    assert {item["kind"] for item in entries} == {"本地处理", "模型辅助", "联网检索"}
    for item in entries:
        assert set(item) == {"id", "kind", "name", "use", "input", "output", "entry", "limits", "sources", "target"}
        assert all(item.values())
        ui = (LIBRARY / "index.html").read_text(encoding="utf-8")
        for source in item["sources"]:
            name, _, symbol = source.partition("#")
            assert re.fullmatch(r"(backend|frontend)/(library|reading)/(js/)?[\w-]+\.(?:js|html|py)", name)
            path = (ROOT / name).resolve()
            assert path.is_relative_to(ROOT) and path.is_file()
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                functions = (ast.FunctionDef, ast.AsyncFunctionDef)
                assert symbol in {node.name for node in ast.walk(ast.parse(text)) if isinstance(node, functions)}
            else:
                assert not symbol
                if path.parent == LIBRARY / "js":
                    assert FILES["/" + path.name][0] == path
                ui += text
        for label in re.findall("「([^」]+)」", item["entry"]):
            assert label in ui, (item["id"], label)
