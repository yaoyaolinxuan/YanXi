"""HTTP controls for the local workbench's shared Codex model."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .codex_models import ModelError


class Overrides(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reading: str
    writing: str


class TestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str


class Settings(TestModel):
    overrides: Overrides
    revision: int = Field(ge=0, lt=2**63 - 1, strict=True)


def _local_change(request: Request):
    # No credentials, prompt, executable, flags or arbitrary provider URL are accepted.
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "请从本机研析打开模型设置。")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "需要 JSON 请求。")


def router(models):
    api = APIRouter(prefix="/api/model-settings")

    @api.get("")
    def settings():
        return models.describe()

    @api.put("", dependencies=[Depends(_local_change)])
    def save(body: Settings):
        try:
            models.save(body.model, body.overrides.model_dump(), body.revision)
        except ModelError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return models.describe()

    @api.post("/test", dependencies=[Depends(_local_change)])
    def test_model(body: TestModel):
        try:
            return models.test(body.model)
        except ModelError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    return api
