"""The standalone reader tests use only controlled input and a local database."""
from pathlib import Path

import pytest

from backend.reading import store


@pytest.fixture(autouse=True)
def reading_catalog(monkeypatch):
    monkeypatch.setattr(store, "SEED", Path(__file__).parent / "fixtures/catalog.csv")
