"""Deterministic, cycle-safe OpenAPI 3.x schema-driven payload generator."""

from __future__ import annotations

import base64
import copy
import datetime as dt
import math
import random
import uuid
from typing import Any, Optional

from .spec import OpenAPISpec

_FIRST_NAMES = ("Aarav", "Maya", "Liam", "Nora", "Zain", "Elena", "Kenji", "Priya")
_LAST_NAMES = ("Patel", "Rivera", "Chen", "Brooks", "Kowalski", "Singh", "Tanaka", "Morris")
_CITIES = ("Austin", "Berlin", "Pune", "Toronto", "Tokyo", "Dublin", "Seattle", "Lisbon")
_COUNTRIES = ("US", "DE", "IN", "CA", "JP", "IE", "PT", "GB")
_CURRENCIES = ("USD", "EUR", "GBP", "INR", "JPY", "CAD")
_WORDS = (
    "alpha",
    "bridge",
    "cloud",
    "delta",
    "ember",
    "fabric",
    "grid",
    "harbor",
    "index",
    "ledger",
    "metric",
    "node",
    "orbit",
    "pulse",
    "quartz",
    "relay",
    "signal",
    "token",
)
_DOMAINS = ("example.com", "example.org", "acme.test", "mock.local")
_TITLES = (
    "Starter Plan",
    "Wireless Keyboard",
    "USB-C Dock",
    "Annual Subscription",
    "Noise-Canceling Headset",
    "Standing Desk Lamp",
)
_ORDER_STATUSES = ("pending", "confirmed", "shipped", "delivered", "cancelled")


def _fit_string(value: str, min_len: Optional[int], max_len: Optional[int]) -> str:
    result = value
    if min_len is not None and min_len > 0:
        while len(result) < min_len:
            pad = "x" if len(result) == 0 else ("_" + _WORDS[len(result) % len(_WORDS)])
            result += pad
    if max_len is not None and max_len >= 0 and len(result) > max_len:
        result = result[:max_len]
    return result


class SchemaGenerator:
    """Generates realistic JSON-compatible values from OpenAPI 3.x schemas."""

    def __init__(
        self,
        spec: OpenAPISpec,
        *,
        seed: Optional[int] = None,
        include_optional: bool = True,
        max_depth: int = 8,
    ) -> None:
        self.spec = spec
        self.seed = seed
        self.include_optional = include_optional
        self.max_depth = max_depth
        self._rng = random.Random(seed)
        self._base_dt = dt.datetime(2026, 6, 15, 10, 30, 0, tzinfo=dt.timezone.utc)

    def clone(self, seed: Optional[int] = None) -> SchemaGenerator:
        """Create a sibling generator sharing spec/config with a fresh RNG state."""
        return SchemaGenerator(
            self.spec,
            seed=self.seed if seed is None else seed,
            include_optional=self.include_optional,
            max_depth=self.max_depth,
        )

    def generate_media(
        self,
        media_obj: Optional[dict[str, Any]],
        *,
        path_params: Optional[dict[str, str]] = None,
    ) -> Any:
        """Generate a payload from an OpenAPI media type object."""
        if not media_obj:
            return None

        if "example" in media_obj:
            return copy.deepcopy(media_obj["example"])

        examples = media_obj.get("examples")
        if isinstance(examples, dict) and examples:
            keys = sorted(examples.keys())
            chosen = examples[self._rng.choice(keys)]
            if isinstance(chosen, dict):
                resolved = self.spec.dereference(chosen)
                if "value" in resolved:
                    return copy.deepcopy(resolved["value"])

        schema = media_obj.get("schema")
        if not isinstance(schema, dict):
            return None
        value = self.generate(schema)
        if path_params and isinstance(value, dict):
            for key, raw_val in path_params.items():
                if key in value and isinstance(value[key], str):
                    value[key] = raw_val
        return value

    def generate(
        self,
        schema: Optional[dict[str, Any]],
        *,
        prop_name: str = "",
        _seen_refs: Optional[frozenset[str]] = None,
        _depth: int = 0,
    ) -> Any:
        """Generate a value matching `schema` with cycle and depth protection."""
        if not isinstance(schema, dict):
            return None

        seen = frozenset() if _seen_refs is None else _seen_refs
        if _depth > self.max_depth:
            return self._empty_for_schema(schema)

        # Follow $ref chains while guarding against recursive cycles.
        if "$ref" in schema and isinstance(schema["$ref"], str):
            ref = schema["$ref"]
            if ref in seen:
                return self._cycle_placeholder(schema)
            resolved = self.spec.resolve_ref(ref)
            siblings = {k: v for k, v in schema.items() if k != "$ref"}
            if siblings:
                merged = dict(resolved)
                merged.update(siblings)
                resolved = merged
            return self.generate(
                resolved,
                prop_name=prop_name,
                _seen_refs=seen | {ref},
                _depth=_depth + 1,
            )

        # Explicit schema-level values take priority.
        if "const" in schema:
            return copy.deepcopy(schema["const"])
        if "example" in schema:
            return copy.deepcopy(schema["example"])
        if isinstance(schema.get("examples"), list) and schema["examples"]:
            return copy.deepcopy(self._rng.choice(schema["examples"]))
        if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
            return copy.deepcopy(self._rng.choice(schema["enum"]))
        if "default" in schema:
            return copy.deepcopy(schema["default"])

        # Composition keywords.
        if "allOf" in schema and isinstance(schema["allOf"], list):
            return self._generate_all_of(schema, prop_name, seen, _depth)
        if "oneOf" in schema and isinstance(schema["oneOf"], list) and schema["oneOf"]:
            choice = self._rng.choice(schema["oneOf"])
            return self.generate(choice, prop_name=prop_name, _seen_refs=seen, _depth=_depth + 1)
        if "anyOf" in schema and isinstance(schema["anyOf"], list) and schema["anyOf"]:
            non_null = [
                sub
                for sub in schema["anyOf"]
                if isinstance(sub, dict) and sub.get("type") != "null"
            ]
            pool = non_null if non_null else schema["anyOf"]
            choice = self._rng.choice(pool)
            return self.generate(choice, prop_name=prop_name, _seen_refs=seen, _depth=_depth + 1)

        schema_type = self._normalize_type(schema)
        if schema_type == "object":
            return self._generate_object(schema, seen, _depth)
        if schema_type == "array":
            return self._generate_array(schema, prop_name, seen, _depth)
        if schema_type == "string":
            return self._generate_string(schema, prop_name)
        if schema_type == "integer":
            return self._generate_integer(schema)
        if schema_type == "number":
            return self._generate_number(schema)
        if schema_type == "boolean":
            return bool(self._rng.choice((True, False)))
        if schema_type == "null":
            return None

        return None

    def _normalize_type(self, schema: dict[str, Any]) -> str:
        raw_type = schema.get("type")
        if isinstance(raw_type, list):
            non_null = [t for t in raw_type if t != "null"]
            return str(non_null[0]) if non_null else "null"
        if isinstance(raw_type, str):
            return raw_type
        if "properties" in schema or "additionalProperties" in schema:
            return "object"
        if "items" in schema:
            return "array"
        return "string"

    def _cycle_placeholder(self, schema: dict[str, Any]) -> Any:
        # Resolve one shallow step to check declared type without recursing into properties.
        ref = schema.get("$ref")
        if isinstance(ref, str):
            try:
                target = self.spec.resolve_ref(ref)
                t = self._normalize_type(target)
                if t == "array":
                    return []
                if t == "object":
                    return None
            except Exception:
                pass
        return None

    def _empty_for_schema(self, schema: dict[str, Any]) -> Any:
        t = self._normalize_type(schema)
        if t == "array":
            return []
        if t == "object":
            return {}
        return None

    def _generate_all_of(
        self,
        parent: dict[str, Any],
        prop_name: str,
        seen: frozenset[str],
        depth: int,
    ) -> Any:
        merged_props: dict[str, Any] = {}
        merged_required: list[str] = []
        non_object_parts: list[Any] = []
        merged_meta: dict[str, Any] = {
            k: v for k, v in parent.items() if k != "allOf"
        }

        for sub in parent["allOf"]:
            if not isinstance(sub, dict):
                continue
            local_seen = seen
            if "$ref" in sub and isinstance(sub["$ref"], str):
                ref = sub["$ref"]
                if ref in local_seen:
                    continue
                local_seen = local_seen | {ref}
                sub = self.spec.resolve_ref(ref)
            if "allOf" in sub and isinstance(sub["allOf"], list):
                part = self._generate_all_of(sub, prop_name, local_seen, depth + 1)
                if isinstance(part, dict):
                    merged_props.update({k: {"const": v} for k, v in part.items()})
                else:
                    non_object_parts.append(part)
                continue
            sub_type = self._normalize_type(sub)
            if sub_type == "object" or "properties" in sub:
                props = sub.get("properties")
                if isinstance(props, dict):
                    for k, v in props.items():
                        # Preserve ref-cycle context when generating each property
                        merged_props[k] = (v, local_seen)
                for req in sub.get("required") or []:
                    if req not in merged_required:
                        merged_required.append(str(req))
            else:
                non_object_parts.append(
                    self.generate(sub, prop_name=prop_name, _seen_refs=local_seen, _depth=depth + 1)
                )

        if isinstance(merged_meta.get("properties"), dict):
            for k, v in merged_meta["properties"].items():
                merged_props[k] = (v, seen)
        for req in merged_meta.get("required") or []:
            if req not in merged_required:
                merged_required.append(str(req))

        if merged_props:
            required_set = set(merged_required)
            result: dict[str, Any] = {}
            for key, entry in merged_props.items():
                if not self.include_optional and key not in required_set:
                    continue
                if isinstance(entry, tuple) and len(entry) == 2:
                    prop_schema, prop_seen = entry
                else:
                    prop_schema, prop_seen = entry, seen
                result[key] = self.generate(
                    prop_schema,
                    prop_name=key,
                    _seen_refs=prop_seen,
                    _depth=depth + 1,
                )
            return result

        if non_object_parts:
            return non_object_parts[-1]
        return {}

    def _generate_object(
        self,
        schema: dict[str, Any],
        seen: frozenset[str],
        depth: int,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        properties = schema.get("properties")
        required = {str(r) for r in (schema.get("required") or [])}

        if isinstance(properties, dict) and properties:
            for key, prop_schema in properties.items():
                if not self.include_optional and key not in required:
                    continue
                result[str(key)] = self.generate(
                    prop_schema,
                    prop_name=str(key),
                    _seen_refs=seen,
                    _depth=depth + 1,
                )
            return result

        additional = schema.get("additionalProperties")
        if isinstance(additional, dict):
            key = self._rng.choice(_WORDS)
            result[key] = self.generate(
                additional,
                prop_name=key,
                _seen_refs=seen,
                _depth=depth + 1,
            )
        elif additional is True:
            result["key"] = "value"
        return result

    def _generate_array(
        self,
        schema: dict[str, Any],
        prop_name: str,
        seen: frozenset[str],
        depth: int,
    ) -> list[Any]:
        items_schema = schema.get("items")
        if not isinstance(items_schema, dict):
            return []

        min_items = int(schema.get("minItems", 0) or 0)
        max_items_raw = schema.get("maxItems")
        max_items = int(max_items_raw) if max_items_raw is not None else max(min_items, 2)

        if max_items < min_items:
            max_items = min_items
        # Keep generated arrays compact by default.
        target = max(min_items, 1)
        upper = min(max_items, max(target, 2))
        count = self._rng.randint(target, upper)

        # Avoid exploding nested self-referencing arrays.
        if depth >= self.max_depth - 1:
            count = min(count, max(min_items, 0))

        # Check if item is a direct cycle; if so return empty array unless minItems requires entries.
        if "$ref" in items_schema and items_schema["$ref"] in seen:
            return [] if min_items == 0 else [None] * min_items

        return [
            self.generate(
                items_schema,
                prop_name=prop_name,
                _seen_refs=seen,
                _depth=depth + 1,
            )
            for _ in range(count)
        ]

    def _generate_string(self, schema: dict[str, Any], prop_name: str) -> str:
        fmt = str(schema.get("format") or "").lower()
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        min_len_int = int(min_len) if min_len is not None else None
        max_len_int = int(max_len) if max_len is not None else None

        if fmt == "uuid":
            raw = str(uuid.UUID(int=self._rng.getrandbits(128), version=4))
            return _fit_string(raw, min_len_int, max_len_int)
        if fmt == "email":
            first = self._rng.choice(_FIRST_NAMES).lower()
            last = self._rng.choice(_LAST_NAMES).lower()
            domain = self._rng.choice(_DOMAINS)
            raw = f"{first}.{last}@{domain}"
            return _fit_string(raw, min_len_int, max_len_int)
        if fmt == "date":
            offset_days = self._rng.randint(-30, 30)
            raw = (self._base_dt + dt.timedelta(days=offset_days)).date().isoformat()
            return _fit_string(raw, min_len_int, max_len_int)
        if fmt in ("date-time", "datetime"):
            offset_mins = self._rng.randint(-10000, 10000)
            value = self._base_dt + dt.timedelta(minutes=offset_mins)
            raw = value.isoformat().replace("+00:00", "Z")
            return _fit_string(raw, min_len_int, max_len_int)
        if fmt in ("uri", "url"):
            slug = self._rng.choice(_WORDS)
            domain = self._rng.choice(_DOMAINS)
            raw = f"https://{domain}/resources/{slug}/{self._rng.randint(10, 99)}"
            return _fit_string(raw, min_len_int, max_len_int)
        if fmt == "hostname":
            sub = self._rng.choice(_WORDS)
            domain = self._rng.choice(_DOMAINS)
            return _fit_string(f"{sub}.{domain}", min_len_int, max_len_int)
        if fmt == "ipv4":
            raw = (
                f"{self._rng.randint(10, 223)}.{self._rng.randint(0, 255)}"
                f".{self._rng.randint(0, 255)}.{self._rng.randint(1, 254)}"
            )
            return _fit_string(raw, min_len_int, max_len_int)
        if fmt == "ipv6":
            groups = [f"{self._rng.randint(0, 0xFFFF):x}" for _ in range(8)]
            return _fit_string(":".join(groups), min_len_int, max_len_int)
        if fmt == "time":
            h = self._rng.randint(0, 23)
            m = self._rng.randint(0, 59)
            s = self._rng.randint(0, 59)
            return _fit_string(f"{h:02d}:{m:02d}:{s:02d}Z", min_len_int, max_len_int)
        if fmt == "byte":
            encoded = base64.b64encode(f"sample-{self._rng.choice(_WORDS)}".encode()).decode()
            return _fit_string(encoded, min_len_int, max_len_int)
        if fmt == "password":
            return _fit_string("ExamplePass1!", min_len_int, max_len_int)

        # Heuristic realistic values based on property name.
        lower = prop_name.lower()
        if "email" in lower:
            raw = f"{self._rng.choice(_FIRST_NAMES).lower()}@{self._rng.choice(_DOMAINS)}"
        elif lower == "id" or lower.endswith("_id") or lower.endswith("id"):
            raw = f"{self._rng.choice(_WORDS)}-{self._rng.randint(1000, 9999)}"
        elif "currency" in lower:
            raw = self._rng.choice(_CURRENCIES)
        elif "country" in lower:
            raw = self._rng.choice(_COUNTRIES)
        elif "city" in lower:
            raw = self._rng.choice(_CITIES)
        elif "phone" in lower or "tel" in lower:
            raw = f"+1-555-{self._rng.randint(100, 999)}-{self._rng.randint(1000, 9999)}"
        elif "status" in lower:
            raw = self._rng.choice(_ORDER_STATUSES)
        elif "url" in lower or "uri" in lower or "href" in lower or "link" in lower:
            raw = f"https://{self._rng.choice(_DOMAINS)}/{self._rng.choice(_WORDS)}"
        elif "title" in lower or "product" in lower or "item" in lower:
            raw = self._rng.choice(_TITLES)
        elif "first" in lower and "name" in lower:
            raw = self._rng.choice(_FIRST_NAMES)
        elif "last" in lower and "name" in lower:
            raw = self._rng.choice(_LAST_NAMES)
        elif "name" in lower:
            raw = f"{self._rng.choice(_FIRST_NAMES)} {self._rng.choice(_LAST_NAMES)}"
        elif "desc" in lower or "note" in lower or "comment" in lower or "message" in lower:
            w1 = self._rng.choice(_WORDS)
            w2 = self._rng.choice(_WORDS)
            raw = f"Sample {w1} {w2} description"
        elif "sku" in lower:
            raw = f"SKU-{self._rng.randint(10000, 99999)}"
        else:
            raw = f"{self._rng.choice(_WORDS)}_{self._rng.randint(1, 99)}"

        return _fit_string(raw, min_len_int, max_len_int)

    def _generate_integer(self, schema: dict[str, Any]) -> int:
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        excl_min = schema.get("exclusiveMinimum")
        excl_max = schema.get("exclusiveMaximum")

        low: Optional[int] = None
        if isinstance(excl_min, (int, float)) and not isinstance(excl_min, bool):
            low = math.floor(excl_min) + 1
        elif minimum is not None:
            low = math.ceil(float(minimum)) + (1 if excl_min is True else 0)

        high: Optional[int] = None
        if isinstance(excl_max, (int, float)) and not isinstance(excl_max, bool):
            high = math.ceil(excl_max) - 1
        elif maximum is not None:
            high = math.floor(float(maximum)) - (1 if excl_max is True else 0)

        if low is None and high is None:
            low, high = 1, 100
        elif low is None:
            low = high - 50 if high is not None else 0
        elif high is None:
            high = low + 50

        if high < low:
            return low

        multiple = schema.get("multipleOf")
        if isinstance(multiple, (int, float)) and multiple > 0:
            step = max(1, int(round(multiple)))
            first = math.ceil(low / step) * step
            last = math.floor(high / step) * step
            if first <= last:
                choices = (last - first) // step
                return first + self._rng.randint(0, choices) * step

        return self._rng.randint(low, high)

    def _generate_number(self, schema: dict[str, Any]) -> float:
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        excl_min = schema.get("exclusiveMinimum")
        excl_max = schema.get("exclusiveMaximum")

        eps = 0.01
        low: Optional[float] = None
        if isinstance(excl_min, (int, float)) and not isinstance(excl_min, bool):
            low = float(excl_min) + eps
        elif minimum is not None:
            low = float(minimum) + (eps if excl_min is True else 0.0)

        high: Optional[float] = None
        if isinstance(excl_max, (int, float)) and not isinstance(excl_max, bool):
            high = float(excl_max) - eps
        elif maximum is not None:
            high = float(maximum) - (eps if excl_max is True else 0.0)

        if low is None and high is None:
            low, high = 1.0, 250.0
        elif low is None:
            low = high - 50.0 if high is not None else 0.0
        elif high is None:
            high = low + 50.0

        if high < low:
            return round(low, 2)

        value = self._rng.uniform(low, high)
        multiple = schema.get("multipleOf")
        if isinstance(multiple, (int, float)) and multiple > 0:
            steps = round(value / multiple)
            snapped = steps * multiple
            if low <= snapped <= high:
                value = snapped
        return round(value, 2)
