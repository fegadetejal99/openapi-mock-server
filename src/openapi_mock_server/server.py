"""Stdlib ThreadingHTTPServer-based OpenAPI 3.x mock server."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional, TextIO
from urllib.parse import parse_qs, urlsplit

from .generator import SchemaGenerator
from .spec import OpenAPISpec
from .validator import RequestValidator

_PREFER_STATUS_RE = re.compile(r"(?:^|,|\s)status\s*=\s*(\d{3})(?:\s|,|$|;)", re.IGNORECASE)

_ANSI_RESET = "\033[0m"
_ANSI_DIM = "\033[2m"
_ANSI_GREEN = "\033[32m"
_ANSI_CYAN = "\033[36m"
_ANSI_YELLOW = "\033[33m"
_ANSI_RED = "\033[31m"
_ANSI_MAGENTA = "\033[35m"


@dataclass
class ServerConfig:
    """Runtime configuration for the OpenAPI mock HTTP server."""

    host: str = "127.0.0.1"
    port: int = 8080
    status_code: Optional[int] = None
    delay_ms: int = 0
    seed: Optional[int] = None
    cors: bool = False
    validate: bool = True
    include_optional: bool = True
    quiet: bool = False
    no_color: bool = False


def parse_prefer_status(header_value: Optional[str]) -> Optional[int]:
    """Extract numeric status code from a `Prefer: status=404` header."""
    if not header_value:
        return None
    match = _PREFER_STATUS_RE.search(header_value)
    if not match:
        return None
    code = int(match.group(1))
    if 100 <= code <= 599:
        return code
    return None


def _status_color(status: int) -> str:
    if 200 <= status < 300:
        return _ANSI_GREEN
    if 300 <= status < 400:
        return _ANSI_CYAN
    if 400 <= status < 500:
        return _ANSI_YELLOW
    return _ANSI_RED


def _method_color(method: str) -> str:
    if method == "GET":
        return _ANSI_CYAN
    if method == "POST":
        return _ANSI_GREEN
    if method in ("PUT", "PATCH"):
        return _ANSI_YELLOW
    if method == "DELETE":
        return _ANSI_RED
    return _ANSI_MAGENTA


class MockHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying OpenAPI spec, generator, validator, and config."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        spec: OpenAPISpec,
        config: ServerConfig,
        *,
        log_stream: Optional[TextIO] = None,
    ) -> None:
        self.spec = spec
        self.config = config
        self.validator = RequestValidator(spec)
        self.generator = SchemaGenerator(
            spec,
            seed=config.seed,
            include_optional=config.include_optional,
        )
        self._log_stream = sys.stdout if log_stream is None else log_stream
        self._log_lock = threading.Lock()
        self._use_color = (
            not config.no_color
            and not os.environ.get("NO_COLOR")
            and hasattr(self._log_stream, "isatty")
            and self._log_stream.isatty()
        )
        super().__init__((config.host, config.port), _MockRequestHandler)

    def make_generator(self, method: str, path_template: str, status: int) -> SchemaGenerator:
        if self.config.seed is None:
            return SchemaGenerator(
                self.spec,
                seed=None,
                include_optional=self.config.include_optional,
            )
        digest = hashlib.sha256(
            f"{self.config.seed}:{method}:{path_template}:{status}".encode("utf-8")
        ).digest()
        derived_seed = int.from_bytes(digest[:8], "big")
        return self.generator.clone(seed=derived_seed)

    def log_exchange(self, method: str, path: str, status: int, elapsed_ms: float) -> None:
        if self.config.quiet:
            return
        timestamp = time.strftime("%H:%M:%S")
        if self._use_color:
            mc = _method_color(method)
            sc = _status_color(status)
            line = (
                f"{_ANSI_DIM}[{timestamp}]{_ANSI_RESET} "
                f"{mc}{method:<7}{_ANSI_RESET} {path} -> "
                f"{sc}{status}{_ANSI_RESET} "
                f"{_ANSI_DIM}({elapsed_ms:.1f}ms){_ANSI_RESET}\n"
            )
        else:
            line = f"[{timestamp}] {method:<7} {path} -> {status} ({elapsed_ms:.1f}ms)\n"
        with self._log_lock:
            self._log_stream.write(line)
            self._log_stream.flush()


class _MockRequestHandler(BaseHTTPRequestHandler):
    """Handles mocked HTTP requests, validation, status overrides, CORS, and /_mock/routes."""

    server: MockHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress default stderr logging; MockHTTPServer.log_exchange handles output.
        return

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_OPTIONS(self) -> None:
        started = time.perf_counter()
        parsed = urlsplit(self.path)
        if self.server.config.cors:
            self._send_bytes(204, b"", content_type=None, include_body=False, extra_headers={
                "Access-Control-Max-Age": "86400",
            })
            self.server.log_exchange("OPTIONS", self.path, 204, (time.perf_counter() - started) * 1000)
            return
        self._dispatch("OPTIONS", parsed_path=parsed.path, started=started)

    def _read_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = max(0, int(raw_len))
        except ValueError:
            return b""
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _add_cors_headers(self) -> None:
        if not self.server.config.cors:
            return
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header(
            "Access-Control-Allow-Methods",
            "GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS",
        )
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, Prefer, X-Requested-With",
        )
        self.send_header("Access-Control-Expose-Headers", "X-Mock-Server, X-Mock-Status-Source")

    def _send_bytes(
        self,
        status: int,
        payload: bytes,
        *,
        content_type: Optional[str] = "application/json; charset=utf-8",
        include_body: bool = True,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        no_body_status = status in (204, 304) or 100 <= status < 200
        body = b"" if (no_body_status or not include_body) else payload
        self.send_response(status)
        if content_type and not no_body_status:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload if (not include_body and not no_body_status) else body)))
        self.send_header("X-Mock-Server", "openapi-mock-server")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self._add_cors_headers()
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        data: Any,
        *,
        include_body: bool = True,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        encoded = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            encoded,
            content_type="application/json; charset=utf-8",
            include_body=include_body,
            extra_headers=extra_headers,
        )

    def _resolve_status_override(
        self, query_params: dict[str, list[str]]
    ) -> tuple[Optional[int], str]:
        raw_query_status = query_params.get("__status")
        if raw_query_status and raw_query_status[0].isdigit():
            code = int(raw_query_status[0])
            if 100 <= code <= 599:
                return code, "query"

        prefer_status = parse_prefer_status(self.headers.get("Prefer"))
        if prefer_status is not None:
            return prefer_status, "prefer-header"

        if self.server.config.status_code is not None:
            return self.server.config.status_code, "cli-default"

        return None, "spec-default"

    def _dispatch(
        self,
        method: str,
        *,
        parsed_path: Optional[str] = None,
        started: Optional[float] = None,
    ) -> None:
        start_time = time.perf_counter() if started is None else started
        parsed = urlsplit(self.path)
        req_path = parsed.path if parsed_path is None else parsed_path
        query_params = parse_qs(parsed.query, keep_blank_values=True)
        include_body = method != "HEAD"

        if self.server.config.delay_ms > 0:
            time.sleep(self.server.config.delay_ms / 1000.0)

        # Built-in route discovery endpoint.
        if method in ("GET", "HEAD") and req_path == "/_mock/routes":
            payload = {
                "title": self.server.spec.title,
                "openapi": self.server.spec.version,
                "route_count": len(self.server.spec.routes),
                "routes": self.server.spec.list_routes(),
            }
            self._send_json(200, payload, include_body=include_body)
            self.server.log_exchange(method, self.path, 200, (time.perf_counter() - start_time) * 1000)
            return

        route, path_params, allowed_methods = self.server.spec.find_route(method, req_path)
        if route is None:
            if allowed_methods:
                self._send_json(
                    405,
                    {
                        "error": "Method Not Allowed",
                        "status": 405,
                        "message": f"Method {method} is not defined for '{req_path}'.",
                        "allowed_methods": allowed_methods,
                    },
                    include_body=include_body,
                    extra_headers={"Allow": ", ".join(allowed_methods)},
                )
                status = 405
            else:
                self._send_json(
                    404,
                    {
                        "error": "Not Found",
                        "status": 404,
                        "message": f"No mock route matches {method} {req_path}.",
                        "routes_endpoint": "/_mock/routes",
                    },
                    include_body=include_body,
                )
                status = 404
            self.server.log_exchange(method, self.path, status, (time.perf_counter() - start_time) * 1000)
            return

        raw_body = self._read_body()
        if self.server.config.validate:
            validation = self.server.validator.validate(
                route,
                path_params=path_params,
                query_params=query_params,
                raw_body=raw_body,
                content_type=self.headers.get("Content-Type", ""),
            )
            if not validation.is_valid:
                self._send_json(
                    validation.status_code,
                    validation.to_error_payload(),
                    include_body=include_body,
                )
                self.server.log_exchange(
                    method,
                    self.path,
                    validation.status_code,
                    (time.perf_counter() - start_time) * 1000,
                )
                return

        override_status, status_source = self._resolve_status_override(query_params)
        status, media_obj, media_type = self.server.spec.select_response(route, override_status)
        extra_headers = {"X-Mock-Status-Source": status_source}

        if status in (204, 304) or 100 <= status < 200:
            self._send_bytes(
                status,
                b"",
                content_type=None,
                include_body=False,
                extra_headers=extra_headers,
            )
            self.server.log_exchange(method, self.path, status, (time.perf_counter() - start_time) * 1000)
            return

        gen = self.server.make_generator(route.method, route.path_template, status)
        if media_obj is None:
            if override_status is not None:
                self._send_json(
                    status,
                    {
                        "mock": True,
                        "status": status,
                        "path": req_path,
                        "method": method,
                    },
                    include_body=include_body,
                    extra_headers=extra_headers,
                )
            else:
                self._send_bytes(
                    status,
                    b"",
                    content_type=None,
                    include_body=False,
                    extra_headers=extra_headers,
                )
            self.server.log_exchange(method, self.path, status, (time.perf_counter() - start_time) * 1000)
            return

        data = gen.generate_media(media_obj, path_params=path_params)
        if media_type == "application/json" or media_type.endswith("+json"):
            self._send_json(status, data, include_body=include_body, extra_headers=extra_headers)
        elif isinstance(data, (dict, list)):
            self._send_json(status, data, include_body=include_body, extra_headers=extra_headers)
        else:
            body_text = "" if data is None else str(data)
            self._send_bytes(
                status,
                body_text.encode("utf-8"),
                content_type=media_type,
                include_body=include_body,
                extra_headers=extra_headers,
            )
        self.server.log_exchange(method, self.path, status, (time.perf_counter() - start_time) * 1000)


def create_server(
    spec: OpenAPISpec,
    config: ServerConfig,
    *,
    log_stream: Optional[TextIO] = None,
) -> MockHTTPServer:
    """Create a configured `MockHTTPServer` instance ready to serve."""
    return MockHTTPServer(spec, config, log_stream=log_stream)
