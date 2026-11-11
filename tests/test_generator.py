"""Tests for schema-driven payload generation and cycle protection."""

from __future__ import annotations

import datetime as dt
import ipaddress
import re
import uuid

from openapi_mock_server.generator import SchemaGenerator
from openapi_mock_server.spec import OpenAPISpec


def _make_spec(schemas: dict, paths: dict | None = None) -> OpenAPISpec:
    return OpenAPISpec(
        {
            "openapi": "3.0.3",
            "info": {"title": "Test API", "version": "1.0.0"},
            "paths": paths or {},
            "components": {"schemas": schemas},
        }
    )


def test_formats_and_constraints() -> None:
    spec = _make_spec(
        {
            "Profile": {
                "type": "object",
                "required": [
                    "id",
                    "email",
                    "birthDate",
                    "createdAt",
                    "website",
                    "host",
                    "ip",
                    "age",
                    "score",
                    "code",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "email": {"type": "string", "format": "email"},
                    "birthDate": {"type": "string", "format": "date"},
                    "createdAt": {"type": "string", "format": "date-time"},
                    "website": {"type": "string", "format": "uri"},
                    "host": {"type": "string", "format": "hostname"},
                    "ip": {"type": "string", "format": "ipv4"},
                    "age": {"type": "integer", "minimum": 18, "maximum": 65},
                    "score": {"type": "number", "minimum": 0.5, "maximum": 9.5},
                    "code": {"type": "string", "minLength": 12, "maxLength": 16},
                },
            }
        }
    )
    gen = SchemaGenerator(spec, seed=42)
    payload = gen.generate({"$ref": "#/components/schemas/Profile"})

    assert uuid.UUID(payload["id"]).version == 4
    assert re.match(r"^[^@]+@[^@]+\.[^@]+$", payload["email"])
    assert dt.date.fromisoformat(payload["birthDate"])
    assert dt.datetime.fromisoformat(payload["createdAt"].replace("Z", "+00:00"))
    assert payload["website"].startswith("https://")
    assert "." in payload["host"]
    assert ipaddress.IPv4Address(payload["ip"])
    assert 18 <= payload["age"] <= 65
    assert isinstance(payload["age"], int) and not isinstance(payload["age"], bool)
    assert 0.5 <= payload["score"] <= 9.5
    assert 12 <= len(payload["code"]) <= 16


def test_required_only_vs_include_optional() -> None:
    spec = _make_spec(
        {
            "User": {
                "type": "object",
                "required": ["id", "email"],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "email": {"type": "string", "format": "email"},
                    "nickname": {"type": "string"},
                    "bio": {"type": "string"},
                },
            }
        }
    )
    full = SchemaGenerator(spec, seed=7, include_optional=True).generate(
        {"$ref": "#/components/schemas/User"}
    )
    minimal = SchemaGenerator(spec, seed=7, include_optional=False).generate(
        {"$ref": "#/components/schemas/User"}
    )
    assert set(full.keys()) == {"id", "email", "nickname", "bio"}
    assert set(minimal.keys()) == {"id", "email"}


def test_all_of_one_of_any_of_composition() -> None:
    spec = _make_spec(
        {
            "Base": {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "string", "format": "uuid"}},
            },
            "Card": {
                "type": "object",
                "required": ["kind", "last4"],
                "properties": {
                    "kind": {"type": "string", "enum": ["card"]},
                    "last4": {"type": "string", "example": "4242"},
                },
            },
            "Bank": {
                "type": "object",
                "required": ["kind", "iban"],
                "properties": {
                    "kind": {"type": "string", "enum": ["bank"]},
                    "iban": {"type": "string", "example": "DE89370400440532013000"},
                },
            },
            "Payment": {
                "allOf": [
                    {"$ref": "#/components/schemas/Base"},
                    {
                        "type": "object",
                        "required": ["method"],
                        "properties": {
                            "method": {
                                "oneOf": [
                                    {"$ref": "#/components/schemas/Card"},
                                    {"$ref": "#/components/schemas/Bank"},
                                ]
                            },
                            "note": {
                                "anyOf": [
                                    {"type": "string", "default": "standard"},
                                    {"type": "null"},
                                ]
                            },
                        },
                    },
                ]
            },
        }
    )
    payload = SchemaGenerator(spec, seed=11).generate(
        {"$ref": "#/components/schemas/Payment"}
    )
    assert "id" in payload
    assert payload["method"]["kind"] in ("card", "bank")
    if payload["method"]["kind"] == "card":
        assert payload["method"]["last4"] == "4242"
    else:
        assert payload["method"]["iban"] == "DE89370400440532013000"
    assert payload["note"] == "standard"


def test_cycle_protection_direct_and_mutual() -> None:
    spec = _make_spec(
        {
            "Node": {
                "type": "object",
                "required": ["id"],
                "properties": {
                    "id": {"type": "string"},
                    "parent": {"$ref": "#/components/schemas/Node"},
                    "children": {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/Node"},
                    },
                },
            },
            "Author": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "books": {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/Book"},
                    },
                },
            },
            "Book": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "author": {"$ref": "#/components/schemas/Author"},
                },
            },
        }
    )
    gen = SchemaGenerator(spec, seed=99)
    node = gen.generate({"$ref": "#/components/schemas/Node"})
    assert isinstance(node, dict)
    assert "id" in node
    assert node["parent"] is None
    assert node["children"] == []

    author = gen.generate({"$ref": "#/components/schemas/Author"})
    assert isinstance(author, dict)
    assert isinstance(author["books"], list)


def test_examples_default_enum_and_determinism() -> None:
    spec = _make_spec(
        {
            "Item": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "closed", "pending"]},
                    "currency": {"type": "string", "default": "USD"},
                    "sku": {"type": "string", "example": "SKU-9001"},
                    "tag": {"type": "string", "examples": ["fast", "new", "sale"]},
                },
            }
        }
    )
    first = SchemaGenerator(spec, seed=12345).generate({"$ref": "#/components/schemas/Item"})
    second = SchemaGenerator(spec, seed=12345).generate({"$ref": "#/components/schemas/Item"})
    assert first == second
    assert first["status"] in ("open", "closed", "pending")
    assert first["currency"] == "USD"
    assert first["sku"] == "SKU-9001"
    assert first["tag"] in ("fast", "new", "sale")
