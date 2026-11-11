"""Tests for sample JSON to OpenAPI 3.0.3 schema inference."""

from __future__ import annotations

import yaml

from openapi_mock_server.inferrer import detect_string_format, dump_spec, infer_openapi_spec
from openapi_mock_server.spec import OpenAPISpec


def test_detect_string_formats() -> None:
    assert detect_string_format("alice@example.com") == "email"
    assert detect_string_format("550e8400-e29b-41d4-a716-446655440000") == "uuid"
    assert detect_string_format("2026-04-12") == "date"
    assert detect_string_format("2026-04-12T08:15:30Z") == "date-time"
    assert detect_string_format("https://api.example.com/v1/orders") == "uri"
    assert detect_string_format("192.168.1.42") == "ipv4"
    assert detect_string_format("plain text") is None


def test_infer_openapi_spec_from_object_is_valid() -> None:
    sample = {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "email": "dev@example.com",
        "created_at": "2026-08-01T12:00:00Z",
        "count": 3,
        "total": 49.95,
        "paid": True,
        "tags": ["priority", "express"],
    }
    raw = infer_openapi_spec(sample, path="/orders", title="Orders Draft")
    assert raw["openapi"] == "3.0.3"
    assert raw["info"]["title"] == "Orders Draft"
    assert "/orders" in raw["paths"]
    order_schema = raw["components"]["schemas"]["Order"]
    assert order_schema["properties"]["id"]["format"] == "uuid"
    assert order_schema["properties"]["email"]["format"] == "email"
    assert order_schema["properties"]["created_at"]["format"] == "date-time"
    assert order_schema["properties"]["count"]["type"] == "integer"
    assert order_schema["properties"]["total"]["type"] == "number"
    assert order_schema["properties"]["paid"]["type"] == "boolean"
    assert set(order_schema["required"]) == set(sample.keys())

    # Round-trip through YAML and OpenAPISpec loader.
    rendered = dump_spec(raw, "yaml")
    parsed = yaml.safe_load(rendered)
    spec = OpenAPISpec(parsed)
    assert len(spec.routes) == 1


def test_infer_array_merges_required_intersection() -> None:
    sample = [
        {"id": 1, "name": "Widget", "note": "fragile"},
        {"id": 2, "name": "Gadget"},
    ]
    raw = infer_openapi_spec(sample, path="/items")
    item_schema = raw["components"]["schemas"]["Item"]
    assert set(item_schema["required"]) == {"id", "name"}
    assert "note" in item_schema["properties"]
