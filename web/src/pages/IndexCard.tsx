import { useState } from "react";
import { Button, Card, FieldRow, StatusMessage, TextInput, useAction } from "@arc-ui/react";
import * as api from "@client";

/** Indexes a repository on the server. The demo has no server and leaves the card out. */
export function IndexCard({ onIndexed }: { onIndexed: () => void }) {
  const [path, setPath] = useState("");
  const { run, busy, error, notice } = useAction();
  if (__AXON_DEMO__) return null;

  const index = () => run(async () => {
    const result = await api.indexRepo(path);
    onIndexed();
    return result;
  }, ({ repo, nodes, edges, unresolved }) =>
    `Indexed ${repo}: ${nodes} nodes, ${edges} edges, ${unresolved.length} unresolved.`);
  return (
    <Card>
      <form onSubmit={(event) => { event.preventDefault(); void index(); }}>
        <FieldRow>
          <TextInput label="Index a repo on the server (needs axon.yaml)" placeholder="/path/to/repo"
            value={path} onChange={(event) => setPath(event.target.value)} />
          <Button type="submit" variant="primary" disabled={!path} busy={busy}>Index</Button>
        </FieldRow>
        <StatusMessage busy={busy} busyLabel="Indexing…" notice={notice} error={error && `Index failed: ${error}`} />
      </form>
    </Card>
  );
}
