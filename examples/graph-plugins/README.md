# Local graph plugins

After indexing multiple repositories on the same Axon server, run this
example from the Axon checkout.

```sh
axon workspace-graph --plugin "$PWD/examples/graph-plugins/cross-repo.py"
```

The example counts static call rows once per source and destination repository
pair. It includes standalone callers and skips local calls and unknown targets.
An empty result means no matching links were observed. Check the returned
limitations before drawing conclusions about coverage.

To focus on callers of one indexed service, add
`--target-repo finance --target-service ledger`. For a single API use
`--endpoint-id 'endpoint::finance::ledger::GET:/entries'` instead. Add
`--transitive` to either query to follow callers upstream.

## Write a plugin

1. Create a trusted executable in any language. Read one UTF-8 JSON object
   from standard input through EOF. Omitting `--plugin` prints the same data.
2. Check `format_version` is `1`. The [workspace graph](../../docs/v1.md#workspace-graph)
   includes a `publication_id`, `query`, `nodes`, `calls` and `limitations`. Ignore
   unfamiliar fields. Join `source_ids` and `target_id` to node IDs. An empty
   `source_ids` means no indexed API was found to own that caller.
3. Write results to stdout and diagnostics to stderr. Axon forwards the exit
   code. It does not parse plugin output or apply it to the graph.

The CLI invokes only the absolute executable path you supply. It starts the
process in the executable's directory with just a system `PATH` in its
environment. Use an absolute interpreter path if your interpreter lives
outside the system search path. The server never launches plugins.
**Plugins run with your operating system permissions.** Review their code
before giving them access to graph data or your machine.
