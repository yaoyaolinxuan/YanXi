"""Check browser write requests before routing or consuming the request body."""
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse


def allowed_request(method, scheme, host, origins, sites):
    if method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return True
    # Scripts may omit both headers. Every supplied value must agree.
    return (all(origin == f"{scheme}://{host}" for origin in origins)
            and all(site in {"same-origin", "none"} for site in sites))


class LocalWriteMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            if not allowed_request(scope["method"], scope["scheme"], headers.get("host"),
                                   headers.getlist("origin"), headers.getlist("sec-fetch-site")):
                response = JSONResponse({"detail": "请从本机研析页面操作。"}, status_code=403)
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


def protect_local_app(app):
    app.add_middleware(LocalWriteMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
