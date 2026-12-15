"""No user preferences or articles are read or overwritten by these tests."""
import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.shared import profile
from backend.workbench import create_app


def test_profile_is_local_validated_and_shared_by_readers(tmp_path):
    defaults = profile.Profile().model_dump()
    template = tmp_path / "default.json"
    template.write_text(json.dumps(defaults),encoding="utf-8")
    with patch.object(profile, "CONFIG", tmp_path), TestClient(create_app(tmp_path / "catalog.sqlite3")) as client:
        assert profile.get_profile() == defaults
        assert not (tmp_path / "local.json").exists()
        custom = dict(defaults, name="民俗研究", keywords=["节庆","oral history"],
                      component_tags=["田野访谈"], glossary={"identity":"认同"},
                      venues=["年会"], deadlines=[{"name":"年会","deadline":"2030-12-10"}])
        body = dict(previous=defaults, profile=custom)
        assert client.put("/api/profile",json=body,headers={"Origin":"https://example.org"}).status_code == 403
        assert client.put("/api/profile",json=body).json() == custom
        assert profile.get_profile() == custom
        assert client.put("/api/profile",json=body).status_code == 409
        assert "田野访谈" in client.get("/api/library/component-tags").json()
        assert client.get("/api/library/deadlines").json()["conferences"][0]["name"] == "年会"
        assert "oral history" in client.get("/api/profile.js").text
        assert client.get("/config/local.json").status_code == 404
        for override in ({"keywords":["x"]*13},{"keywords":[""]},{"deadlines":[{"name":"X","deadline":"bad"}]},
                         {"glossary":{"":"X"}},{"api_key":"invalid"}):
            bad = dict(previous=custom,profile=dict(custom,**override))
            assert client.put("/api/profile",json=bad).status_code == 422
        assert profile.get_profile() == custom
        assert json.loads(template.read_text()) == defaults
