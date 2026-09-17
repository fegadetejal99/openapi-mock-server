"""Command-line interface for openapi-mock-server."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .generator import SchemaGenerator
from .inferrer import InferError, dump_spec, infer_openapi_spec, load_sample_json
from .server import ServerConfig, create_server
from .spec import OpenAPISpec, SpecError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_SPEC_ERROR = 2
EXIT_ROUTE_NOT_FOUND = 3


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="openapi-mock-server",
        description=(
            "Zero-config OpenAPI 3.x mock server with realistic schema generation, "
            "request validation, sample payload output, and schema inference."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # serve
    serve_p = subparsers.add_parser(
        "serve",
        help="Start a live HTTP mock server for an OpenAPI 3.x spec.",
    )
    serve_p.add_argument("spec", help="Path to OpenAPI 3.x JSON or YAML file.")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080).")
    serve_p.add_argument(
        "--status-code",
        type=int,
        default=None,
        help="Force a default HTTP status code (can be overridden by Prefer header or ?__status=).",
    )
    serve_p.add_argument(
        "--delay-ms",
        type=int,
        default=0,
        help="Artificial response latency in milliseconds (default: 0).",
    )
    serve_p.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Seed for deterministic generated payloads.",
    )
    serve_p.add_argument(
        "--cors",
        action="store_true",
        help="Enable permissive CORS headers and OPTIONS preflight handling.",
    )
    serve_p.add_argument(
        "--no-validate",
        action="store_true",
        help="Disable incoming request validation.",
    )
    opt_group = serve_p.add_mutually_exclusive_group()
    opt_group.add_argument(
        "--include-optional",
        action="store_true",
        default=True,
        help="Include optional schema properties in generated responses (default).",
    )
    opt_group.add_argument(
        "--required-only",
        action="store_true",
        help="Generate only required schema properties.",
    )
    serve_p.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-request access logs.",
    )
    serve_p.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors in log output.",
    )

    # sample
    sample_p = subparsers.add_parser(
        "sample",
        help="Print a realistic sample request/response payload or curl snippet.",
    )
    sample_p.add_argument("spec", help="Path to OpenAPI 3.x JSON or YAML file.")
    sample_p.add_argument("method", help="HTTP method (GET, POST, PUT, PATCH, DELETE, ...).")
    sample_p.add_argument("path", help="Endpoint path or template (e.g. /orders/ord-1 or /orders/{id}).")
    sample_p.add_argument(
        "--request",
        action="store_true",
        help="Generate a sample request body instead of a response payload.",
    )
    sample_p.add_argument(
        "--status-code",
        type=int,
        default=None,
        help="Select a specific response status code.",
    )
    sample_p.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Seed for deterministic payload generation.",
    )
    sample_opt = sample_p.add_mutually_exclusive_group()
    sample_opt.add_argument(
        "--include-optional",
        action="store_true",
        default=True,
        help="Include optional schema properties (default).",
    )
    sample_opt.add_argument(
        "--required-only",
        action="store_true",
        help="Include only required schema properties.",
    )
    sample_p.add_argument(
        "--curl",
        action="store_true",
        help="Print a ready-to-run curl command instead of raw JSON.",
    )
    sample_p.add_argument(
        "--base-url",
        default="http://127.0.0.1:8080",
        help="Base URL used with --curl (default: http://127.0.0.1:8080).",
    )

    # infer
    infer_p = subparsers.add_parser(
        "infer",
        help="Infer a starter OpenAPI 3.0.3 schema from a sample JSON file.",
    )
    infer_p.add_argument("sample_file", help="Path to a sample JSON file.")
    infer_p.add_argument(
        "--path",
        default="/items",
        help="API path to generate in the spec (default: /items).",
    )
    infer_p.add_argument(
        "--method",
        default="get",
        choices=("get", "post", "put", "patch", "delete"),
        help="HTTP method for the inferred operation (default: get).",
    )
    infer_p.add_argument(
        "--title",
        default=None,
        help="API title for the info section.",
    )
    infer_p.add_argument(
        "--schema-name",
        default=None,
        help="Component schema name to emit.",
    )
    infer_p.add_argument(
        "--output",
        "-o",
        default=None,
        help="Write the inferred OpenAPI spec to a file (.yaml/.yml/.json).",
    )
    infer_p.add_argument(
        "--format",
        choices=("yaml", "json"),
        default=None,
        help="Output format (defaults to file extension or yaml).",
    )

    return parser


def _cmd_serve(args: argparse.Namespace) -> int:
    try:
        spec = OpenAPISpec.from_file(args.spec)
    except SpecError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_SPEC_ERROR

    if args.port < 0 or args.port > 65535:
        print(f"Error: Invalid port {args.port}; expected 0..65535.", file=sys.stderr)
        return EXIT_ERROR
    if args.delay_ms < 0:
        print("Error: --delay-ms must be >= 0.", file=sys.stderr)
        return EXIT_ERROR
    if args.status_code is not None and not (100 <= args.status_code <= 599):
        print(f"Error: Invalid --status-code {args.status_code}; expected 100..599.", file=sys.stderr)
        return EXIT_ERROR

    config = ServerConfig(
        host=args.host,
        port=args.port,
        status_code=args.status_code,
        delay_ms=args.delay_ms,
        seed=args.seed,
        cors=args.cors,
        validate=not args.no_validate,
        include_optional=not args.required_only,
        quiet=args.quiet,
        no_color=args.no_color,
    )

    try:
        server = create_server(spec, config)
    except OSError as exc:
        print(f"Error: Failed to bind {config.host}:{config.port}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    bound_host, bound_port = server.server_address[:2]
    print(f"OpenAPI Mock Server v{__version__}")
    print(f"  Spec:       {spec.title} (OpenAPI {spec.version})")
    print(f"  Listening:  http://{bound_host}:{bound_port}")
    print(f"  Routes UI:  http://{bound_host}:{bound_port}/_mock/routes")
    print(
        f"  Options:    validate={'on' if config.validate else 'off'}, "
        f"cors={'on' if config.cors else 'off'}, "
        f"delay={config.delay_ms}ms, "
        f"seed={config.seed if config.seed is not None else 'random'}"
    )
    print(f"  Endpoints ({len(spec.routes)}):")
    for item in spec.list_routes():
        print(f"    {item['method']:<7} {item['path']}")
    print("Press Ctrl+C to stop.\n", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down mock server.")
    finally:
        server.server_close()
    return EXIT_OK


def _resolve_sample_route(spec: OpenAPISpec, method: str, path: str):
    upper_method = method.upper()
    norm_path = path if path.startswith("/") else f"/{path}"
    route, path_params, allowed = spec.find_route(upper_method, norm_path)
    if route is not None:
        return route, path_params, allowed
    # Allow matching exact OpenAPI template string such as /orders/{orderId}
    for candidate in spec.routes:
        if candidate.method == upper_method and candidate.path_template == norm_path:
            return candidate, {}, []
    return None, {}, allowed


def _format_curl(
    method: str,
    base_url: str,
    path: str,
    body: Optional[object],
) -> str:
    url = base_url.rstrip("/") + (path if path.startswith("/") else f"/{path}")
    parts = ["curl", "-i", "-X", method.upper()]
    if body is not None:
        parts.extend(["-H", "Content-Type: application/json"])
        compact = json.dumps(body, ensure_ascii=False)
        parts.extend(["-d", compact])
    parts.append(url)
    return " ".join(shlex.quote(p) for p in parts)


def _cmd_sample(args: argparse.Namespace) -> int:
    try:
        spec = OpenAPISpec.from_file(args.spec)
    except SpecError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_SPEC_ERROR

    route, path_params, allowed = _resolve_sample_route(spec, args.method, args.path)
    if route is None:
        msg = f"No route found for {args.method.upper()} {args.path}."
        if allowed:
            msg += f" Available methods for this path: {', '.join(allowed)}."
        print(f"Error: {msg}", file=sys.stderr)
        return EXIT_ROUTE_NOT_FOUND

    gen = SchemaGenerator(
        spec,
        seed=args.seed,
        include_optional=not args.required_only,
    )

    if args.curl:
        concrete_path = args.path if args.path.startswith("/") else f"/{args.path}"
        req_body: Optional[object] = None
        if route.method in ("POST", "PUT", "PATCH") or args.request:
            _req, media_obj, _schema, _mt = spec.get_request_body_media(route)
            if media_obj is not None:
                req_body = gen.generate_media(media_obj, path_params=path_params)
        print(_format_curl(route.method, args.base_url, concrete_path, req_body))
        return EXIT_OK

    if args.request:
        _req, media_obj, _schema, _mt = spec.get_request_body_media(route)
        if media_obj is None:
            print(f"Error: Route {route.method} {route.path_template} has no requestBody.", file=sys.stderr)
            return EXIT_ERROR
        payload = gen.generate_media(media_obj, path_params=path_params)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_OK

    _status, media_obj, _mt = spec.select_response(route, args.status_code)
    if media_obj is None:
        print("null")
        return EXIT_OK
    payload = gen.generate_media(media_obj, path_params=path_params)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return EXIT_OK


def _cmd_infer(args: argparse.Namespace) -> int:
    try:
        sample = load_sample_json(args.sample_file)
    except InferError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_SPEC_ERROR

    spec_dict = infer_openapi_spec(
        sample,
        path=args.path,
        title=args.title,
        schema_name=args.schema_name,
        method=args.method,
    )

    out_format = args.format
    if out_format is None and args.output:
        suffix = Path(args.output).suffix.lower()
        out_format = "json" if suffix == ".json" else "yaml"
    if out_format is None:
        out_format = "yaml"

    rendered = dump_spec(spec_dict, out_format)
    if args.output:
        out_path = Path(args.output)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            print(f"Error: Failed to write '{out_path}': {exc}", file=sys.stderr)
            return EXIT_ERROR
        print(f"Wrote OpenAPI 3.0.3 spec to {out_path}")
    else:
        print(rendered, end="")
    return EXIT_OK


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "sample":
        return _cmd_sample(args)
    if args.command == "infer":
        return _cmd_infer(args)
    parser.print_help()
    return EXIT_ERROR
