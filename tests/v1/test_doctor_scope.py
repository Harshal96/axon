import pytest

from axon.v1.configedit import ConfigEditor, EditError
from axon.v1.doctor import doctor


@pytest.mark.parametrize("root", [".", "./"])
def test_doctor_accepts_repository_root(tmp_path, root):
    (tmp_path / "axon.yaml").write_text(f"services: [{{id: kiosk, roots: ['{root}']}}]\n")
    assert doctor(tmp_path)["ok"]


def test_doctor_respects_excluded_tests_when_suggesting_services(tmp_path):
    config = tmp_path / "axon.yaml"
    config.write_text("services: []\nshared: [common]\n")
    for folder in ("common/tests", "common/production"):
        path = tmp_path / folder
        path.mkdir(parents=True)
        (path / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")

    def hidden():
        return [
            item["message"].split(":")[0]
            for item in doctor(tmp_path)["issues"]
            if item["code"] == "hidden-service"
        ]

    assert hidden() == ["common/production"]
    config.write_text(config.read_text() + "index: {exclude_tests: false}\n")
    assert hidden() == ["common/production", "common/tests"]


def test_editor_checks_errors_without_scanning_for_recommendations(tmp_path, monkeypatch):
    (tmp_path / "axon.yaml").write_text("services: [{id: kiosk, roots: ['.']}]\n")

    def unexpected(*args):
        pytest.fail("config validation requested source recommendations")

    monkeypatch.setattr("axon.v1.onboard.hidden_service_notes", unexpected)
    monkeypatch.setattr("axon.v1.onboard_suggestions.path_base_url_suggestions", unexpected)
    monkeypatch.setattr("axon.v1.client_discovery.suggest_base_urls", unexpected)
    editor = ConfigEditor(tmp_path)
    with pytest.raises(EditError, match="missing-root"):
        editor.patch("service:kiosk", {"roots": ["missing"]})
    plan = editor.patch("service:kiosk", {"name": "Kiosk"})
    editor.apply(plan)
    assert "Kiosk" in (tmp_path / "axon.yaml").read_text()
