"""Integration tests against a live ephemeral MockHTTPServer."""

from __future__ import annotations

import http.client
import io
import json
import threading
import time
from typing import Iterator

import pytest

from openapi_mock_server.server import ServerConfig, create_server
from openapi_mock_server.spec import OpenAPISpec


def _build_spec() -> OpenAPISpec:
    return OpenAPISpec(
        {
            "openapi": "3.0.3",
            "info": {"title": "Mock Store API", "version": "1.0.0"},
            "paths": {
                "/orders": {
                    "get": {
                        "summary": "List orders",
                        "parameters": [
                            {
                                "name": "status",
                                "in": "query",
                                "required": False,
                                "schema": {
                                    "type": "string",
                                    "enum": ["pending", "shipped"],
                                },
                            }
                        ],
                        "responses": {
                            "200": {
                                "description": "Order list",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "array",
                                            "minItems": 1,
                                            "maxItems": 2,
                                            "items": {"$ref": "#/components/schemas/Order"},
                                        }
                                    }
                                },
                            }
                        },
                    },
                    "post": {
                        "summary": "Create order",
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CreateOrder"}
                                }
                            },
                        },
                        "responses": {
                            "201": {
                                "description": "Created",
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/Order"}
                                    }
                                },
                            },
                            "404": {
                                "description": "Not Found",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "required": ["code", "message"],
                                            "properties": {
                                                "code": {"type": "string", "example": "NOT_FOUND"},
                                                "message": {
                                                    "type": "string",
                                                    "example": "Resource missing",
                                                },
                                            },
                                        }
                                    }
                                },
                            },
                        },
                    },
                },
                "/orders/{orderId}": {
                    "get": {
                        "summary": "Get order",
                        "parameters": [
                            {
                                "name": "orderId",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                        "responses": {
                            "200": {
                                "description": "Order",
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/Order"}
                                    }
                                },
                            }
                        },
                    },
                    "put": {
                        "summary": "Replace order",
                        "parameters": [
                            {
                                "name": "orderId",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CreateOrder"}
                                }
                            },
                        },
                        "responses": {
                            "200": {
                                "description": "Updated",
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/Order"}
                                    }
                                },
                            }
                        },
                    },
                    "delete": {
                        "summary": "Delete order",
                        "parameters": [
                            {
                                "name": "orderId",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                        "responses": {"204": {"description": "Deleted"}},
                    },
                },
            },
            "components": {
                "schemas": {
                    "CreateOrder": {
                        "type": "object",
                        "required": ["customerEmail", "total"],
                        "properties": {
                            "customerEmail": {"type": "string", "format": "email"},
                            "total": {"type": "number", "minimum": 1},
                        },
                    },
                    "Order": {
                        "type": "object",
                        "required": ["orderId", "customerEmail", "status", "total"],
                        "properties": {
                            "orderId": {"type": "string"},
                            "customerEmail": {"type": "string", "format": "email"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "shipped"],
                            },
                            "total": {"type": "number", "minimum": 1, "maximum": 500},
                        },
                    },
                }
            },
        }
    )


def _start_server(config: ServerConfig) -> tuple[object, int, threading.Thread]:
    log_buf = io.StringIO()
    server = create_server(_build_spec(), config, log_stream=log_buf)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def _request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


@pytest.fixture
def live_port() -> Iterator[int]:
    server, port, thread = _start_server(
        ServerConfig(host="127.0.0.1", port=0, seed=42, cors=True, validate=True, no_color=True)
    )
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_crud_routes_and_deterministic_seed(live_port: int) -> None:
    s1, h1, b1 = _request(live_port, "GET", "/orders")
    s2, _, b2 = _request(live_port, "GET", "/orders")
    assert s1 == 200 and s2 == 200
    assert b1 == b2
    assert h1["access-control-allow-origin"] == "*"
    items = json.loads(b1)
    assert isinstance(items, list) and len(items) >= 1

    # Path parameter echoed into matching string property.
    s_get, _, b_get = _request(live_port, "GET", "/orders/ord-987")
    assert s_get == 200
    assert json.loads(b_get)["orderId"] == "ord-987"

    # Valid POST -> 201
    valid_body = json.dumps({"customerEmail": "a@example.com", "total": 99.5}).encode()
    s_post, _, b_post = _request(
        live_port,
        "POST",
        "/orders",
        body=valid_body,
        headers={"Content-Type": "application/json"},
    )
    assert s_post == 201
    assert "orderId" in json.loads(b_post)

    # Invalid POST -> 422
    s_bad, _, b_bad = _request(
        live_port,
        "POST",
        "/orders",
        body=json.dumps({"total": "wrong"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert s_bad == 422
    assert json.loads(b_bad)["status"] == 422

    # Valid PUT -> 200
    s_put, _, _ = _request(
        live_port,
        "PUT",
        "/orders/ord-987",
        body=valid_body,
        headers={"Content-Type": "application/json"},
    )
    assert s_put == 200

    # DELETE -> 204 with empty body
    s_del, _, b_del = _request(live_port, "DELETE", "/orders/ord-987")
    assert s_del == 204
    assert b_del == b""


def test_cors_preflight_and_routes_endpoint(live_port: int) -> None:
    s_opt, h_opt, _ = _request(live_port, "OPTIONS", "/orders")
    assert s_opt == 204
    assert h_opt["access-control-allow-origin"] == "*"
    assert "POST" in h_opt["access-control-allow-methods"]

    s_routes, _, b_routes = _request(live_port, "GET", "/_mock/routes")
    assert s_routes == 200
    payload = json.loads(b_routes)
    assert payload["title"] == "Mock Store API"
    assert payload["route_count"] == 5
    paths = {(r["method"], r["path"]) for r in payload["routes"]}
    assert ("GET", "/orders") in paths
    assert ("DELETE", "/orders/{orderId}") in paths


def test_status_overrides_and_errors(live_port: int) -> None:
    valid_body = json.dumps({"customerEmail": "a@example.com", "total": 25.0}).encode()

    # Prefer header override to 404 schema defined on POST /orders
    s_pref, h_pref, b_pref = _request(
        live_port,
        "POST",
        "/orders",
        body=valid_body,
        headers={"Content-Type": "application/json", "Prefer": "status=404"},
    )
    assert s_pref == 404
    assert h_pref["x-mock-status-source"] == "prefer-header"
    assert json.loads(b_pref)["code"] == "NOT_FOUND"

    # Query parameter override
    s_q, h_q, _ = _request(live_port, "GET", "/orders?__status=503")
    assert s_q == 503
    assert h_q["x-mock-status-source"] == "query"

    # Unknown route -> 404, wrong method -> 405
    s_miss, _, _ = _request(live_port, "GET", "/nonexistent")
    assert s_miss == 404
    s_405, h_405, _ = _request(live_port, "PATCH", "/orders")
    assert s_405 == 405
    assert "GET" in h_405["allow"]


def test_no_validate_and_delay_ms() -> None:
    server, port, thread = _start_server(
        ServerConfig(host="127.0.0.1", port=0, validate=False, delay_ms=40, no_color=True)
    )
    try:
        start = time.perf_counter()
        status, _, _ = _request(
            port,
            "POST",
            "/orders",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        assert status == 201
        assert elapsed_ms >= 35
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
