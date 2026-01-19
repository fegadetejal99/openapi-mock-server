"""OpenAPI 3.x specification loading, $ref resolution, and route matching."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote

import yaml

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")

_PARAM_PATTERN = re.compile(r"\{([^}/]+)\}")


class SpecError(ValueError):
    """Raised when an OpenAPI document cannot be loaded or is invalid."""


@dataclass
class Route:
    """Represents a single HTTP method + path operation in an OpenAPI spec."""

    method: str
    path_template: str
    operation: dict[str, Any]
    parameters: list[dict[str, Any]] = field(default_factory=list)
    regex: re.Pattern[str] = field(init=False)
    param_names: list[str] = field(default_factory=list)
    specificity: tuple[int, int, int] = field(init=False)

    def __post_init__(self) -> None:
        self.method = self.method.upper()
        parts: list[str] = []
        param_names: list[str] = []
        static_segments = 0
        total_segments = 0
        raw = self.path_template
        if not raw.startswith("/"):
            raw = "/" + raw
        self.path_template = raw

        for segment in raw.split("/"):
            if segment == "":
                continue
            total_segments += 1
            match = _PARAM_PATTERN.fullmatch(segment)
            if match:
                name = match.group(1)
                param_names.append(name)
                parts.append(f"(?P<p_{len(param_names) - 1}>[^/]+)")
            elif "{" in segment and "}" in segment:
                # Handle mixed literal + parameter segments like /files/{id}.json
                idx = 0
                seg_regex = ""
                while idx < len(segment):
                    m = _PARAM_PATTERN.search(segment, idx)
                    if not m:
                        seg_regex += re.escape(segment[idx:])
                        break
                    seg_regex += re.escape(segment[idx : m.start()])
                    param_names.append(m.group(1))
                    seg_regex += f"(?P<p_{len(param_names) - 1}>[^/]+)"
                    idx = m.end()
                parts.append(seg_regex)
            else:
                static_segments += 1
                parts.append(re.escape(segment))

        pattern = "^/" + "/".join(parts) + "/?$" if parts else "^/$"
        self.regex = re.compile(pattern)
        self.param_names = param_names
        # Prefer more static segments, then fewer params, then longer path
        self.specificity = (static_segments, -len(param_names), total_segments)

    def match(self, path: str) -> Optional[dict[str, str]]:
        """Match a concrete request path and return decoded path parameters."""
        m = self.regex.match(path)
        if not m:
            return None
        params: dict[str, str] = {}
        for idx, name in enumerate(self.param_names):
            params[name] = unquote(m.group(f"p_{idx}"))
        return params

    @property
    def summary(self) -> str:
        return str(self.operation.get("summary") or self.operation.get("operationId") or "")

    @property
    def response_codes(self) -> list[str]:
        responses = self.operation.get("responses")
        if not isinstance(responses, dict):
            return []
        return [str(code) for code in responses.keys()]


class OpenAPISpec:
    """Loaded OpenAPI 3.x document with $ref resolution and indexed routes."""

    def __init__(self, raw: dict[str, Any], source: Optional[Path] = None) -> None:
        if not isinstance(raw, dict):
            raise SpecError("OpenAPI document root must be a JSON/YAML object.")
        version = str(raw.get("openapi", ""))
        if not version.startswith("3."):
            if "swagger" in raw:
                raise SpecError(
                    f"Unsupported Swagger {raw.get('swagger')} spec; only OpenAPI 3.x is supported."
                )
            raise SpecError("Missing or invalid 'openapi' 3.x version field.")
        self.raw = raw
        self.source = source
        self.version = version
        self.title = str((raw.get("info") or {}).get("title") or "Mock API")
        self.routes: list[Route] = self._build_routes()

    @classmethod
    def from_file(cls, path: str | Path) -> OpenAPISpec:
        """Load an OpenAPI 3.x spec from a JSON or YAML file."""
        file_path = Path(path)
        if not file_path.exists():
            raise SpecError(f"Spec file not found: {file_path}")
        try:
            text = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SpecError(f"Failed to read spec file '{file_path}': {exc}") from exc

        suffix = file_path.suffix.lower()
        data: Any
        try:
            if suffix == ".json":
                data = json.loads(text)
            elif suffix in (".yaml", ".yml"):
                data = yaml.safe_load(text)
            else:
                # Auto-detect JSON first, then YAML
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = yaml.safe_load(text)
        except (json.JSONDecodeError, yaml.YAMLError) as exc:
            raise SpecError(f"Failed to parse spec file '{file_path}': {exc}") from exc

        return cls(data, source=file_path)

    def resolve_ref(self, ref: str) -> dict[str, Any]:
        """Resolve a local JSON pointer reference such as '#/components/schemas/Order'."""
        if not ref.startswith("#/"):
            raise SpecError(f"Only local JSON pointer $ref values are supported: {ref}")
        target: Any = self.raw
        for raw_token in ref[2:].split("/"):
            token = raw_token.replace("~1", "/").replace("~0", "~")
            if isinstance(target, dict) and token in target:
                target = target[token]
            elif isinstance(target, list):
                try:
                    target = target[int(token)]
                except (ValueError, IndexError) as exc:
                    raise SpecError(f"Unresolvable $ref pointer: {ref}") from exc
            else:
                raise SpecError(f"Unresolvable $ref pointer: {ref}")
        if not isinstance(target, dict):
            raise SpecError(f"Resolved $ref '{ref}' is not an object.")
        return target

    def dereference(self, obj: Any, _seen: Optional[set[str]] = None) -> dict[str, Any]:
        """Resolve chained $ref pointers on an object while guarding against direct cycles."""
        if not isinstance(obj, dict):
            return {}
        seen = set() if _seen is None else set(_seen)
        current = obj
        while "$ref" in current and isinstance(current["$ref"], str):
            ref = current["$ref"]
            if ref in seen:
                break
            seen.add(ref)
            resolved = self.resolve_ref(ref)
            # OpenAPI 3.1 allows sibling keywords alongside $ref
            siblings = {k: v for k, v in current.items() if k != "$ref"}
            if siblings:
                merged = dict(resolved)
                merged.update(siblings)
                current = merged
            else:
                current = resolved
        return current

    def _merge_parameters(
        self, path_params: list[Any], op_params: list[Any]
    ) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for item in list(path_params) + list(op_params):
            if not isinstance(item, dict):
                continue
            resolved = self.dereference(item)
            name = resolved.get("name")
            location = resolved.get("in")
            if name and location:
                merged[(str(location), str(name))] = resolved
        return list(merged.values())

    def _build_routes(self) -> list[Route]:
        paths = self.raw.get("paths") or {}
        if not isinstance(paths, dict):
            raise SpecError("OpenAPI 'paths' field must be an object.")
        routes: list[Route] = []
        for path_template, path_item in paths.items():
            if not isinstance(path_item, dict):
                continue
            resolved_path_item = self.dereference(path_item)
            path_params = resolved_path_item.get("parameters") or []
            if not isinstance(path_params, list):
                path_params = []
            for method in HTTP_METHODS:
                op = resolved_path_item.get(method)
                if not isinstance(op, dict):
                    continue
                op_params = op.get("parameters") or []
                if not isinstance(op_params, list):
                    op_params = []
                params = self._merge_parameters(path_params, op_params)
                routes.append(
                    Route(
                        method=method,
                        path_template=str(path_template),
                        operation=op,
                        parameters=params,
                    )
                )
        routes.sort(key=lambda r: (r.specificity, r.path_template, r.method), reverse=True)
        return routes

    def find_route(
        self, method: str, path: str
    ) -> tuple[Optional[Route], dict[str, str], list[str]]:
        """Find best matching route for method+path.

        Returns `(route, path_params, allowed_methods)`.
        If the path matches one or more routes for other methods, `route` is None
        and `allowed_methods` lists the methods that matched (for 405 responses).
        """
        upper = method.upper()
        matched_methods: list[str] = []
        for route in self.routes:
            params = route.match(path)
            if params is None:
                continue
            if route.method == upper:
                return route, params, []
            if route.method not in matched_methods:
                matched_methods.append(route.method)
        return None, {}, sorted(matched_methods)

    def select_response(
        self, route: Route, preferred_status: Optional[int] = None
    ) -> tuple[int, Optional[dict[str, Any]], str]:
        """Select a response status code, schema, and media type for a route."""
        responses = route.operation.get("responses") or {}
        if not isinstance(responses, dict) or not responses:
            return (preferred_status or 200), None, "application/json"

        chosen_key: Optional[str] = None
        if preferred_status is not None:
            status_str = str(preferred_status)
            if status_str in responses:
                chosen_key = status_str
            elif f"{status_str[0]}XX" in responses:
                chosen_key = f"{status_str[0]}XX"
            elif f"{status_str[0]}xx" in responses:
                chosen_key = f"{status_str[0]}xx"
            elif "default" in responses:
                chosen_key = "default"
            else:
                return preferred_status, None, "application/json"
        else:
            numeric_2xx = sorted(
                (int(k), k)
                for k in responses.keys()
                if str(k).isdigit() and 200 <= int(k) < 300
            )
            if numeric_2xx:
                chosen_key = numeric_2xx[0][1]
            elif "2XX" in responses:
                chosen_key = "2XX"
            elif "2xx" in responses:
                chosen_key = "2xx"
            elif "default" in responses:
                chosen_key = "default"
            else:
                numeric_all = sorted(
                    (int(k), k) for k in responses.keys() if str(k).isdigit()
                )
                chosen_key = numeric_all[0][1] if numeric_all else next(iter(responses.keys()))

        status_code = preferred_status or (
            int(chosen_key) if str(chosen_key).isdigit() else 200
        )
        raw_response = responses.get(chosen_key)
        if not isinstance(raw_response, dict):
            return status_code, None, "application/json"

        resolved_response = self.dereference(raw_response)
        content = resolved_response.get("content")
        if not isinstance(content, dict) or not content:
            return status_code, None, "application/json"

        # Prefer JSON media types
        media_type = None
        for candidate in content.keys():
            if candidate == "application/json" or candidate.endswith("+json"):
                media_type = candidate
                break
        if media_type is None:
            media_type = next(iter(content.keys()))

        media_obj = content.get(media_type)
        if not isinstance(media_obj, dict):
            return status_code, None, str(media_type)
        return status_code, media_obj, str(media_type)

    def get_request_body_media(
        self, route: Route
    ) -> tuple[bool, Optional[dict[str, Any]], Optional[dict[str, Any]], str]:
        """Return `(required, media_obj, schema, media_type)` for a route's requestBody."""
        raw_body = route.operation.get("requestBody")
        if not isinstance(raw_body, dict):
            return False, None, None, "application/json"
        body = self.dereference(raw_body)
        required = bool(body.get("required", False))
        content = body.get("content")
        if not isinstance(content, dict) or not content:
            return required, None, None, "application/json"

        media_type = None
        for candidate in content.keys():
            if candidate == "application/json" or candidate.endswith("+json"):
                media_type = candidate
                break
        if media_type is None:
            media_type = next(iter(content.keys()))

        media_obj = content.get(media_type)
        if not isinstance(media_obj, dict):
            return required, None, None, str(media_type)
        schema = media_obj.get("schema")
        if not isinstance(schema, dict):
            return required, media_obj, None, str(media_type)
        return required, media_obj, self.dereference(schema), str(media_type)

    def list_routes(self) -> list[dict[str, Any]]:
        """Return a JSON-serializable summary of all routes."""
        items: list[dict[str, Any]] = []
        for route in sorted(self.routes, key=lambda r: (r.path_template, r.method)):
            items.append(
                {
                    "method": route.method,
                    "path": route.path_template,
                    "summary": route.summary,
                    "responses": route.response_codes,
                }
            )
        return items
