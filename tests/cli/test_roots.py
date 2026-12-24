import json

import pytest
from typer.testing import CliRunner

from axon.v1.servicemap import load_service_map, owner_match
from cli.app import app


def _add(repo, *args, status=0):
    result = CliRunner().invoke(app, ["roots", "add", "--repo", str(repo), "--json", *args])
    assert result.exit_code == status, result.output
    return json.loads(result.output)


def test_add_roots_preview_apply_and_repeat(tmp_path):
    path = tmp_path / "axon.yml"
    original = "# local settings\nshared: [common]\n"
    path.write_text(original)
    args = (
        "--shared",
        "common/",
        "--shared",
        "lib",
        "--standalone",
        "tools",
        "--standalone",
        "publish.py",
        "--standalone",
        "./publish.py",
    )
    preview = _add(tmp_path, *args, "--dry-run")
    assert not preview["applied"]
    assert preview["diffs"]
    assert path.read_text() == original
    applied = _add(tmp_path, *args, "--apply")
    assert applied["applied"]
    assert applied["diffs"] == preview["diffs"]
    assert path.read_text().startswith("# local settings")
    sm = load_service_map(tmp_path)
    assert sm.shared == ["common", "lib"]
    assert sm.standalone == ["tools", "publish.py"]
    assert owner_match(sm, "tools/run.py") == ("standalone", "", "tools")
    assert _add(tmp_path, *args, "--apply")["diffs"] == {}


def test_add_roots_in_global_override_preserves_generated_roots(tmp_path):
    path = tmp_path / "axon.yaml"
    original = "# axon:generated\nshared: [common]\noverrides: [local.yaml, 'apps/*/team.yaml']\n"
    path.write_text(original)
    override = tmp_path / "local.yaml"
    override.write_text("standalone: {+append: [report.py]}\n")
    args = ("--shared", "lib", "--standalone", "publish.py", "--apply")
    result = _add(tmp_path, *args)
    assert list(result["diffs"]) == [str(override.resolve())]
    assert path.read_text() == original
    assert "common" not in override.read_text()
    sm = load_service_map(tmp_path)
    assert sm.shared == ["common", "lib"]
    assert sm.standalone == ["report.py", "publish.py"]
    assert _add(tmp_path, *args)["diffs"] == {}


def test_add_roots_refuses_generated_config_without_global_override(tmp_path):
    path = tmp_path / "axon.yaml"
    original = "# axon:generated\nservices: []\n"
    path.write_text(original)
    assert "editable" in _add(tmp_path, "--standalone", "tools", "--apply", status=3)["error"]
    assert path.read_text() == original


def test_add_roots_does_not_edit_other_yaml_aliases(tmp_path):
    (tmp_path / "axon.yaml").write_text("overrides:\n  shared: &paths [lib]\n  ignore: *paths\n")
    _add(tmp_path, "--shared", "codecs", "--apply")
    sm = load_service_map(tmp_path)
    assert sm.shared == ["lib", "codecs"]
    assert sm.ignore == ["lib"]


def test_generated_override_cannot_mask_a_successful_edit(tmp_path):
    path = tmp_path / "axon.yaml"
    original = "overrides: defaults.yaml\n"
    path.write_text(original)
    (tmp_path / "defaults.yaml").write_text("# axon:generated\nstandalone: [tools]\n")
    assert "append" in _add(tmp_path, "--standalone", "output.py", "--apply", status=3)["error"]
    assert path.read_text() == original


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--shared", " "),
        ("--standalone", "../tools"),
        ("--standalone", "/tmp/tools"),
        ("--standalone", "C:/tools"),
        ("--shared", "lib", "--standalone", "lib/"),
        ("--standalone", "app"),
        ("--standalone", "sdk"),
        ("--shared", "run.py"),
    ],
)
def test_add_roots_rejects_invalid_or_conflicting_roots(tmp_path, args):
    path = tmp_path / "axon.yaml"
    original = (
        "services: [{id: kiosk, roots: [app], clients: [{id: library, paths: [sdk]}]}]\n"
        "standalone: [run.py]\n"
    )
    path.write_text(original)
    assert _add(tmp_path, *args, "--apply", status=2)["error"]
    assert path.read_text() == original
