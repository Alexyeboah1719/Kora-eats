"""Cross-cutting HTTP protections, installed once in main.py:
request IDs + access log, global rate limit, CSRF origin check, security headers (incl. CSP), cache rules."""
import asyncio
import logging
import time
import uuid
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.cookies import ACCESS_COOKIE
from app.core.rate_limit import client_ip, limiter
from app.core.redact import mask_sensitive
from app.core.security import decode_access_token
from app.services import monitor_service

logger = logging.getLogger("app.access")
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
SLOW_REQUEST_MS = 2000          # requests slower than this are logged as performance problems


def is_dotfile_access(path: str) -> bool:
    """Check if the request is trying to access a dotfile (files starting with .)."""
    # Block paths containing hidden files/directories
    path_parts = path.split('/')
    for part in path_parts:
        if part.startswith('.'):
            return True
    return False


def csp_policy() -> str:
    """Only our own files plus the CDNs/services this app really uses."""
    return "; ".join([
        "default-src 'self'",
        "script-src 'self' https://cdn.jsdelivr.net https://accounts.google.com https://us-assets.i.posthog.com https://eu-assets.i.posthog.com",
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com https://accounts.google.com",
        "font-src 'self' data: https://fonts.gstatic.com https://cdn.jsdelivr.net",
        "img-src 'self' data: blob: https://*.tile.openstreetmap.org https://*.googleusercontent.com https://us.i.posthog.com https://eu.i.posthog.com",
        "connect-src 'self' https://accounts.google.com https://us.i.posthog.com https://eu.i.posthog.com",
        "frame-src https://accounts.google.com",
        "worker-src 'self'", "manifest-src 'self'", "object-src 'none'",
        "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'",
        "report-uri /api/csp-report",
    ])


def origin_allowed(request: Request) -> bool:
    """CSRF defence in depth (cookies are already SameSite=Lax): a browser-made write request must come
    from our own site or an allow-listed origin. Server-to-server calls (webhooks) send no Origin header."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    if origin == "null":
        return False
    return urlparse(origin).netloc == request.headers.get("host") or origin in get_settings().cors_origins


def install(app: FastAPI) -> None:
    settings = get_settings()

    @app.middleware("http")
    async def block_dotfile_access(request: Request, call_next):
        """Block access to dotfiles and hidden directories."""
        if is_dotfile_access(request.url.path):
            logger.warning("Blocked dotfile access attempt: path=%s ip=%s", request.url.path, client_ip(request))
            return JSONResponse(
                {"detail": {"code": "forbidden", "message": "Access denied"}},
                status_code=403
            )
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):          # outermost
        response = await call_next(request)
        h = response.headers
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "strict-origin-when-cross-origin"
        h["Permissions-Policy"] = "geolocation=(self), camera=(self), microphone=(), payment=()"
        h["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"   # keeps Google sign-in popups working
        if settings.environment == "production":
            h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        mode = settings.csp_mode
        if mode in ("report-only", "enforce") and not request.url.path.startswith("/api/"):
            h["Content-Security-Policy-Report-Only" if mode == "report-only" else "Content-Security-Policy"] = csp_policy()
        if "cache-control" not in h:
            p = request.url.path
            h["Cache-Control"] = ("no-store" if p.startswith("/api/") and not p.startswith("/api/img/") else
                                  "public, max-age=31536000, immutable" if p.startswith("/uploads/") or p.startswith("/api/img/") else
                                  "public, max-age=604800" if p.startswith("/icons/") else
                                  "no-cache")        # pages/js/css/sw.js: always revalidate (cheap 304) so deploys take effect at once
        return response

    @app.middleware("http")
    async def csrf_origin_check(request: Request, call_next):
        if request.method in UNSAFE and request.url.path.startswith("/api/") and not origin_allowed(request):
            return JSONResponse({"detail": {"code": "bad_origin", "message": "Request blocked (cross-site)."}}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def global_rate_limit(request: Request, call_next):
        p = request.url.path
        if p.startswith("/api/") and p != "/api/health" and not limiter.allow(f"api:{client_ip(request)}", settings.api_rate_limit_per_minute, 60):
            return JSONResponse({"detail": {"code": "rate_limited", "message": "Too many requests. Please slow down."}},
                                status_code=429, headers={"Retry-After": "60"})
        return await call_next(request)

    @app.middleware("http")
    async def request_log(request: Request, call_next):                # outermost
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        request.state.request_id = rid
        start = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        elapsed_ms = (time.perf_counter() - start) * 1000
        if request.url.path.startswith("/api/") and request.url.path != "/api/health":
            logger.info("%s %s %s %.0fms rid=%s ip=%s", request.method, request.url.path, response.status_code,
                        elapsed_ms, rid, client_ip(request))
            if elapsed_ms > SLOW_REQUEST_MS:
                logger.warning("slow request: %.0fms %s %s rid=%s ip=%s", elapsed_ms, request.method,
                               request.url.path, rid, client_ip(request))
            _track_in_background(request, response, elapsed_ms, rid)
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        """Log the real error with the request id; show the user nothing internal."""
        rid = getattr(request.state, "request_id", "-")
        error_id = f"ERR-{rid[:8]}-{uuid.uuid4().hex[:8]}"

        # Log comprehensive error information — exception text is masked so secrets
        # (connection strings, tokens, keys) never reach logs or the audit table.
        masked_exc = mask_sensitive(exc)
        logger.error(
            "Unhandled error: error_id=%s rid=%s method=%s path=%s user_id=%s client_ip=%s exception_type=%s exception_message=%s",
            error_id,
            rid,
            request.method,
            request.url.path,
            getattr(request.state, "user_id", "anonymous"),
            client_ip(request),
            type(exc).__name__,
            masked_exc,
            exc_info=True
        )

        # Return generic message with error ID
        _audit_server_error(request, exc, error_id)
        return JSONResponse(
            {"detail": {
                "code": "server_error",
                "message": f"Something went wrong on our side. Error ID: {error_id}. Please try again."
            }},
            status_code=500
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        """422s echo submitted values in `input`; mask them so passwords/keys in a bad
        request body never bounce back to the client."""
        errors = []
        for e in exc.errors():
            e = dict(e)
            e["input"] = "***"
            if "msg" in e:
                e["msg"] = mask_sensitive(e["msg"])
            errors.append(e)
        return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)


_BG_TASKS: set = set()


def _track_in_background(request: Request, response, elapsed_ms: float, rid: str) -> None:
    """Fire-and-forget request tracking: the response goes out immediately; the DB insert
    happens on the loop afterwards. Keeps a strong ref so the task isn't GC'd mid-flight."""
    async def _run():
        try:
            await _track_request(request, response, elapsed_ms, rid)
        except Exception:
            logger.warning("request tracking failed", exc_info=True)
    t = asyncio.create_task(_run())
    _BG_TASKS.add(t)
    t.add_done_callback(_BG_TASKS.discard)


async def _track_request(request: Request, response, elapsed_ms: float, rid: str) -> None:
    """Persist every API call to request_logs (who, endpoint, status, timing). Never breaks the request."""
    try:
        user_id = role = None
        token = request.cookies.get(ACCESS_COOKIE)
        if token:
            payload = decode_access_token(token)
            if payload:
                role = payload.get("role")
                try:
                    user_id = uuid.UUID(payload["sub"])
                except (ValueError, AttributeError, TypeError):
                    pass
        path = (_route_template(request) or request.url.path)[:255]
        await asyncio.to_thread(
            monitor_service.record_request, request_id=rid, user_id=user_id, role=role,
            method=request.method, path=path, status_code=response.status_code,
            duration_ms=elapsed_ms, ip=client_ip(request))
    except Exception:
        logger.warning("request tracking failed", exc_info=True)


_ROUTE_CACHE: dict[int, list] = {}


def _route_template(request: Request) -> str | None:
    """The route's path template ('/api/admin/users/{user_id}/role') so logs group by endpoint,
    not by every concrete URL. Falls back to None (caller uses the raw path)."""
    try:
        app = request.app
        routes = _ROUTE_CACHE.get(id(app))
        if routes is None:
            routes = [(getattr(r, "path_regex", None), getattr(r, "path", None)) for r in app.routes]
            _ROUTE_CACHE[id(app)] = routes
        root = request.scope.get("root_path", "")
        path = request.url.path[len(root):] if root and request.url.path.startswith(root) else request.url.path
        for rx, tpl in routes:
            if rx is not None and tpl and rx.match(path):
                return tpl
    except Exception:
        pass
    return None


def _audit_server_error(request: Request, exc: Exception, error_id: str) -> None:
    """Record unexpected 500s in the audit log so admins can review them. Never raises."""
    try:
        import uuid as _uuid

        from app.core.cookies import ACCESS_COOKIE
        from app.core.security import decode_access_token
        from app.db.session import SessionLocal
        from app.models.audit import AuditLog

        user_id = None
        token = request.cookies.get(ACCESS_COOKIE)
        if token:
            payload = decode_access_token(token)
            if payload and payload.get("sub"):
                try:
                    user_id = _uuid.UUID(payload["sub"])
                except ValueError:
                    pass
        with SessionLocal() as db:
            db.add(AuditLog(user_id=user_id, action="server_error", ip_address=client_ip(request),
                            detail=f"{request.method} {request.url.path} {type(exc).__name__}: {mask_sensitive(exc)[:150]} [{error_id}]"))
            db.commit()
    except Exception:
        logger.warning("could not write server_error audit row", exc_info=True)
