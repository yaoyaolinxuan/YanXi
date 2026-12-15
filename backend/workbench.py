"""Single local entry point for the library, reader and writer."""
import argparse
from contextlib import asynccontextmanager
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import socket
import threading
import webbrowser

from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import Response
from backend.shared.profile import Profile, get_profile, save_profile
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from backend.library import server
from backend.reading import team
from backend.reading.devserver import paper_asset
from backend.reading.router import router as reading_router
from backend.shared import model_routes
from backend.shared.codex_models import WorkbenchModels


class ReadingStaticFiles(StaticFiles):
    """Revalidate embedded reader assets on refresh, as in the standalone reader."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(db_path=server.DB):
    db_path = Path(db_path).resolve()
    get_profile()  # Validate before opening the database.
    server.initialize_workspace(db_path)
    models = WorkbenchModels(db_path)

    @asynccontextmanager
    async def lifespan(app):
        team.init_team(db_path)
        team.models = models
        try:
            # Keep B's existing file, upload and event handlers on a private loopback port.
            with server.bind_server(0, db_path, models=models) as library:
                worker = threading.Thread(target=library.serve_forever, args=(0.1,), daemon=True)
                worker.start()
                try:
                    app.state.origin = httpx.URL(f"http://127.0.0.1:{library.server_port}")
                    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(10, read=None)) as client:
                        app.state.library = client
                        yield
                finally:
                    library.shutdown()
                    worker.join()
        finally:
            team.close_team()

    app = FastAPI(title="研析", lifespan=lifespan)
    app.state.models = models
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.include_router(model_routes.router(models))
    app.include_router(reading_router)
    app.add_api_route("/data/papers/{folder}/{asset:path}", paper_asset, methods=["GET"])
    app.mount("/reading", ReadingStaticFiles(directory=server.ROOT / "frontend/reading", html=True), name="reading")

    @app.get("/api/reading/health")
    def reading_health():
        return {"product": "YanXi", "area": "reading", "connected": team.db_path == db_path, "page_url": "/reading/"}

    @app.get("/api/profile.js")
    def profile_script():
        value = json.dumps(get_profile(), ensure_ascii=True)
        return Response("window.YanXiProfile = JSON.parse(" + json.dumps(value) + ");",
                        media_type="text/javascript", headers={"Cache-Control": "no-store",
                        "Cross-Origin-Resource-Policy": "same-origin"})

    @app.put("/api/profile", dependencies=[Depends(model_routes._local_change)])
    def update_profile(profile: Profile, previous: Profile):
        if not save_profile(profile.model_dump(), previous.model_dump()):
            raise HTTPException(409, "设置已在其他窗口更新，请刷新后重新编辑。")
        return profile

    @app.api_route("/{path:path}", methods=["GET", "POST", "PATCH", "DELETE"], include_in_schema=False)
    async def library_route(request: Request):
        # Preserve escaped paper IDs and never use a browser-provided host for the proxy.
        path = request.scope["raw_path"]
        query = request.scope["query_string"]
        url = app.state.origin.copy_with(raw_path=path + (b"?" + query if query else b""))
        headers = {k: v for k, v in request.headers.items()
                   if k in ("content-type", "content-length", "last-event-id")}
        client = app.state.library
        body = request.stream() if request.method in ("POST", "PATCH") else None
        upstream = client.build_request(request.method, url, headers=headers, content=body)
        response = await client.send(upstream, stream=True)
        headers = {k: v for k, v in response.headers.items()
                   if k in ("content-type", "cache-control", "content-length", "content-disposition")}
        return StreamingResponse(response.aiter_raw(), status_code=response.status_code, headers=headers,
                                 background=BackgroundTask(response.aclose))

    return app


def running(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/reading/health")
        response = connection.getresponse()
        return response.status == 200 and json.loads(response.read(2048)).get("product") == "YanXi"
    except (HTTPException, OSError, ValueError, AttributeError):
        return False
    finally:
        connection.close()


def launch(port=None, open_browser=False):
    default_port = port is None
    if default_port:
        port = 8780
    url = f"http://127.0.0.1:{port}/"
    # Claim the port before opening the catalog or recovering interrupted jobs.
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            if not running(port):
                raise SystemExit(f"端口 {port} 不可用。请先关闭占用该端口的程序。") from exc
            print(f"研析已启动 {url}")
            if open_browser:
                webbrowser.open(url)
            return
        with server.workspace_lock(server.DB):
            config = uvicorn.Config(create_app(server.DB), host="127.0.0.1", port=port,
                                    proxy_headers=False, access_log=False)
            print(f"研析 {url}", flush=True)
            if open_browser:
                threading.Timer(1, webbrowser.open, args=(url,)).start()
            uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, choices=range(1, 65536), metavar="PORT")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    launch(args.port, args.open)
