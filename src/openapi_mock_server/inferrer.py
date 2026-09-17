"""Infer starter OpenAPI 3.0.3 schemas and specifications from sample JSON."""

from __future__ import annotations

import ipaddress
import json
import re
import uuid
from pathlib import Path
from typing import Any, Optional

import yaml

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_URI_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)


class InferError(ValueError):
    """Raised when a sample JSON input cannot be loaded or parsed."""


def detect_string_format(value: str) -> Optional[str]:
    """Detect common OpenAPI string formats from a sample string value."""
    candidate = value.strip()
    if not candidate:
        return None
    if _EMAIL_RE.match(candidate):
        return "email"
    if _URI_RE.match(candidate):
        return "uri"
    if _DATETIME_RE.match(candidate):
        return "date-time"
    if _DATE_RE.match(candidate):
        return "date"
    try:
        uuid.UUID(candidate)
        if "-" in candidate:
            return "uuid"
    except ValueError:
        pass
    try:
        ipaddress.IPv4Address(candidate)
        return "ipv4"
    except ValueError:
        pass
    return None


def _derive_schema_name(path: str) -> str:
    segments = [
        seg for seg in path.split("/") if seg and not (seg.startswith("{") and seg.endswith("}"))
    ]
    if not segments:
        return "Resource"
    raw = segments[-1]
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", raw) if p]
    if not parts:
        return "Resource"
    word = "".join(p[:1].upper() + p[1:] for p in parts)
    if len(word) > 3 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return word


def infer_schema(value: Any) -> dict[str, Any]:
    """Recursively infer an OpenAPI 3.0.3 schema object from a JSON value."""
    if value is None:
        return {"nullable": True, "type": "string"}
    if isinstance(value, bool):
        return {"type": "boolean", "example": value}
    if isinstance(value, int):
        return {"type": "integer", "example": value}
    if isinstance(value, float):
        return {"type": "number", "example": value}
    if isinstance(value, str):
        schema: dict[str, Any] = {"type": "string"}
        fmt = detect_string_format(value)
        if fmt:
            schema["format"] = fmt
        schema["example"] = value
        return schema
    if isinstance(value, list):
        if not value:
            return {"type": "array", "items": {}}
        item_schema = _merge_schemas([infer_schema(item) for item in value])
        return {"type": "array", "items": item_schema}
    if isinstance(value, dict):
        properties: dict[str, Any] = {}
        for key, prop_val in value.items():
            properties[str(key)] = infer_schema(prop_val)
        schema = {
            "type": "object",
            "properties": properties,
        }
        if properties:
            schema["required"] = list(properties.keys())
        return schema
    return {"type": "string"}


def _merge_schemas(schemas: list[dict[str, Any]]) -> dict[str, Any]:
    if not schemas:
        return {}
    if len(schemas) == 1:
        return schemas[0]

    nullable = any(s.get("nullable") is True for s in schemas)
    types = []
    for s in schemas:
        t = s.get("type")
        if t and t not in types:
            types.append(t)

    # All objects: merge properties and compute required intersection.
    if types == ["object"]:
        all_keys: list[str] = []
        prop_buckets: dict[str, list[dict[str, Any]]] = {}
        key_counts: dict[str, int] = {}
        for s in schemas:
            props = s.get("properties") or {}
            for k, v in props.items():
                if k not in prop_buckets:
                    all_keys.append(k)
                    prop_buckets[k] = []
                    key_counts[k] = 0
                prop_buckets[k].append(v)
                key_counts[k] += 1
        merged_props = {k: _merge_schemas(prop_buckets[k]) for k in all_keys}
        required = [k for k in all_keys if key_counts[k] == len(schemas)]
        result: dict[str, Any] = {"type": "object", "properties": merged_props}
        if required:
            result["required"] = required
        if nullable:
            result["nullable"] = True
        return result

    # All arrays: merge item schemas.
    if types == ["array"]:
        item_schemas = [s.get("items") for s in schemas if isinstance(s.get("items"), dict)]
        result = {"type": "array", "items": _merge_schemas(item_schemas)}
        if nullable:
            result["nullable"] = True
        return result

    # Promote integer + number -> number.
    if set(types) == {"integer", "number"}:
        result = {"type": "number"}
        example = next((s.get("example") for s in schemas if "example" in s), None)
        if example is not None:
            result["example"] = example
        if nullable:
            result["nullable"] = True
        return result

    # Homogeneous scalar type.
    if len(types) == 1:
        merged: dict[str, Any] = {"type": types[0]}
        formats = {s.get("format") for s in schemas if s.get("format")}
        if len(formats) == 1:
            merged["format"] = next(iter(formats))
        example = next((s.get("example") for s in schemas if "example" in s), None)
        if example is not None:
            merged["example"] = example
        if nullable:
            merged["nullable"] = True
        return merged

    # Heterogeneous types: emit oneOf.
    unique: list[dict[str, Any]] = []
    seen_repr: set[str] = set()
    for s in schemas:
        key = json.dumps(s, sort_keys=True)
        if key not in seen_repr:
            seen_repr.add(key)
            unique.append(s)
    result = {"oneOf": unique}
    if nullable:
        result["nullable"] = True
    return result


def infer_openapi_spec(
    sample: Any,
    *,
    path: str = "/items",
    title: Optional[str] = None,
    schema_name: Optional[str] = None,
    method: str = "get",
) -> dict[str, Any]:
    """Build a starter OpenAPI 3.0.3 document from a sample JSON payload."""
    normalized_path = path if path.startswith("/") else f"/{path}"
    http_method = method.lower()
    if isinstance(sample, list) and sample:
        item_schema = _merge_schemas([infer_schema(el) for el in sample])
        component_name = schema_name or _derive_schema_name(normalized_path)
        response_schema: dict[str, Any] = {
            "type": "array",
            "items": {"$ref": f"#/components/schemas/{component_name}"},
        }
        components_schemas = {component_name: item_schema}
    else:
        component_name = schema_name or _derive_schema_name(normalized_path)
        root_schema = infer_schema(sample)
        response_schema = {"$ref": f"#/components/schemas/{component_name}"}
        components_schemas = {component_name: root_schema}

    operation: dict[str, Any] = {
        "summary": f"{http_method.upper()} {normalized_path}",
        "responses": {
            "200": {
                "description": "Successful response",
                "content": {
                    "application/json": {
                        "schema": response_schema,
                    }
                },
            }
        },
    }

    if http_method in ("post", "put", "patch"):
        operation["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {
                    "schema": response_schema,
                }
            },
        }

    api_title = title or f"{component_name} API"
    return {
        "openapi": "3.0.3",
        "info": {
            "title": api_title,
            "version": "1.0.0",
        },
        "servers": [
            {"url": "http://127.0.0.1:8080"},
        ],
        "paths": {
            normalized_path: {
                http_method: operation,
            }
        },
        "components": {
            "schemas": components_schemas,
        },
    }


def load_sample_json(file_path: str | Path) -> Any:
    """Load and parse a sample JSON file."""
    path = Path(file_path)
    if not path.exists():
        raise InferError(f"Sample JSON file not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InferError(f"Failed to parse sample JSON '{path}': {exc}") from exc


def dump_spec(spec: dict[str, Any], fmt: str = "yaml") -> str:
    """Serialize an inferred OpenAPI spec dict to YAML or JSON."""
    if fmt == "json":
        return json.dumps(spec, indent=2, ensure_ascii=False) + "\n"
    return yaml.safe_dump(spec, sort_keys=False, allow_unicode=True)
