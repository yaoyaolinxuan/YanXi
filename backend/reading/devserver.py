"""独立调试启动命令：.venv/bin/python -m uvicorn backend.reading.devserver:app --port 8010"""

from contextlib import asynccontextmanager
import json
import re

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.shared.local_requests import protect_local_app
from backend.shared.profile import get_profile
from . import store
from .router import router


@asynccontextmanager
async def lifespan(app):
    store.init_db()
    if store.SEED.is_file() and not store.list_papers():
        store.import_seed()
    yield


app = FastAPI(lifespan=lifespan)
protect_local_app(app)
app.include_router(router)


@app.get("/api/profile.js", include_in_schema=False)
def profile():
    return Response("window.YanXiProfile=JSON.parse(" + json.dumps(json.dumps(get_profile())) + ");",
                    media_type="text/javascript", headers={"Cache-Control": "no-store",
                    "Cross-Origin-Resource-Policy": "same-origin"})


@app.get("/appearance.js", include_in_schema=False)
def appearance():
    return FileResponse(store.PROJECT / "frontend/shared/appearance.js", media_type="text/javascript")


class ReadingStaticFiles(StaticFiles):
    """Revalidate reader assets without wrapping progress streams."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


@app.get("/data/papers/{folder}/{asset:path}")
def paper_asset(folder: str, asset: str):
    # 独立阅读页只需要原件与块截图。数据库、索引、问答缓存不作为静态资源发布。
    if (not re.fullmatch(r"(?:arxiv|local|openreview|paper|seed)-[\w.-]+", folder, re.ASCII)
            or not re.fullmatch(r"paper\.pdf|img/p[1-9]\d*-b[1-9]\d*\.png", asset, re.ASCII)):
        raise HTTPException(404)
    base = store.ROOT / "data/papers"
    path = base / folder / asset
    if path.resolve() != path or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


app.mount("/reading", ReadingStaticFiles(directory=store.PROJECT / "frontend/reading", html=True), name="reading")


@app.get("/")
def index():
    return RedirectResponse("/reading/")
