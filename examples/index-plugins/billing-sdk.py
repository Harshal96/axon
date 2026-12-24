"""An exact, reviewed mapping for the synthetic checkout example."""

from hashlib import sha256

from axon.v1.graph import GraphSnapshot
from axon.v1.index_plugins import IndexPlugin
from axon.v1.models import (
    Confidence,
    EdgeKind,
    Evidence,
    GraphEdge,
    endpoint_node_id,
    file_node_id,
    symbol_node_id,
)

CHECKOUT = b"""from fastapi import FastAPI
import billing_sdk
app = FastAPI()
@app.post("/checkout")
def checkout():
    return billing_sdk.charge()
"""


def enrich(graph: GraphSnapshot) -> None:
    source = graph.nodes.get(file_node_id("shop", "app.py"))
    if source is None or source.props.get("sha256") != sha256(CHECKOUT).hexdigest():
        return
    caller = symbol_node_id("shop", "app.py", "checkout")
    target = endpoint_node_id("billing", "ledger", "POST", "/charges")
    if caller not in graph.nodes or target not in graph.nodes:
        return
    graph.add_edge(
        GraphEdge(
            from_id=caller,
            to_id=target,
            kind=EdgeKind.CALLS_API,
            confidence=Confidence.INFERRED,
            evidence=Evidence(file="app.py", line=6, rule="billing_sdk.charge"),
        )
    )


plugin = IndexPlugin(name="billing-sdk", enrich=enrich)
