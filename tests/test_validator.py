"""Tests for OpenAPI request validation (path, query, and JSON body)."""

from __future__ import annotations

import json

from openapi_mock_server.spec import OpenAPISpec
from openapi_mock_server.validator import RequestValidator


def _sample_spec() -> OpenAPISpec:
    return OpenAPISpec(
        {
            "openapi": "3.0.3",
            "info": {"title": "Orders API", "version": "1.0.0"},
            "paths": {
                "/orders": {
                    "get": {
                        "parameters": [
                            {
                                "name": "limit",
                                "in": "query",
                                "required": True,
                                "schema": {"type": "integer"},
                            },
                            {
                                "name": "status",
                                "in": "query",
                                "required": False,
                                "schema": {
                                    "type": "string",
                                    "enum": ["pending", "shipped"],
                                },
                            },
                        ],
                        "responses": {"200": {"description": "OK"}},
                    },
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CreateOrder"}
                                }
                            },
                        },
                        "responses": {"201": {"description": "Created"}},
                    },
                },
                "/orders/{orderId}": {
                    "get": {
                        "parameters": [
                            {
                                "name": "orderId",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string", "format": "uuid"},
                            }
                        ],
                        "responses": {"200": {"description": "OK"}},
                    }
                },
            },
            "components": {
                "schemas": {
                    "CreateOrder": {
                        "type": "object",
                        "required": ["customerEmail", "status", "quantity"],
                        "properties": {
                            "customerEmail": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "confirmed"],
                            },
                            "quantity": {"type": "integer", "minimum": 1},
                            "notes": {"type": "string", "nullable": True},
                        },
                    }
                }
            },
        }
    )


def test_valid_post_body_passes() -> None:
    spec = _sample_spec()
    validator = RequestValidator(spec)
    route, path_params, _ = spec.find_route("POST", "/orders")
    assert route is not None
    body = json.dumps(
        {
            "customerEmail": "buyer@example.com",
            "status": "pending",
            "quantity": 2,
            "notes": None,
        }
    ).encode()
    result = validator.validate(
        route,
        path_params=path_params,
        query_params={},
        raw_body=body,
        content_type="application/json",
    )
    assert result.is_valid


def test_missing_required_body_fields_returns_422() -> None:
    spec = _sample_spec()
    validator = RequestValidator(spec)
    route, path_params, _ = spec.find_route("POST", "/orders")
    assert route is not None
    body = json.dumps({"customerEmail": "buyer@example.com"}).encode()
    result = validator.validate(
        route,
        path_params=path_params,
        query_params={},
        raw_body=body,
        content_type="application/json",
    )
    assert not result.is_valid
    assert result.status_code == 422
    fields = {issue.field for issue in result.issues}
    assert "status" in fields
    assert "quantity" in fields


def test_wrong_type_and_enum_return_422() -> None:
    spec = _sample_spec()
    validator = RequestValidator(spec)
    route, path_params, _ = spec.find_route("POST", "/orders")
    assert route is not None
    body = json.dumps(
        {
            "customerEmail": "buyer@example.com",
            "status": "invalid-status",
            "quantity": "not-an-int",
        }
    ).encode()
    result = validator.validate(
        route,
        path_params=path_params,
        query_params={},
        raw_body=body,
        content_type="application/json",
    )
    assert not result.is_valid
    assert result.status_code == 422
    payload = result.to_error_payload()
    assert payload["status"] == 422
    assert len(payload["details"]) >= 2


def test_bool_rejected_for_integer_field() -> None:
    spec = _sample_spec()
    validator = RequestValidator(spec)
    route, path_params, _ = spec.find_route("POST", "/orders")
    assert route is not None
    body = json.dumps(
        {
            "customerEmail": "buyer@example.com",
            "status": "pending",
            "quantity": True,
        }
    ).encode()
    result = validator.validate(
        route,
        path_params=path_params,
        query_params={},
        raw_body=body,
        content_type="application/json",
    )
    assert not result.is_valid
    assert result.status_code == 422


def test_invalid_json_returns_400() -> None:
    spec = _sample_spec()
    validator = RequestValidator(spec)
    route, path_params, _ = spec.find_route("POST", "/orders")
    assert route is not None
    result = validator.validate(
        route,
        path_params=path_params,
        query_params={},
        raw_body=b"{not valid json",
        content_type="application/json",
    )
    assert not result.is_valid
    assert result.status_code == 400


def test_missing_or_invalid_query_and_path_params_return_400() -> None:
    spec = _sample_spec()
    validator = RequestValidator(spec)
    get_orders, path_params, _ = spec.find_route("GET", "/orders")
    assert get_orders is not None

    missing = validator.validate(
        get_orders, path_params=path_params, query_params={}, raw_body=b""
    )
    assert not missing.is_valid
    assert missing.status_code == 400

    bad_enum = validator.validate(
        get_orders,
        path_params=path_params,
        query_params={"limit": ["10"], "status": ["archived"]},
        raw_body=b"",
    )
    assert not bad_enum.is_valid
    assert bad_enum.status_code == 400

    bad_uuid_route, bad_uuid_params, _ = spec.find_route("GET", "/orders/not-a-uuid")
    assert bad_uuid_route is not None
    uuid_res = validator.validate(
        bad_uuid_route, path_params=bad_uuid_params, query_params={}, raw_body=b""
    )
    assert not uuid_res.is_valid
    assert uuid_res.status_code == 400

    ok_route, ok_params, _ = spec.find_route(
        "GET", "/orders/550e8400-e29b-41d4-a716-446655440000"
    )
    assert ok_route is not None
    assert validator.validate(
        ok_route, path_params=ok_params, query_params={}, raw_body=b""
    ).is_valid
