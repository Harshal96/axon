"""Bounded API diagram pages. Repeat paths for context when a page fills."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from axon.v1.models import EdgeKind, GraphEdge, GraphNode

T = TypeVar("T")
Outbound = tuple[GraphEdge, GraphNode]


def page_at(pages: Iterator[T], number: int) -> tuple[T, int, bool]:
    """Keep the last page of a shorter band while the other band advances."""
    current = next(pages)
    index = 1
    for following in pages:
        if index == number:
            return current, index, True
        current = following
        index += 1
    return current, index, False


@dataclass
class HandlerPage:
    symbols: set[str] = field(default_factory=set)
    calls: set[tuple[str, str]] = field(default_factory=set)
    outbound: list[Outbound] = field(default_factory=list)


def handler_pages(
    parents: dict[str, str | None], out: dict[str, list[GraphEdge]], outbound: list[Outbound]
) -> Iterator[HandlerPage]:
    """Pack whole paths into each page, including calls that cross page boundaries."""

    def units() -> Iterator[tuple[str, str | None, Outbound | None]]:
        # Give API targets priority. Keep implementation-only edges and isolated
        # handlers reachable too, without materializing an unbounded list.
        for pair in outbound:
            yield pair[0].from_id, None, pair
        for sid, parent in parents.items():
            if parent is None:
                yield sid, None, None
            for child in sorted(
                {
                    e.to_id
                    for e in out.get(sid, [])
                    if e.kind == EdgeKind.CALLS and e.to_id in parents
                }
            ):
                yield sid, child, None

    page = HandlerPage()
    for source, child, target in units():
        symbols: set[str] = set()
        calls: set[tuple[str, str]] = set()
        if child is not None:
            calls.add((source, child))
        for sid in (source, child):
            while sid is not None and sid not in symbols:
                symbols.add(sid)
                parent = parents[sid]
                if parent is not None:
                    calls.add((parent, sid))
                sid = parent
        # Each individual unit fits because paths are at most 12 hops long.
        if (
            len(page.symbols | symbols) > 200
            or len(page.calls | calls) > 400
            or (target is not None and len(page.outbound) >= 200)
        ):
            yield page
            page = HandlerPage()
        page.symbols.update(symbols)
        page.calls.update(calls)
        if target is not None:
            page.outbound.append(target)
    yield page


def caller_pages(
    caller_ids: list[str], owners: Callable[[str], list[GraphNode]]
) -> Iterator[dict[str, list[GraphNode]]]:
    """Page owner links with their caller, even when one helper has many owners."""
    page: dict[str, list[GraphNode]] = {}
    band: set[str] = set()
    links = 0
    for sid in caller_ids:
        targets: Sequence[GraphNode | None] = owners(sid) or (None,)
        for owner in targets:
            unit = {sid, owner.id} if owner is not None else {sid}
            if len(band | unit) > 80 or links >= 200:
                yield page
                page, band, links = {}, set(), 0
            band.update(unit)
            group = page.setdefault(sid, [])
            if owner is not None:
                group.append(owner)
                links += 1
    yield page
