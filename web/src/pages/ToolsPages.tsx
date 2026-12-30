import { useState, type FormEvent } from "react";
import {
  Banner, Button, Card, CodeBlock, DescriptionList, FieldRow, List, ListItem, Page, PageBody, PageHeader,
  Section, StatusMessage, TextInput, Textarea, plural, useAction,
} from "@arc-ui/react";
import type { ImpactResult, OnboardReport } from "@base/types";
import * as api from "@client";

/** Which APIs and services a change in a local checkout affects. */
export function ImpactPage() {
  const [repoPath, setRepoPath] = useState("");
  const [files, setFiles] = useState("");
  const [result, setResult] = useState<ImpactResult>();
  const { run, busy, error } = useAction();
  const compute = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => setResult(await api.impact(
      repoPath, files.split("\n").map((file) => file.trim()).filter(Boolean))));
  };
  return (
    <Page>
      <PageHeader title="PR impact" sub="local checkout head → affected APIs and services"
        description={<>Local/head-only analysis. For indexed cross-repository callers,
          use <code className="c one-line">axon pr-impact --server</code> or{" "}
          <code className="c one-line">POST /api/v1/impact/graph</code>.</>} />
      <PageBody width="reading" className="stack">
        {__AXON_DEMO__ && <Banner tone="risk">
          Demo build: impact needs the live API. In CI, the GitHub Action runs this for you.</Banner>}
        <Card>
          <form onSubmit={compute}>
            <TextInput label="Repo path on the server" placeholder="/path/to/repo"
              value={repoPath} onChange={(event) => setRepoPath(event.target.value)} />
            <Textarea label="Changed files (one per line)" placeholder="services/payment/app.py" rows={5}
              value={files} onChange={(event) => setFiles(event.target.value)} />
            <div className="row wrap">
              <Button type="submit" variant="primary" busy={busy} disabled={__AXON_DEMO__ || !repoPath}>
                Compute affected APIs</Button>
              <StatusMessage error={error} />
            </div>
          </form>
        </Card>
        {result && (
          <Section title={plural(result.affected_apis.length, "affected API")}
            sub={`in ${result.affected_services.join(", ") || "—"}`}>
            <div className="stack">
              {result.affected_apis.length > 0 && (
                <List label="Affected APIs" framed>
                  {result.affected_apis.map((name) => (
                    <ListItem key={name} title={<span className="mono wrap-anywhere">{name}</span>} />))}
                </List>
              )}
              {result.markdown && <CodeBlock label="Summary in Markdown" code={result.markdown} />}
            </div>
          </Section>
        )}
      </PageBody>
    </Page>
  );
}

/** Scans a checkout and drafts its axon.yaml. */
export function OnboardPage() {
  const [repoPath, setRepoPath] = useState("");
  const [report, setReport] = useState<OnboardReport>();
  const { run, busy, error } = useAction();
  const scan = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => setReport(await api.onboard(repoPath)));
  };
  const evidence = Object.entries(report?.evidence ?? {});
  return (
    <Page>
      <PageHeader title="Onboard repo" sub="draft an axon.yaml service map by scanning" />
      <PageBody width="reading" className="stack">
        <Banner tone="info">
          The scan only drafts axon.yaml. Review every ambiguity, then commit it by PR.
          Agents: use the axon-onboard skill for the full workflow.
        </Banner>
        <Card>
          <form onSubmit={scan}>
            <FieldRow>
              <TextInput label="Repo path on the server" placeholder="/path/to/repo"
                hint={__AXON_DEMO__ && "Demo build: onboarding needs the live API."}
                value={repoPath} onChange={(event) => setRepoPath(event.target.value)} />
              <Button type="submit" variant="primary" busy={busy} disabled={__AXON_DEMO__ || !repoPath}>Scan</Button>
            </FieldRow>
            <StatusMessage error={error} />
          </form>
        </Card>
        {report && <>
          {report.ambiguities.map((text) => <Banner key={text} tone="risk">{text}</Banner>)}
          {evidence.length > 0 && (
            <Section title="Why these services" sub="evidence behind each drafted root">
              <DescriptionList items={evidence.map(([service, why]) => ({ label: service, value: why.join("; ") }))} />
            </Section>
          )}
          <Section title="Draft axon.yaml" sub="review, then commit by PR">
            <CodeBlock label="axon.yaml" code={report.draft_yaml} />
          </Section>
        </>}
      </PageBody>
    </Page>
  );
}
