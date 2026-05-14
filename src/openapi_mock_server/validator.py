"""OpenAPI 3.x request validation for path parameters, query parameters, and JSON bodies."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from .spec import OpenAPISpec, Route


@dataclass
class ValidationIssue:
    """Single validation failure with HTTP location and field path."""

    location: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "in": self.location,
            "field": self.field,
            "message": self.message,
        }


@dataclass
class ValidationResult:
    """Aggregate validation result for an incoming HTTP request."""

    issues: list[ValidationIssue] = field(default_factory=list)
    status_code: int = 422

    @property
    def is_valid(self) -> bool:
        return not self.issues

    def to_error_payload(self) -> dict[str, Any]:
        error_label = "Bad Request" if self.status_code == 400 else "Unprocessable Entity"
        return {
            "error": error_label,
            "status": self.status_code,
            "message": "Request validation failed.",
            "details": [issue.to_dict() for issue in self.issues],
        }


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


class RequestValidator:
    """Validates incoming HTTP requests against an OpenAPI 3.x route definition."""

    def __init__(self, spec: OpenAPISpec) -> None:
        self.spec = spec

    def validate(
        self,
        route: Route,
        *,
        path_params: dict[str, str],
        query_params: dict[str, list[str]],
        raw_body: bytes,
        content_type: str = "",
    ) -> ValidationResult:
        """Validate path params, query params, and request body for `route`."""
        param_issues: list[ValidationIssue] = []
        body_issues: list[ValidationIssue] = []

        self._validate_parameters(route, path_params, query_params, param_issues)
        body_parse_error = self._validate_body(route, raw_body, content_type, body_issues)

        if param_issues and not body_issues:
            return ValidationResult(issues=param_issues, status_code=400)
        if body_parse_error:
            return ValidationResult(issues=param_issues + body_issues, status_code=400)
        if body_issues:
            return ValidationResult(issues=param_issues + body_issues, status_code=422)
        return ValidationResult()

    def _validate_parameters(
        self,
        route: Route,
        path_params: dict[str, str],
        query_params: dict[str, list[str]],
        issues: list[ValidationIssue],
    ) -> None:
        for param in route.parameters:
            name = str(param.get("name") or "")
            location = str(param.get("in") or "")
            required = bool(param.get("required", False)) or location == "path"
            schema = param.get("schema")
            resolved_schema = (
                self.spec.dereference(schema) if isinstance(schema, dict) else None
            )

            if location == "path":
                if name not in path_params or path_params[name] == "":
                    issues.append(
                        ValidationIssue("path", name, f"Missing required path parameter '{name}'.")
                    )
                    continue
                if resolved_schema:
                    self._validate_string_param("path", name, path_params[name], resolved_schema, issues)
            elif location == "query":
                values = query_params.get(name)
                if not values or values[0] == "":
                    if required:
                        issues.append(
                            ValidationIssue(
                                "query", name, f"Missing required query parameter '{name}'."
                            )
                        )
                    continue
                if resolved_schema:
                    schema_type = resolved_schema.get("type")
                    if schema_type == "array":
                        items = resolved_schema.get("items")
                        item_schema = (
                            self.spec.dereference(items) if isinstance(items, dict) else None
                        )
                        if item_schema:
                            for idx, val in enumerate(values):
                                self._validate_string_param(
                                    "query", f"{name}[{idx}]", val, item_schema, issues
                                )
                    else:
                        self._validate_string_param(
                            "query", name, values[0], resolved_schema, issues
                        )

    def _validate_string_param(
        self,
        location: str,
        name: str,
        raw_value: str,
        schema: dict[str, Any],
        issues: list[ValidationIssue],
    ) -> None:
        expected_type = schema.get("type")
        parsed: Any = raw_value
        if expected_type == "integer":
            try:
                parsed = int(raw_value)
            except ValueError:
                issues.append(
                    ValidationIssue(
                        location,
                        name,
                        f"Expected integer for '{name}', got '{raw_value}'.",
                    )
                )
                return
        elif expected_type == "number":
            try:
                parsed = float(raw_value)
            except ValueError:
                issues.append(
                    ValidationIssue(
                        location,
                        name,
                        f"Expected number for '{name}', got '{raw_value}'.",
                    )
                )
                return
        elif expected_type == "boolean":
            lower = raw_value.lower()
            if lower == "true":
                parsed = True
            elif lower == "false":
                parsed = False
            else:
                issues.append(
                    ValidationIssue(
                        location,
                        name,
                        f"Expected boolean ('true' or 'false') for '{name}', got '{raw_value}'.",
                    )
                )
                return

        if schema.get("format") == "uuid":
            try:
                uuid.UUID(raw_value)
            except ValueError:
                issues.append(
                    ValidationIssue(
                        location,
                        name,
                        f"Expected valid UUID for '{name}', got '{raw_value}'.",
                    )
                )
                return

        if "enum" in schema and isinstance(schema["enum"], list):
            if parsed not in schema["enum"]:
                allowed = ", ".join(repr(v) for v in schema["enum"])
                issues.append(
                    ValidationIssue(
                        location,
                        name,
                        f"Value {parsed!r} is not one of allowed values: [{allowed}].",
                    )
                )

    def _validate_body(
        self,
        route: Route,
        raw_body: bytes,
        content_type: str,
        issues: list[ValidationIssue],
    ) -> bool:
        """Validate request body. Returns True when body JSON cannot be parsed."""
        required, _media_obj, schema, media_type = self.spec.get_request_body_media(route)
        is_empty = len(raw_body.strip()) == 0

        if is_empty:
            if required:
                issues.append(
                    ValidationIssue("body", "$", "Request body is required.")
                )
            return False

        # Only parse/validate JSON media types.
        expects_json = (
            media_type == "application/json"
            or media_type.endswith("+json")
            or "json" in content_type.lower()
        )
        if not expects_json:
            return False

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            issues.append(
                ValidationIssue("body", "$", f"Invalid JSON request body: {exc}.")
            )
            return True

        if schema is not None:
            self._validate_value("body", "$", payload, schema, issues, frozenset())
        return False

    def _validate_value(
        self,
        location: str,
        path: str,
        value: Any,
        schema: dict[str, Any],
        issues: list[ValidationIssue],
        seen_refs: frozenset[str],
    ) -> None:
        if not isinstance(schema, dict):
            return

        if "$ref" in schema and isinstance(schema["$ref"], str):
            ref = schema["$ref"]
            if ref in seen_refs:
                return
            resolved = self.spec.resolve_ref(ref)
            siblings = {k: v for k, v in schema.items() if k != "$ref"}
            if siblings:
                merged = dict(resolved)
                merged.update(siblings)
                resolved = merged
            self._validate_value(location, path, value, resolved, issues, seen_refs | {ref})
            return

        if value is None:
            if schema.get("nullable") is True:
                return
            raw_type = schema.get("type")
            if raw_type == "null" or (isinstance(raw_type, list) and "null" in raw_type):
                return
            if "anyOf" in schema and any(
                isinstance(s, dict) and s.get("type") == "null" for s in schema["anyOf"]
            ):
                return
            if "oneOf" in schema and any(
                isinstance(s, dict) and s.get("type") == "null" for s in schema["oneOf"]
            ):
                return
            if raw_type is not None:
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"Expected type {raw_type!r}, got null.",
                    )
                )
            return

        if "allOf" in schema and isinstance(schema["allOf"], list):
            for sub in schema["allOf"]:
                if isinstance(sub, dict):
                    self._validate_value(location, path, value, sub, issues, seen_refs)

        if "oneOf" in schema and isinstance(schema["oneOf"], list) and schema["oneOf"]:
            branch_matches = 0
            for sub in schema["oneOf"]:
                if not isinstance(sub, dict):
                    continue
                trial: list[ValidationIssue] = []
                self._validate_value(location, path, value, sub, trial, seen_refs)
                if not trial:
                    branch_matches += 1
            if branch_matches == 0:
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        "Value does not match any schema in 'oneOf'.",
                    )
                )

        if "anyOf" in schema and isinstance(schema["anyOf"], list) and schema["anyOf"]:
            matched = False
            for sub in schema["anyOf"]:
                if not isinstance(sub, dict):
                    continue
                trial = []
                self._validate_value(location, path, value, sub, trial, seen_refs)
                if not trial:
                    matched = True
                    break
            if not matched:
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        "Value does not match any schema in 'anyOf'.",
                    )
                )

        if "enum" in schema and isinstance(schema["enum"], list):
            if value not in schema["enum"]:
                allowed = ", ".join(repr(v) for v in schema["enum"])
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"Value {value!r} is not one of allowed values: [{allowed}].",
                    )
                )

        raw_type = schema.get("type")
        if raw_type is not None:
            allowed_types = raw_type if isinstance(raw_type, list) else [raw_type]
            if not any(self._matches_type(value, str(t)) for t in allowed_types):
                expected = " | ".join(str(t) for t in allowed_types)
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"Expected type '{expected}', got '{_json_type_name(value)}'.",
                    )
                )
                return

        if isinstance(value, dict):
            required = schema.get("required") or []
            for req_key in required:
                if req_key not in value:
                    child = f"{path}.{req_key}" if path != "$" else str(req_key)
                    issues.append(
                        ValidationIssue(
                            location,
                            child,
                            f"Missing required property '{req_key}'.",
                        )
                    )
            properties = schema.get("properties")
            if isinstance(properties, dict):
                for key, prop_schema in properties.items():
                    if key in value and isinstance(prop_schema, dict):
                        child = f"{path}.{key}" if path != "$" else str(key)
                        self._validate_value(
                            location, child, value[key], prop_schema, issues, seen_refs
                        )
        elif isinstance(value, list):
            items_schema = schema.get("items")
            if isinstance(items_schema, dict):
                for idx, item in enumerate(value):
                    self._validate_value(
                        location, f"{path}[{idx}]", item, items_schema, issues, seen_refs
                    )
        elif isinstance(value, str):
            min_len = schema.get("minLength")
            max_len = schema.get("maxLength")
            if min_len is not None and len(value) < int(min_len):
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"String length {len(value)} is shorter than minLength {min_len}.",
                    )
                )
            if max_len is not None and len(value) > int(max_len):
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"String length {len(value)} exceeds maxLength {max_len}.",
                    )
                )
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            minimum = schema.get("minimum")
            maximum = schema.get("maximum")
            if minimum is not None and value < minimum:
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"Value {value} is less than minimum {minimum}.",
                    )
                )
            if maximum is not None and value > maximum:
                issues.append(
                    ValidationIssue(
                        location,
                        path,
                        f"Value {value} exceeds maximum {maximum}.",
                    )
                )

    @staticmethod
    def _matches_type(value: Any, expected: str) -> bool:
        if expected == "object":
            return isinstance(value, dict)
        if expected == "array":
            return isinstance(value, list)
        if expected == "string":
            return isinstance(value, str)
        if expected == "boolean":
            return isinstance(value, bool)
        if expected == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if expected == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if expected == "null":
            return value is None
        return True
