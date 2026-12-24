"""The local batch command builds a fresh validated snapshot without contacting the API."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from axon.v1.models import EdgeKind, endpoint_node_id
from axon.v1.store import load_snapshot_file
from cli import app as cli_app

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/index-plugins/billing-sdk.py"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("AXON_INDEX_WORKERS", "1")
    monkeypatch.setenv("AXON_API_URL", "https://server.example")
    monkeypatch.setattr(cli_app, "_client_or_exit", lambda _: pytest.fail("unexpected API request"))


def _checkout(parent, name, service, source):
    root = parent / name
    root.mkdir()
    (root / "axon.yaml").write_text(f"repo: {name}\nservices:\n- id: {service}\n  roots: ['.']\n")
    (root / "app.py").write_text(source)
    return root


def _invoke(*args):
    return CliRunner().invoke(cli_app.app, ["index-batch", "--json", *map(str, args)])


def test_rebuild_runs_explicit_plugins_before_golden_validation(tmp_path):
    shop = _checkout(
        tmp_path,
        "shop",
        "store",
        "from fastapi import FastAPI\nimport billing_sdk\napp = FastAPI()\n"
        '@app.post("/checkout")\ndef checkout():\n    return billing_sdk.charge()\n',
    )
    billing = _checkout(
        tmp_path,
        "billing",
        "ledger",
        "from fastapi import FastAPI\napp = FastAPI()\n"
        '@app.post("/charges")\ndef charge():\n    return True\n',
    )
    (shop / "axon.golden.yaml").write_text(
        "version: 1\ncases:\n"
        "- api: {service: store, method: POST, path: /checkout}\n"
        "  expect: [{repo: billing, service: ledger, method: POST, path: /charges}]\n"
    )
    observer = tmp_path / "observer.py"
    observer.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "from axon.v1.index_plugins import IndexPlugin\n"
        "assert str(Path(__file__).parent) not in sys.path\n"
        "print('loaded observer')\n"
        "plugin = IndexPlugin(name='observer', enrich=lambda graph: None)\n"
    )
    output = tmp_path / "artifacts" / "snapshot.json"
    batch = ["--local", "--repo", shop, "--repo", billing, "--out", output]
    plugins = ["--index-plugin", EXAMPLE, "--index-plugin", observer]
    for _ in range(2):
        result = _invoke(*batch, *plugins)
        assert result.exit_code == 0, result.output
        report = json.loads(result.stdout)
        assert report["repositories"] == ["billing", "shop"]
        assert report["index_plugins"] == ["billing-sdk", "observer"]
        assert report["out"] == str(output.resolve())
        graph = load_snapshot_file(output)
        assert graph.publication_id == report["publication_id"]
        assert graph.index_plugins == report["index_plugins"]
        calls = [edge for edge in graph.edges if edge.kind == EdgeKind.CALLS_API]
        assert len(calls) == 1
        assert calls[0].props["index_plugin"] == "billing-sdk"
        assert calls[0].to_id == endpoint_node_id("billing", "ledger", "POST", "/charges")
        assert calls[0].evidence.line == 6
    previous = output.read_bytes()
    result = _invoke(*batch)
    assert result.exit_code == 1
    assert "missing expected target" in json.loads(result.stdout)["error"]
    assert output.read_bytes() == previous
    with (shop / "app.py").open("a") as source:
        source.write("# changed\n")
    assert _invoke(*batch, *plugins).exit_code == 1
    assert output.read_bytes() == previous


@pytest.mark.parametrize(
    "args",
    [
        ["--local"],
        ["--out", "graph.json"],
        ["--index-plugin", EXAMPLE],
        ["--local", "--out", "graph.json", "--api-url", "https://server.example"],
    ],
)
def test_local_options_require_explicit_local_output(args):
    assert _invoke("--repo", "checkout", *args).exit_code == 2


def test_local_batch_without_plugins_ignores_environment_and_checkout_code(tmp_path, monkeypatch):
    checkout = _checkout(tmp_path, "shop", "store", "raise RuntimeError('not a plugin')\n")
    untrusted = tmp_path / "untrusted.py"
    untrusted.write_text("raise RuntimeError('must never run')\n")
    monkeypatch.setenv("AXON_INDEX_PLUGIN", str(untrusted))
    output = tmp_path / "graph.json"
    result = _invoke("--local", "--repo", checkout, "--out", output)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["index_plugins"] == []
    assert load_snapshot_file(output).publication_id


def test_rebuild_without_a_golden_rejects_omitting_plugins(tmp_path):
    checkout = _checkout(tmp_path, "shop", "store", "pass\n")
    output = tmp_path / "graph.json"
    batch = ["--local", "--repo", checkout, "--out", output]
    assert _invoke(*batch, "--index-plugin", EXAMPLE).exit_code == 0
    before = output.read_bytes()
    result = _invoke(*batch)
    assert result.exit_code == 1 and "--index-plugin" in json.loads(result.stdout)["error"]
    assert output.read_bytes() == before


def test_rejects_untrusted_paths_before_executing_any_plugin(tmp_path):
    checkout = _checkout(tmp_path, "shop", "store", "pass\n")
    link = tmp_path / "link.py"
    link.symlink_to(checkout / "app.py")
    alias = tmp_path / "alias"
    alias.symlink_to(checkout, target_is_directory=True)
    marker = tmp_path / "executed"
    explicit = tmp_path / "explicit.py"
    explicit.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    output = tmp_path / "graph.json"
    batch = ["--local", "--repo", checkout, "--index-plugin", explicit]
    for path in ["plugin.py", "plugin.module", checkout / "app.py", link, explicit, output]:
        result = _invoke(*batch, "--out", output, "--index-plugin", path)
        assert result.exit_code == 1
        assert not marker.exists() and not output.exists()
    for path in [checkout / "graph.json", alias / "graph.json", explicit]:
        assert _invoke(*batch, "--out", path).exit_code == 1
        assert not marker.exists()


@pytest.mark.parametrize(
    "source",
    [
        "plugin = object()",
        "raise RuntimeError('failed')",
        "raise SystemExit(0)",
        "from axon.v1.index_plugins import IndexPlugin\n"
        "def fail(graph):\n    raise RuntimeError('callback failed')\n"
        "plugin = IndexPlugin(name='broken', enrich=fail)\n",
    ],
)
def test_plugin_failures_preserve_previous_snapshot(tmp_path, source):
    checkout = _checkout(tmp_path, "shop", "store", "pass\n")
    plugin = tmp_path / "broken.py"
    plugin.write_text(source)
    output = tmp_path / "graph.json"
    output.write_text("previous")
    result = _invoke("--local", "--repo", checkout, "--out", output, "--index-plugin", plugin)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
    assert output.read_text() == "previous"


def test_interrupted_write_preserves_output_and_cleans_temporary_file(tmp_path, monkeypatch):
    checkout = _checkout(tmp_path, "shop", "store", "pass\n")
    output = tmp_path / "graph.json"
    output.write_text("previous")

    def interrupt(snapshot, temporary):
        assert temporary.parent == output.parent
        temporary.write_text("partial")
        raise OSError("disk full")

    monkeypatch.setattr("cli.commands.local_batch.save_snapshot_file", interrupt)
    result = _invoke("--local", "--repo", checkout, "--out", output)
    assert result.exit_code == 1
    assert "disk full" in json.loads(result.stdout)["error"]
    assert output.read_text() == "previous"
    assert set(tmp_path.iterdir()) == {checkout, output}


def test_plugin_snapshot_import_fails_before_opening_neo4j(tmp_path, monkeypatch):
    from axon.v1.graph import GraphSnapshot
    from axon.v1.store import save_snapshot_file

    snapshot = tmp_path / "graph.json"
    save_snapshot_file(GraphSnapshot(index_plugins=["routes"]), snapshot)
    monkeypatch.setattr(cli_app, "Neo4jStore", lambda: pytest.fail("unexpected Neo4j connection"))
    result = CliRunner().invoke(cli_app.app, ["snapshot-import", "--snapshot", str(snapshot)])
    assert result.exit_code == 2
    assert "cannot replay index plugins" in result.stdout
    assert "--snapshot" in result.stdout


def test_snapshot_import_reports_rejected_publication(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from axon.v1.graph import GraphSnapshot
    from axon.v1.store import save_snapshot_file

    snapshot = tmp_path / "graph.json"
    save_snapshot_file(GraphSnapshot(), snapshot)
    store = Mock()
    store.save.side_effect = ValueError("Missing index plugin metadata on derived rows")
    monkeypatch.setattr(cli_app, "Neo4jStore", lambda: store)
    result = CliRunner().invoke(cli_app.app, ["snapshot-import", "--snapshot", str(snapshot)])
    assert result.exit_code == 1
    assert "Missing index plugin metadata" in result.stdout


def test_snapshot_can_be_exported_offline_without_reloading_plugin(tmp_path):
    checkout = _checkout(tmp_path, "shop", "store", "pass\n")
    output = tmp_path / "graph.json"
    adapter = tmp_path / "explicit.py"
    adapter.write_bytes(EXAMPLE.read_bytes())
    result = _invoke("--local", "--repo", checkout, "--out", output, "--index-plugin", adapter)
    assert result.exit_code == 0
    adapter.write_text("raise RuntimeError('snapshot must never execute this file')\n")
    cli = CliRunner()
    args = ["workspace-graph", "--snapshot", str(output), "--target-repo", "shop"]
    exported = cli.invoke(cli_app.app, args)
    assert exported.exit_code == 0
    graph = json.loads(exported.stdout)
    assert graph["index_plugins"] == ["billing-sdk"]
    assert graph["publication_id"] == json.loads(result.stdout)["publication_id"]
    assert cli.invoke(cli_app.app, [*args, "--api-url", "http://example.test"]).exit_code == 2
