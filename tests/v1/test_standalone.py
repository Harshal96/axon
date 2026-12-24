from axon.v1.functions import owner_of_node
from axon.v1.indexer import IndexTimings, index_repo
from axon.v1.models import NodeKind
from axon.v1.servicemap import load_service_map, owner_match


def test_standalone_scripts_are_indexed_without_creating_a_service(tmp_path):
    (tmp_path / "axon.yaml").write_text(
        "repo: books\nservices: [{id: shelf, roots: [app]}]\n"
        "shared: [app/tools/lib]\nstandalone: [app/tools, '*.task.py']\n"
        "index: {include_unowned: false}\n"
    )
    expected = {
        "app/main.py": ("service", "shelf", "app"),
        "app/tools/run.py": ("standalone", "", "app/tools"),
        "app/tools/lib/text.py": ("shared", "", "app/tools/lib"),
        "publish.task.py": ("standalone", "", "*.task.py"),
        "other.py": ("unowned", "", ""),
    }
    sm = load_service_map(tmp_path)
    for file, ownership in expected.items():
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def run():\n    return 1\n")
        assert owner_match(sm, file) == ownership

    timings = IndexTimings()
    snap, _ = index_repo(tmp_path, use_cache=False, workers=1, timings=timings)
    assert timings.files_unowned == timings.files_skipped == 1
    assert [s.service_id for s in snap.by_kind(NodeKind.SERVICE)] == ["shelf"]
    symbols = {s.file: s for s in snap.by_kind(NodeKind.SYMBOL)}
    assert set(symbols) == set(expected) - {"other.py"}
    for file, symbol in symbols.items():
        kind, service, root = expected[file]
        assert symbol.service_id == service
        assert owner_of_node(symbol)["key"] == f"books/{kind}/{service or root}"
