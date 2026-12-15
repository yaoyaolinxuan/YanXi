"""Keep the test suite independent of the user's research profile and paper list."""
import pytest
from backend.shared import profile
from backend.library import init_catalog, discovery


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    (tmp_path / "default.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(profile, "CONFIG", tmp_path)
    monkeypatch.setattr(init_catalog, "SEED_CSV", tmp_path / "papers.csv")
    monkeypatch.setattr(init_catalog, "load_cache", lambda: {})
    monkeypatch.setattr(discovery, "RECOMMENDATIONS", tmp_path / "recommended-papers.json")
