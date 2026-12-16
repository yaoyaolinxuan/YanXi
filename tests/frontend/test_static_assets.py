"""Check public assets over HTTP, including modules loaded only on demand."""
import re

from fastapi.testclient import TestClient

from backend.library.static_assets import FILES, KATEX, LIBRARY
from backend.workbench import create_app


def test_library_asset_urls():
    for extension in ("js", "css"):
        for path in (LIBRARY / extension).glob(f"*.{extension}"):
            assert FILES["/" + path.name][0] == path
    css = (KATEX / "katex.min.css").read_text(encoding="utf-8")
    fonts = set(re.findall(r"fonts/[\w-]+\.woff2", css))
    assert fonts
    for font in fonts:
        assert FILES["/katex/" + font] == (KATEX / font, "font/woff2")


def test_public_assets_and_private_paths(tmp_path):
    with TestClient(create_app(tmp_path / "workbench.sqlite3")) as client:
        for url, (path, mime) in FILES.items():
            response = client.get(url, follow_redirects=False)
            assert response.status_code == 200, url
            assert response.headers["content-type"].split(";")[0] == mime.split(";")[0], url
            assert response.content == path.read_bytes(), url
        for url in ("/config/default.json", "/backend/shared/schema.sql", "/scripts/collect_experiments.py"):
            assert client.get(url).status_code == 404, url
