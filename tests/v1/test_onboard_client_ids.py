"""Drafted client IDs must be stable and unique across the repository."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from axon.v1.onboard import scan_repo
from axon.v1.servicemap import load_service_map
from cli.app import app


def _repo(root: Path, *directories: str) -> None:
    service = root / "services" / "orders"
    service.mkdir(parents=True)
    (service / "openapi.yaml").write_text(
        "openapi: 3.0.0\ninfo: {title: Orders, version: '1'}\npaths: {}\n"
    )
    (service / "main.py").write_text("app = FastAPI()\n")
    for directory in directories:
        path = root / directory
        path.mkdir(parents=True)
        (path / "api.py").write_text("# Swagger Codegen generated\n")


def test_local_init_keeps_distinct_clients_with_identical_filenames(tmp_path):
    _repo(tmp_path, "sdk/east/client", "sdk/west/client", "sdk/stockcli")
    result = CliRunner().invoke(app, ["init", "--repo", str(tmp_path), "--local", "--write"])
    assert result.exit_code == 0, result.output
    (service,) = load_service_map(tmp_path).services
    assert {c.id: c.paths for c in service.clients} == {
        "east-client": ["sdk/east/client"],
        "west-client": ["sdk/west/client"],
        "stockcli": ["sdk/stockcli"],
    }


def test_deeper_and_normalized_collisions_produce_stable_distinct_ids(tmp_path):
    paths = [
        "east/sdk/client",
        "west/sdk/client",
        "other/sdk-client",
        "sdk/stock_client",
        "sdk/stock-client",
    ]
    _repo(tmp_path, *reversed(paths))
    first = scan_repo(tmp_path)
    assert first.draft_yaml == scan_repo(tmp_path).draft_yaml
    clients = first.services[0]["clients"]
    assert {client["paths"][0] for client in clients} == set(paths)
    assert len({client["id"] for client in clients}) == len(paths)
    assert next(c["id"] for c in clients if c["paths"] == ["other/sdk-client"]) == "sdk-client"


def test_explicit_duplicate_ids_still_fail_validation(tmp_path):
    (tmp_path / "axon.yaml").write_text(
        "services:\n"
        "  - id: orders\n"
        "    clients:\n"
        "      - {id: client, paths: [sdk/east/client]}\n"
        "      - {id: client, paths: [sdk/west/client]}\n"
    )
    with pytest.raises(ValueError, match="duplicate clients? id"):
        load_service_map(tmp_path)
