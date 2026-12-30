"""Local caches support multiple disciplines, including DOI-based papers."""
from urllib.parse import quote

from fastapi.testclient import TestClient

from backend.reading import store, summary
from backend.reading.devserver import app


def test_empty_catalog_and_doi_record(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    monkeypatch.setattr(store, "SEED", tmp_path / "absent.csv")
    monkeypatch.setattr(summary, "ROOT", tmp_path)
    monkeypatch.setattr(store, "ROOT", tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/reading/papers").json() == []
        assert client.get("/api/profile.js").text.startswith("window.YanXiProfile=")
        pid = "doi:10.1234/archive.5/7"
        store.upsert_paper(dict(id=pid, title="地方档案"))
        directory = summary.paper_dir(pid)
        assert directory.parent == tmp_path / "data/papers"
        assert directory != summary.paper_dir("doi:10.1234/archive.5-7")
        directory.mkdir(parents=True)
        (directory / "paper.pdf").write_bytes(b"%PDF-test")
        assert client.get(f"/data/papers/{directory.name}/paper.pdf").content == b"%PDF-test"
        path = "/api/reading/papers/" + quote(pid, safe="")
        assert client.get(path).json()["paper"]["id"] == pid
        assert client.post(path + "/status", json={"status":"skimmed"}).is_success
        assert client.get(path).json()["paper"]["status"] == "skimmed"
