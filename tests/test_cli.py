"""Tests for CLI subcommands (`sample`, `infer`, and error exit codes)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from openapi_mock_server.cli import EXIT_OK, EXIT_ROUTE_NOT_FOUND, EXIT_SPEC_ERROR, main


def _write_spec(tmp_path: Path) -> Path:
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "CLI Test API", "version": "1.0.0"},
        "paths": {
            "/orders": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["email"],
                                    "properties": {
                                        "email": {"type": "string", "format": "email"},
                                        "note": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["id"],
                                        "properties": {
                                            "id": {"type": "string", "format": "uuid"},
                                            "status": {"type": "string", "default": "pending"},
                                        },
                                    }
                                }
                            },
                        }
                    },
                }
            }
        },
    }
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    return path


def test_sample_response_request_and_curl(tmp_path: Path, capsys) -> None:
    spec_path = _write_spec(tmp_path)

    code = main(["sample", str(spec_path), "POST", "/orders", "--seed", "5"])
    assert code == EXIT_OK
    resp_data = json.loads(capsys.readouterr().out)
    assert "id" in resp_data and resp_data["status"] == "pending"

    code = main(
        ["sample", str(spec_path), "POST", "/orders", "--request", "--required-only", "--seed", "5"]
    )
    assert code == EXIT_OK
    req_data = json.loads(capsys.readouterr().out)
    assert set(req_data.keys()) == {"email"}

    code = main(
        [
            "sample",
            str(spec_path),
            "POST",
            "/orders",
            "--curl",
            "--base-url",
            "http://localhost:9000",
            "--seed",
            "5",
        ]
    )
    assert code == EXIT_OK
    curl_cmd = capsys.readouterr().out.strip()
    assert curl_cmd.startswith("curl -i -X POST")
    assert "http://localhost:9000/orders" in curl_cmd
    assert "Content-Type: application/json" in curl_cmd

    code = main(["sample", str(spec_path), "GET", "/missing"])
    assert code == EXIT_ROUTE_NOT_FOUND


def test_infer_cli_writes_yaml_and_json(tmp_path: Path, capsys) -> None:
    sample_file = tmp_path / "sample.json"
    sample_file.write_text(
        json.dumps({"id": "550e8400-e29b-41d4-a716-446655440000", "email": "ops@example.com"}),
        encoding="utf-8",
    )
    out_yaml = tmp_path / "inferred.yaml"
    code = main(["infer", str(sample_file), "--path", "/users", "--output", str(out_yaml)])
    assert code == EXIT_OK
    assert out_yaml.exists()
    doc = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))
    assert doc["openapi"] == "3.0.3"
    assert "/users" in doc["paths"]

    out_json = tmp_path / "inferred.json"
    code = main(["infer", str(sample_file), "--path", "/users", "--output", str(out_json)])
    assert code == EXIT_OK
    json_doc = json.loads(out_json.read_text(encoding="utf-8"))
    assert json_doc["components"]["schemas"]["User"]["properties"]["email"]["format"] == "email"

    # Missing sample file -> exit 2
    code = main(["infer", str(tmp_path / "nope.json")])
    assert code == EXIT_SPEC_ERROR
    capsys.readouterr()


def test_serve_missing_spec_exits_2(tmp_path: Path, capsys) -> None:
    code = main(["serve", str(tmp_path / "missing.yaml")])
    assert code == EXIT_SPEC_ERROR
    assert "not found" in capsys.readouterr().err.lower()
