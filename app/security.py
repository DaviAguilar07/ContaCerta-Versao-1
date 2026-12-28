"""Camadas de segurança HTTP: limite de requisições, tamanho de corpo, origem e cabeçalhos."""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from urllib.parse import urlparse

from fastapi import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .errors import error_body

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
HEAVY_PATHS = {"/api/backup", "/api/relatorios/csv"}
DOC_PATHS = ("/docs", "/redoc", "/openapi.json")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


def json_error(status: int, code: str, message: str, details=None, headers=None) -> JSONResponse:
    return JSONResponse(status_code=status, content=error_body(code, message, details), headers=headers)


# ----------------------------------------------------------------------- limite de taxa
class SlidingWindowLimiter:
    """Janela deslizante em memória, por chave (ex.: 'write:127.0.0.1').

    Só requisições permitidas entram na janela. O número de chaves rastreadas é limitado
    para que o próprio limitador não consuma memória sem controle.
    """

    def __init__(self, max_keys: int = 10_000) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str, limit: int, window: float, now: float | None = None) -> tuple[bool, int]:
        now = time.monotonic() if now is None else now
        with self._lock:
            queue = self._hits.get(key)
            if queue is None:
                if len(self._hits) >= self._max_keys:
                    self._evict(now, window)
                queue = self._hits[key] = deque()
            while queue and now - queue[0] >= window:
                queue.popleft()
            if len(queue) >= limit:
                return False, max(1, math.ceil(window - (now - queue[0])))
            queue.append(now)
            return True, 0

    def _evict(self, now: float, window: float) -> None:
        for key in [k for k, q in self._hits.items() if not q or now - q[-1] >= window]:
            del self._hits[key]
        while len(self._hits) >= self._max_keys:  # ainda cheio: remove a chave mais antiga
            del self._hits[next(iter(self._hits))]


def _client_key(request) -> str:
    # Usa o endereço da conexão TCP. Cabeçalhos como X-Forwarded-For podem ser forjados
    # e por isso NÃO são usados (veja o README ao publicar atrás de um proxy).
    return request.client.host if request.client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, read_limit: int, write_limit: int, heavy_limit: int, window_seconds: int):
        super().__init__(app)
        self.read_limit, self.write_limit, self.heavy_limit = read_limit, write_limit, heavy_limit
        self.window = float(window_seconds)
        self.limiter = SlidingWindowLimiter()

    async def dispatch(self, request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if path.rstrip("/") in HEAVY_PATHS:
            bucket, limit = "heavy", self.heavy_limit
        elif request.method in SAFE_METHODS:
            bucket, limit = "read", self.read_limit
        else:
            bucket, limit = "write", self.write_limit
        allowed, retry_after = self.limiter.hit(f"{bucket}:{_client_key(request)}", limit, self.window)
        if not allowed:
            return json_error(
                429, "rate_limited",
                f"Muitas requisições. Aguarde {retry_after} s e tente novamente.",
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)


# ------------------------------------------------------------------- origem (anti-CSRF)
class OriginCheckMiddleware(BaseHTTPMiddleware):
    """Bloqueia requisições que alteram dados vindas de outro site (CSRF)."""

    async def dispatch(self, request, call_next):
        if request.method not in SAFE_METHODS and request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            host = (request.headers.get("host") or "").lower()
            cross_site = request.headers.get("sec-fetch-site") == "cross-site"
            if cross_site or (origin and (origin == "null" or urlparse(origin).netloc.lower() != host)):
                return json_error(403, "forbidden_origin", "Origem da requisição não permitida.")
        return await call_next(request)


# --------------------------------------------------------------------- tamanho do corpo
class _PayloadTooLarge(HTTPException):
    def __init__(self) -> None:
        super().__init__(status_code=413)


class BodySizeLimitMiddleware:
    """Rejeita corpos maiores que `max_bytes`, com ou sem Content-Length (ASGI puro)."""

    def __init__(self, app, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > self.max_bytes
            except ValueError:
                too_big = True
            if too_big:
                response = json_error(413, "payload_too_large", "Requisição grande demais.")
                await response(scope, receive, send)
                return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _PayloadTooLarge()
            return message

        await self.app(scope, limited_receive, send)


# ------------------------------------------------------------------------- cabeçalhos
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, enable_docs: bool = False):
        super().__init__(app)
        self.enable_docs = enable_docs

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        path = request.url.path
        headers = response.headers
        if not (self.enable_docs and path.startswith(DOC_PATHS)):
            headers["Content-Security-Policy"] = CSP  # a página de docs carrega scripts de CDN
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "no-referrer"
        headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        headers["Cross-Origin-Opener-Policy"] = "same-origin"
        headers["Cross-Origin-Resource-Policy"] = "same-origin"
        headers["Cache-Control"] = "no-store" if path.startswith("/api/") else "no-cache"
        return response
