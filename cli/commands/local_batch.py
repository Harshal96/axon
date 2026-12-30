"""Build a validated snapshot using explicitly trusted local Python files."""

import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import ModuleType
from typing import Any
from uuid import uuid4

from axon.v1.batch_index import publish_batch
from axon.v1.incremental import publication_result
from axon.v1.index_plugins import IndexPlugin
from axon.v1.indexer import index_status
from axon.v1.store import MemoryStore, save_snapshot_file


def _load_plugin(path: Path) -> IndexPlugin:
    # Execute only the named source file. Do not search sys.path, load cached
    # bytecode, or add the plugin directory to Python's import path.
    module = ModuleType(f"_axon_index_plugin_{uuid4().hex}")
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    try:
        exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
    finally:
        sys.modules.pop(module.__name__, None)
    plugin = getattr(module, "plugin", None)
    if not isinstance(plugin, IndexPlugin):
        raise ValueError(f"{path} must export an IndexPlugin named 'plugin'")
    return plugin


def export_batch(paths: list[str], out: Path, files: list[Path]) -> dict[str, Any]:
    roots = [Path(path).resolve(strict=True) for path in paths]
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"checkout is not a directory: {root}")

    def outside_checkouts(path: Path) -> Path:
        resolved = path.resolve()
        # Check both sides of symlinks, including directory aliases on
        # case-insensitive filesystems. Output parents may not exist yet.
        for candidate in (Path(os.path.abspath(path)), resolved):
            for parent in candidate.parents:
                if parent.is_dir() and any(parent.samefile(root) for root in roots):
                    raise ValueError(f"{path} must be outside all indexed checkouts")
        return resolved

    if out.is_symlink() or (out.exists() and not out.is_file()):
        raise ValueError("--out must name a regular file, not a directory or symlink")
    output = outside_checkouts(out)
    sources: list[Path] = []
    for path in files:
        if not path.is_absolute() or path.suffix != ".py":
            raise ValueError("--index-plugin requires an absolute .py file path")
        source = outside_checkouts(path)
        if source.suffix != ".py" or not source.is_file():
            raise ValueError(f"expected a Python file: {path}")
        if (output.exists() and source.samefile(output)) or any(
            source.samefile(other) for other in sources
        ):
            raise ValueError("--index-plugin paths and --out must be distinct")
        sources.append(source)

    plugins = [_load_plugin(source) for source in sources]
    store = MemoryStore(index_plugins=plugins)
    committed, repositories, losses = publish_batch(
        store, [str(root) for root in roots], local=True
    )
    result = {
        **publication_result(committed),
        "repositories": repositories,
        "repository_status": {repo: index_status(committed, repo) for repo in repositories},
        "lost_cross_repo_links": losses[:50],
        "lost_cross_repo_link_count": len(losses),
        "out": str(output),
        "index_plugins": [plugin.name for plugin in plugins],
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        save_snapshot_file(committed, temporary)
        # The prior graph is never an input to the build. Protect an existing
        # plugin publication from an accidental plain or reordered rebuild.
        if output.exists() and output.stat().st_size:
            previous = json.loads(output.read_bytes())
            if not isinstance(previous, dict) or "nodes" not in previous:
                raise ValueError("Choose a new --out path for the snapshot")
            names = previous.get("index_plugins", [])
            if names and names != committed.index_plugins:
                raise ValueError(
                    "Repeat the original --index-plugin options or use a new --out path"
                )
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return result
