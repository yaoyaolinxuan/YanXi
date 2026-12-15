"""Discipline preferences. Only the local override is writable from the UI."""
import json
import os
import tempfile
from pathlib import Path
from threading import Lock

from pydantic import BaseModel, ConfigDict, Field, field_validator

CONFIG = Path(__file__).resolve().parents[2] / "config"
LOCK = Lock()


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(default="通用研究", min_length=1, max_length=60)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    venues: list[str] = Field(default_factory=list, max_length=100)
    component_tags: list[str] = Field(default_factory=list, max_length=60)
    glossary: dict[str, str] = Field(default_factory=dict, max_length=500)
    deadlines: list[dict] = Field(default_factory=list, max_length=100)

    @field_validator("keywords", "venues", "component_tags")
    @classmethod
    def terms(cls, terms):
        if any(not t or len(t)>80 or not t.isprintable() for t in terms):
            raise ValueError("列表项须为 1 至 80 个可显示字符")
        return list(dict.fromkeys(terms))

    @field_validator("glossary")
    @classmethod
    def dictionary(cls, glossary):
        if any(not k or not v or len(k)>120 or len(v)>200 or not (k+v).isprintable() for k,v in glossary.items()):
            raise ValueError("术语和译法不能为空，长度上限分别为 120 和 200 字")
        return glossary

    @field_validator("deadlines")
    @classmethod
    def dates(cls, items):
        if items:
            from backend.library.deadlines import validate_deadlines
            validate_deadlines(items)
        return items


def get_profile():
    path = CONFIG / "local.json"
    if not path.exists():
        path = CONFIG / "default.json"
    try:
        return Profile.model_validate_json(path.read_text(encoding="utf-8-sig")).model_dump()
    except (OSError, ValueError) as exc:
        raise ValueError(f"请检查 {path.name} 中的研究设置。{exc}") from exc


def save_profile(profile, previous):
    with LOCK:
        if previous != get_profile():
            return False
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CONFIG, suffix=".tmp", delete=False) as f:
            try:
                json.dump(profile, f, ensure_ascii=False, indent=2, allow_nan=False)
                f.write("\n")
                f.close()
                os.replace(f.name, CONFIG / "local.json")
            finally:
                f.close()
                Path(f.name).unlink(missing_ok=True)
    return True
