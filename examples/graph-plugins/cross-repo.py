#!/usr/bin/env python3
"""Count static cross-repository call rows by caller and destination."""

import json
import sys
from collections import Counter

graph = json.load(sys.stdin)
if graph["format_version"] != 1:
    sys.exit("Expected workspace graph format 1.")

owners = {n["id"]: n["repo_id"] for n in graph["nodes"] if n["kind"] == "api"}
counts = Counter()
for call in graph["calls"]:
    target = owners.get(call["target_id"])
    if not target:
        continue
    sources = {owners[api] for api in call["source_ids"]} or {call["repo_id"]}
    for source in sources:
        if source and source != target:
            counts[source, target] += 1

print(
    json.dumps(
        {
            "publication_id": graph["publication_id"],
            "links": [
                {"from_repo": source, "to_repo": target, "calls": count}
                for (source, target), count in sorted(counts.items())
            ],
            "limitations": graph["limitations"],
        }
    )
)
