"""Read static Python registrations within one indexed service."""

from __future__ import annotations

import ast
import hashlib
import warnings
from collections import defaultdict
from pathlib import Path

from .facts import FileFacts
from .graph import GraphSnapshot
from .models import file_node_id


def module_name(facts: FileFacts) -> str:
    return facts.path[:-3].replace("/", ".").removesuffix(".__init__")


class PythonSources:
    """Resolve only unique modules. Never import application code or use stale bytes."""

    def __init__(self, root: Path, snap: GraphSnapshot, repo: str, files: list[FileFacts]) -> None:
        self.root = root.resolve()
        self.snap = snap
        self.repo = repo
        self.parsed: dict[str, ast.Module] = {}
        self.modules: dict[str, list[FileFacts]] = defaultdict(list)
        for facts in files:
            parts = module_name(facts).split(".")
            for i in range(len(parts)):
                self.modules[".".join(parts[i:])].append(facts)

    def lookup(self, module: str) -> FileFacts | None:
        files = self.modules.get(module, [])
        return files[0] if len(files) == 1 else None

    def parse(self, facts: FileFacts) -> ast.Module:
        if facts.path not in self.parsed:
            self.parsed[facts.path] = self._parse(facts.path)
        return self.parsed[facts.path]

    def _parse(self, path: str) -> ast.Module:
        marker = self.snap.nodes.get(file_node_id(self.repo, path))
        source = self.root / path
        try:
            if (
                marker
                and source.is_relative_to(self.root)
                and source.resolve() == source
                and source.is_file()
                and source.stat().st_size <= 2_000_000
            ):
                text = source.read_bytes().decode("utf-8", errors="replace")
                if hashlib.sha256(text.encode()).hexdigest() == marker.props.get("sha256"):
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", SyntaxWarning)
                        return ast.parse(text)
        except (OSError, SyntaxError, ValueError, RuntimeError):
            pass
        return ast.Module(body=[], type_ignores=[])


def assigned(body: list[ast.stmt], name: str) -> ast.expr | None:
    """Return a single direct assignment, never choose among multiple values."""
    values = [
        stmt.value
        for stmt in body
        if isinstance(stmt, (ast.Assign, ast.AnnAssign))
        for target in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target])
        if isinstance(target, ast.Name) and target.id == name
    ]
    return values[0] if len(values) == 1 else None
