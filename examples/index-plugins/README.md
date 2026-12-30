# Local index plugins

This synthetic example maps one reviewed SDK call to an indexed HTTP endpoint.
It adds a call only when the caller file still matches the reviewed source,
the caller symbol exists and the destination endpoint is present. Changing
the source invalidates the mapping.

Run from the Axon checkout with the CLI installed.

```sh
demo=$(mktemp -d)
mkdir "$demo/shop" "$demo/billing"
cat > "$demo/shop/axon.yaml" <<'YAML'
repo: shop
services:
  - id: store
    roots: ['.']
YAML
cat > "$demo/shop/app.py" <<'PY'
from fastapi import FastAPI
import billing_sdk
app = FastAPI()
@app.post("/checkout")
def checkout():
    return billing_sdk.charge()
PY
cat > "$demo/billing/axon.yaml" <<'YAML'
repo: billing
services:
  - id: ledger
    roots: ['.']
YAML
cat > "$demo/billing/app.py" <<'PY'
from fastapi import FastAPI
app = FastAPI()
@app.post("/charges")
def charge():
    return True
PY
cat > "$demo/shop/axon.golden.yaml" <<'YAML'
version: 1
cases:
  - api: {service: store, method: POST, path: /checkout}
    expect: [{repo: billing, service: ledger, method: POST, path: /charges}]
YAML

axon index-batch --local --repo "$demo/shop" --repo "$demo/billing" \
  --index-plugin "$PWD/examples/index-plugins/billing-sdk.py" \
  --out "$demo/snapshot.json"
```

The golden check requires the link from `POST /checkout` to `POST /charges`.
Repeat the command without `--index-plugin` to see validation fail.
The previous snapshot stays intact.

## Write an adapter

Export `plugin = IndexPlugin(name="...", enrich=enrich)` from a Python file.
The callback receives the combined `GraphSnapshot` before golden validation.
Use indexed identifiers and attach evidence to each inferred link. Repeat
`--index-plugin` for multiple adapters and supply them on every fresh build.

Only pass absolute paths to trusted Python files kept outside all indexed
checkouts. Plugins execute in the CLI process with your permissions and
access to your environment. Keep private adapters and the snapshot outside
public repositories. The HTTP API does not load plugin files.
