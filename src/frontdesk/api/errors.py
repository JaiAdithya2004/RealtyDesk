"""Request middleware and the one error shape every endpoint uses."""

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from frontdesk.api.auth import ApiError

log = logging.getLogger("frontdesk.api")


def error_response(
    status: int, code: str, message: str, rid: str | None, headers: dict | None = None
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "request_id": rid}}
    return JSONResponse(body, status_code=status, headers=headers)


def _rid(request: Request) -> str | None:
    return getattr(request.state, "rid", None)


def install_middleware(app: FastAPI) -> None:
    # Origins are enforced per tenant in `authenticate_buyer`; CORS here only lets the
    # browser read the response. No cookies are used anywhere, so there is no CSRF surface.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=".*",
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "X-Site-Key",
            "X-Company",
            "X-Buyer-Token",
            "Authorization",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID", "Retry-After"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:16]
        request.state.rid = rid
        started = time.perf_counter()
        resp = await call_next(request)
        # The route template, never the raw path: paths carry conversation ids.
        route = getattr(request.scope.get("route"), "path", "unmatched")
        if route not in ("/healthz", "/readyz"):
            log.info(
                "request",
                extra={
                    "rid": rid,
                    "method": request.method,
                    "route": route,
                    "status": resp.status_code,
                    "ms": round((time.perf_counter() - started) * 1000),
                },
            )
        resp.headers["X-Request-ID"] = rid
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        return resp


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, e: ApiError):
        return error_response(e.status, e.code, e.message, _rid(request), e.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, e: RequestValidationError):
        fields = [
            {"field": ".".join(str(p) for p in x["loc"][1:]), "problem": x["msg"]}
            for x in e.errors()
        ]
        # Deliberately no echo of the submitted values: they may contain personal data.
        body = {
            "error": {
                "code": "invalid_request",
                "message": "Request validation failed.",
                "fields": fields,
                "request_id": _rid(request),
            }
        }
        return JSONResponse(body, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "http_error")
        return error_response(e.status_code, code, str(e.detail), _rid(request))

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, e: Exception):
        log.exception("unhandled error rid=%s", _rid(request))
        return error_response(500, "internal_error", "Something went wrong.", _rid(request))
