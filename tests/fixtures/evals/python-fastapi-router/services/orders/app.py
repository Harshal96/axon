"""Eval fixture: FastAPI handler calling another service (parser input only)."""

import requests
from fastapi import APIRouter, FastAPI

from .checks import check_catalog

app = FastAPI()


def reserve(item_id):
    return {"reserved": item_id}


@app.post("/orders")
def create_order(item_id):
    reservation = reserve(item_id)
    resp = requests.put(
        f"http://catalog/v1/catalog/items/{item_id}?notify=true",
        json=reservation,
    )
    return resp.json()


checks = APIRouter(prefix="/checks")
checks.add_api_route("/status", check_catalog, methods=["GET", "POST"], operation_id="checkCatalog")
platform = APIRouter(prefix="/v1")
platform.include_router(checks, prefix="/ops")
app.include_router(platform, prefix="/internal")
app.router.add_api_route("/ready", check_catalog, operation_id="readyProbe")
