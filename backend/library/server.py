"""Launch the local materials and writing workbench."""
import argparse
from contextlib import closing, contextmanager
import errno
from http.client import HTTPConnection, HTTPException
import json
import re
import sqlite3
from importlib import import_module
from importlib.util import find_spec
import shutil
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import bibliography, components, discovery, drafts, experiments, init_catalog as catalog, insights, paper_graph
from .deadlines import load_deadlines
from backend.shared import jobs, workspace
from backend.shared.local_requests import allowed_request
from .init_catalog import DB, ROOT
from .materials import Problem, collect, initialize, material, preview, search
from .flower import render_flower
from .static_assets import FILES
from . import arxiv_search, figure_library, overview, paper_pdf, paper_store, publication
from . import pubmed_search, references


CHART_START = {"title": "分组比较（示例）", "csv": "dataset,variant,score\nA,X,4\nA,Y,7\nB,X,6\nB,Y,3\nC,X,2\nC,Y,5",
               "direction": "higher", "color": "#6956bf"}
CHART_EXAMPLE = render_flower(CHART_START).encode("utf-8")


def _paper_availability(server, papers):
    """Keep user-set reading status separate from saved files and generated results."""
    if not papers:
        return
    db = server.db
    fetches = paper_store.active_fetches(db)
    documents = paper_store.available_documents(db, papers[0]["id"] if len(papers) == 1 else None)
    stages, running, failed = {}, set(), set()
    extraction = {}
    if server.reading_states and documents:
        visible = {p["id"]: documents[p["id"]] for p in papers if p["id"] in documents}
        stages, running, failed = server.reading_states(visible)
        from backend.reading.component_jobs import snapshot
        extraction = snapshot(db, visible)
    for paper in papers:
        pid = paper["id"]
        paper["component_extraction"] = extraction.get(pid)
        paper["has_fulltext"] = pid in documents
        paper["can_fetch"] = paper_store.can_fetch(paper)
        paper["pdf_url"] = paper_store.document_url(documents[pid]) if pid in documents else None
        paper.setdefault("is_public", False)
        if pid not in documents and pid in fetches:
            paper["fetch_task"] = fetches[pid]
        paper["reading_stages"] = stages.get(pid, {"summary": False, "translate": False, "full": False})
        paper["reading_running"] = pid in running
        paper["reading_failed"] = pid in failed


class Handler(BaseHTTPRequestHandler):
    def output(self, status, obj):
        self.send_bytes(status, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False).encode())

    def send_bytes(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def read_json(self, limit=512_000):
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "content_type", "请发送 JSON。")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= limit:
                raise Problem(413, "payload_size", "请求为空或超过大小上限。")
            data = json.loads(self.rfile.read(length))
        except Problem:
            raise
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "invalid_json", "请求不是有效的 JSON。")
        if not isinstance(data, dict):
            raise Problem(422, "invalid_input", "请求体应为 JSON 对象。")
        return data

    def import_pdf(self, params, *, batch=False):
        if batch and "paper_id" in params:
            raise Problem(422, "batch_attachment", "批量导入不能指定要替换的论文。")
        if self.headers.get_content_type() not in ("application/pdf", "application/octet-stream"):
            raise Problem(415, "pdf_required", "请上传 PDF 文件。")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise Problem(400, "invalid_length", "缺少文件大小。")
        if not 0 < size <= paper_store.MAX_PDF_BYTES:
            raise Problem(413, "file_size", f"请选择大小不超过 {paper_store.MAX_PDF_BYTES // (1024**2)} MB 的 PDF。")
        data = self.rfile.read(size)
        if len(data) != size:
            raise Problem(400, "incomplete_upload", "文件传输不完整，请重试。")
        task = paper_store.enqueue_import(self.server.db, data, filename=params.get("filename","paper.pdf"),
                                         paper_id=params.get("paper_id"), batch=batch,
                                         destination=params.get("destination", "reading"))
        self.output(202, dict(task, task_id=task["id"]))

    def dispatch(self, method):
        try:
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", hosts[0], re.I):
                raise Problem(403, "invalid_host", "只允许通过本机地址访问研析。")
            if not allowed_request(method, "http", hosts[0], self.headers.get_all("Origin", []),
                                   self.headers.get_all("Sec-Fetch-Site", [])):
                raise Problem(403, "invalid_origin", "请从本机研析页面操作。")
            if method == "PUT":
                self.send_error(501, "Unsupported method ('PUT')")
                return
            parsed = urlsplit(self.path)
            path = parsed.path
            params = {k:values[0] for k,values in parse_qs(parsed.query).items()}
            if method == "GET" and path == "/api/profile.js":
                from backend.shared.profile import get_profile
                value = json.dumps(get_profile(), ensure_ascii=True)
                self.send_bytes(200, "text/javascript", ("window.YanXiProfile = JSON.parse(" + json.dumps(value) + ");").encode())
                return
            if method == "GET" and path in FILES:
                self.send_file(*FILES[path])
                return
            if method == "GET" and path == "/api/library/block-image":
                self.send_file(workspace.block_image(self.server.db, params.get("paper_id",""), params.get("block_id","")), "image/png")
                return
            if method == "GET" and path == "/api/library/chart-example.svg":
                self.send_bytes(200, "image/svg+xml; charset=utf-8", CHART_EXAMPLE)
                return
            if path.startswith("/api/tasks/") and method == "GET":
                self.task_response(path, params)
                return
            parts = [unquote(p) for p in path.strip("/").split("/")]
            if path in ("/api/library/import", "/api/library/import/batch") and method == "POST":
                self.import_pdf(params, batch=path.endswith("/batch"))
                return
            if path == "/api/library/arxiv/pdf" and method == "GET":
                # The standalone download must never attach or save a paper.
                identifier = catalog._normalize_arxiv(params.get("id"))
                pdf, _, _ = paper_pdf.download_pdf("https://arxiv.org/pdf/" + identifier)
                self.send_bytes(200, "application/pdf", pdf)
                return
            if method == "GET" and parts[:3] == ["api","library","documents"]:
                if len(parts) == 5 and parts[4] == "paper.pdf":
                    self.send_file(paper_store.document_file(self.server.db,parts[3]), "application/pdf")
                    return
                if len(parts) == 6 and parts[4] == "pages" and re.fullmatch(r"[1-9][0-9]{0,3}\.webp", parts[5]):
                    page = int(parts[5].split(".")[0])
                    self.send_file(paper_store.document_file(self.server.db,parts[3],page), "image/webp")
                    return
            if method == "GET" and len(parts) == 5 and parts[:3] == ["api","library","figure-assets"]:
                fid, _, ext = parts[4].rpartition(".")
                asset = figure_library.asset_file(self.server.db, parts[3], fid, ext)
                self.send_file(asset,"image/svg+xml" if ext == "svg" else "image/png")
                return
            no_args = method == "POST" and parts[:3] == ["api","library","papers"] and (
                (len(parts) == 5 and parts[4] in ("fetch","figures"))
                or (len(parts) == 7 and parts[4] == "figures" and parts[6] == "extract")
            )
            data = {}
            if method in ("POST","PATCH") and not (no_args and self.headers.get("Content-Length", "0") == "0"):
                large = parts[:2] == ["api","library"] and parts[2:3] in (["drafts"], ["experiments"])
                data = self.read_json(16 * 1024 * 1024 if large else 512_000)
            if len(parts) >= 2 and parts[0] == "api" and parts[1] in self.server.areas:
                area = parts[1]
                handler = self.server.areas[area]
                if method == "GET" and parts[2:] == ["health"]:
                    self.output(200, {"area":area,"connected":handler is not None})
                    return
                if handler is None:
                    raise Problem(503, "service_not_connected", "阅读服务尚未接入。")
                status, result = handler(self.server.db, method, path, params, data)
            elif parts[:2] == ["api","library"]:
                status, result = self.library_route(method, path, parts[2:], params, data)
            else:
                raise Problem(404, "not_found", "接口不存在。")
            self.output(status, result)
        except (Problem, catalog.CatalogProblem) as exc:
            self.output(exc.status, {"error":{"code":exc.code,"message":str(exc)}})
        except FileNotFoundError:
            self.output(404, {"error":{"code":"file_not_found","message":"本机尚无这个文件。"}})
        except sqlite3.OperationalError:
            self.log_error("SQLite operation unavailable: %s", method)
            self.output(503, {"error":{"code":"database_unavailable","message":"数据库暂时不可用，请稍后重试。"}})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def send_file(self, path, mime):
        if not path.is_file():
            raise Problem(404, "file_not_found", "本地文件尚未同步。")
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(path.stat().st_size))
        self.end_headers()
        with path.open("rb") as stream:
            shutil.copyfileobj(stream, self.wfile)

    def task_response(self, path, params):
        parts = path.strip("/").split("/")
        if len(parts) not in (3,4) or (len(parts) == 4 and parts[-1] != "events"):
            raise Problem(404, "not_found", "接口不存在。")
        task_id = parts[2]
        task = jobs.get_task(self.server.db, task_id)
        if task is None:
            raise Problem(404, "task_not_found", "找不到任务。")
        if len(parts) == 3:
            self.output(200, task)
            return
        try:
            after = int(self.headers.get("Last-Event-ID") or params.get("after", "0"))
            if after < 0 or after > 2**63-1:
                raise ValueError
        except ValueError:
            raise Problem(422, "invalid_cursor", "事件序号必须为非负整数。")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        for chunk in jobs.stream_events(self.server.db, task_id, after=after):
            self.wfile.write(chunk)
            self.wfile.flush()
        self.close_connection = True

    def library_route(self, method, path, parts, params, data):
        db = self.server.db
        if not parts:
            raise Problem(404, "not_found", "接口不存在。")
        resource, *rest = parts
        if resource == "overview" and not rest and method == "GET":
            return 200, overview.snapshot(db, reading_states=getattr(self.server, "reading_states", None))
        if resource == "graph" and not rest and method == "GET":
            scope = params.get("scope")
            return 200, paper_graph.build_graph(db, reading_only=scope == "reading")
        if resource == "frontier":
            return insights.route(db, method, rest, data, models=self.server.models)
        if resource == "arxiv":
            return arxiv_search.route(db, method, rest, params, data)
        if resource == "references":
            return references.route(db, method, rest, data, port=self.server.public_port)
        if resource == "pubmed":
            return pubmed_search.route(db, method, rest, params, data)
        if resource == "recommendations" and not rest and method == "POST":
            row = insights.resolve(db, data.get("id"), data.get("origin","catalog"))
            paper = discovery.add_paper(db, row)
            paper["has_fulltext"] = paper_store.has_fulltext(db, paper["id"])
            return 200, paper
        if resource == "bibliography":
            return bibliography.route(db, method, rest, data)
        if resource == "drafts":
            return drafts.route(db, method, rest, params, data)
        if resource == "experiments":
            return experiments.route(db, method, rest, params, data, models=self.server.models)
        if resource == "papers":
            if method == "GET" and not rest:
                classic = bool_param(params.get("is_classic"))
                scope = params.get("scope")
                filters = dict(status=params.get("status"), is_classic=classic)
                papers = (discovery.list_all(db, include_public=False, **filters) if scope == "all"
                          else catalog.list_papers(db, trashed=scope == "trash", **filters))
                if scope == "reading":
                    papers = [paper for paper in papers if catalog.in_workbench(paper)]
                publication.enrich(db, papers)
                needle = params.get("q", "").strip().casefold()
                if needle:
                    papers = [p for p in papers if catalog.matches_query(p, needle)
                              or needle in " ".join(p["authors"]).casefold()]
                papers = publication.filter_papers(papers, params)
                _paper_availability(self.server, papers)
                return 200, {"papers":papers}
            if method == "POST" and not rest:
                return catalog.upsert_paper(db, data)
            if len(rest) == 1:
                if method == "GET":
                    paper = catalog.get_paper(db,rest[0])
                    _paper_availability(self.server, [paper])
                    paper["can_fetch"] = bool(catalog.arxiv_id_for(paper) or paper["openreview_forum"])
                    return 200, paper
                if method == "PATCH":
                    return 200, catalog.update_paper(db,rest[0],data)
                if method == "DELETE":
                    return 200, catalog.delete_paper(db,rest[0])
            if len(rest) == 2 and rest[1] in ("trash", "restore") and method == "POST":
                return 200, catalog.set_trashed(db, rest[0], rest[1] == "trash")
            if len(rest) == 2 and rest[1] == "status" and method == "PATCH":
                return 200, catalog.set_paper_status(db, rest[0], data.get("status"), expected=data.get("expected"))
            if len(rest) == 2 and rest[1] == "fulltext" and method == "GET":
                return 200, paper_store.fulltext(db,rest[0])
            if len(rest) == 2 and rest[1] == "component-candidates" and method == "GET":
                page = params.get("page")
                if page is not None and not re.fullmatch(r"[1-9][0-9]{0,3}", page):
                    raise Problem(422, "invalid_page", "请选择论文中已有的页。")
                return 200, components.suggestions(db, rest[0], int(page) if page else None)
            if len(rest) == 2 and rest[1] == "components" and method == "POST":
                return components.collect_reading(db, rest[0], data)
            if len(rest) == 2 and rest[1] == "fetch" and method == "POST":
                destination = data.get("destination", params.get("destination", "reading"))
                task = paper_store.enqueue_fetch(db, rest[0], destination=destination)
                return 202, dict(task, task_id=task["id"])
            if len(rest) == 2 and rest[1] == "figures":
                if method == "GET":
                    return 200, figure_library.list_figures(db,rest[0],selected_id=params.get("figure_id"))
                if method == "POST":
                    return figure_library.request_scan(db,rest[0])
            if len(rest) == 3 and rest[1:] == ["figures","crop"] and method == "POST":
                return 201, figure_library.crop(db,rest[0],data)
            if len(rest) == 4 and rest[1] == "figures" and rest[3] == "extract" and method == "POST":
                return figure_library.request_extract(db,rest[0],rest[2])
            if len(rest) >= 2 and rest[1] == "blocks" and method == "GET":
                if len(rest) == 2:
                    catalog.get_paper(db,rest[0])
                    return 200, workspace.list_blocks(db,rest[0])
                if len(rest) == 3:
                    return 200, workspace.block_source(db,rest[0],rest[2])
        if resource == "components":
            if not rest and method == "GET":
                return 200, components.search(db,params.get("q",""),params.get("tag",""),params.get("paper_id",""),bool_param(params.get("new_only")) or False)
            if not rest and method == "POST":
                return components.save(db,data)
            if len(rest) == 1:
                if method == "GET":
                    return 200, components.get(db,rest[0])
                if method == "PATCH":
                    return 200, components.update(db,rest[0],data)
                if method == "DELETE":
                    return 200, components.delete(db,rest[0])
        if resource == "materials" and len(rest) == 1 and method in ("GET","PATCH","DELETE"):
            return 200, material(db,rest[0],changes=data if method == "PATCH" else None, remove=method=="DELETE")
        if method == "GET" and not rest:
            if resource == "materials":
                return 200, search(db,params.get("q",""),params.get("type",""),params.get("tag",""))
            if resource == "material-tags":
                return 200, sorted({tag for card in search(db) for tag in card["tags"]})
            if resource == "deadlines":
                return 200, load_deadlines()
            constants = {"figure-source":CHART_START,
                         "component-tags":components.tags(), "health":{"area":"library","connected":True}}
            if resource in constants:
                return 200, constants[resource]
        if method != "POST":
            raise Problem(404, "not_found", "接口不存在。")
        if path == "/api/library/materials":
            return collect(self.server.db, data)
        if path == "/api/library/material-preview":
            return 200, preview(self.server.db, data)
        if path == "/api/library/render-chart":
            return 200, {"svg": render_flower(data)}
        raise Problem(404, "not_found", "接口不存在。")


def bool_param(value):
    if value is None:
        return None
    if value not in ("0","1","true","false"):
        raise Problem(422, "invalid_filter", "筛选值应为 true 或 false。")
    return value in ("1","true")


@contextmanager
def workspace_lock(db_path):
    """按数据库路径互斥启动。单独锁定旁文件，不阻塞工作台正常读写。"""
    db = db_path.resolve()
    db.parent.mkdir(parents=True, exist_ok=True)
    # SQLite 在进程退出时释放锁。保留旁文件，避免两个进程锁住不同的文件。
    with closing(sqlite3.connect(db.with_name(db.name + ".lock"), timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            raise SystemExit("另一个研析服务正在使用这个工作台。请回到原窗口，或等任务结束后关闭原服务再启动。") from exc
        yield


def initialize_workspace(db_path):
    initialize(db_path)
    workspace.initialize(db_path)
    components.initialize(db_path)
    drafts.initialize(db_path)
    bibliography.initialize(db_path)
    experiments.initialize(db_path)
    jobs.initialize(db_path)
    paper_store.initialize(db_path)
    figure_library.initialize(db_path)
    insights.initialize(db_path)


def make_server(port=8765, db_path=DB, area_routes=None):
    initialize_workspace(db_path)
    return bind_server(port, db_path, area_routes)


def bind_server(port, db_path, area_routes=None, *, models=None, reading_states=None, public_port=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.db = db_path
    server.models = models
    server.reading_states = reading_states
    server.public_port = public_port or server.server_port
    server.areas = {}
    for area in ("reading",):
        module = f"backend.{area}.routes"
        server.areas[area] = import_module(module).handle if find_spec(module) else None
    if area_routes:
        server.areas.update(area_routes)
    return server


def workbench_running(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/library/health")
        response = connection.getresponse()
        return response.status == 200 and json.loads(response.read(2048)) == {"area": "library", "connected": True}
    except (HTTPException, OSError, ValueError):
        return False
    finally:
        connection.close()


def launch(port, open_browser=False):
    url = f"http://127.0.0.1:{port}/"
    if open_browser and workbench_running(port):
        webbrowser.open(url)
        return
    with workspace_lock(DB):
        _serve(port, open_browser, url)


def _serve(port, open_browser, url):
    try:
        server = make_server(port, DB)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        if open_browser and workbench_running(port):
            webbrowser.open(url)
            return
        raise SystemExit(f"本机 {port} 端口已被占用。请使用 python -m backend.library.server --port {port+1} --open") from exc
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Open {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后打开工作台，已有服务时直接进入")
    args = parser.parse_args()
    launch(args.port, args.open)
