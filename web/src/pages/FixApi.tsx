import { useEffect, useRef, useState, type ChangeEvent } from "react";
import {
  Button, Card, CodeBlock, FieldGroup, Grid, NumberInput, StatusMessage, TextInput, Textarea, useAction,
  useResource,
} from "@arc-ui/react";
import type { ApiDetail, CorrectionPreview } from "@base/types";
import * as api from "@client";
import {
  EMPTY_CORRECTION, correctionBody, hasFailed, isRunning, recheckText, withDraft, type CorrectionFields,
} from "../lib/correction";

const POLL_MS = 1500;
/** After three minutes the page stops asking. */
const MAX_POLLS = 120;

/** Follows a job of the indexer until it ends. */
function useIndexJob(id: string, onDone: () => void) {
  const polls = useRef(0);
  const { data: job, error } = useResource(id || null, () => { polls.current++; return api.fetchIndexJob(id); }, {
    interval: ({ data, cause }) => !cause && data && isRunning(data) && polls.current < MAX_POLLS ? POLL_MS : null,
  });
  useEffect(() => { polls.current = 0; }, [id]);
  useEffect(() => { if (job?.status === "done") onDone(); }, [job?.status]);
  const waiting = Boolean(id) && !error && (!job || isRunning(job));
  const running = waiting && polls.current < MAX_POLLS;
  const text = waiting && !running ? "Re-check still running; refresh later to see the result."
    : job ? recheckText(job) : "";
  return { running, text, error: error || (job && hasFailed(job) ? text : "") };
}

type Step = "recheck" | "preview" | "apply";

/** Reads the sources of one API again. For HTTP it also corrects the handler and the calls in axon.yaml. */
export function FixApi({ detail, onDone }: { detail: ApiDetail; onDone: () => void }) {
  const { id, props } = detail.endpoint;
  const http = props.protocol !== "graphql";
  const [fields, setFields] = useState(EMPTY_CORRECTION);
  const [preview, setPreview] = useState<CorrectionPreview>();
  const [step, setStep] = useState<Step>();
  const [jobId, setJobId] = useState("");
  const action = useAction();
  const job = useIndexJob(jobId, onDone);
  const busy = action.busy || job.running;
  const body = correctionBody(fields);
  const complete = Boolean(body.handler || body.add_calls || body.suppress);
  const writable = preview?.correction_writable !== false;

  const start = (next: Step, work: () => Promise<void>, success?: string) => {
    setStep(next);
    setJobId("");
    void action.run(work, success);
  };
  const recheck = () => start("recheck", async () => setJobId((await api.recheckApi(id)).job_id));
  const showPreview = () => start("preview", async () => {
    const next = await api.previewCorrection(id, body);
    const { draft } = next;
    setPreview(next);
    if (draft) setFields((current) => withDraft(current, draft));
  }, "Preview ready — check the axon.yaml diff before applying.");
  const apply = () => start("apply", async () => {
    const result = await api.applyCorrection(id, body);
    setPreview(result);
    setJobId(result.job_id ?? "");
  }, "Correction written to axon.yaml.");

  const button = (own: Step, ready = true) => ({
    busy: busy && step === own,
    disabled: !ready || busy,
  });
  const field = (name: Exclude<keyof CorrectionFields, "evidenceLine">, label: string, placeholder: string) => ({
    label, placeholder, value: fields[name],
    onChange: ({ target }: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      setFields({ ...fields, [name]: target.value }),
  });
  // A correction is written before its re-check starts, so the message tells both.
  const withNotice = (message: string) => [action.notice, message].filter(Boolean).join(" ");
  const text = withNotice(job.text);
  return (
    <Card className="stack">
      <p className="muted t-sm">
        Re-check parses the source files associated with this API again.
        {http && " Corrections are written to axon.yaml."}
        {http && (detail.correction_llm_configured
          ? " A prompt can draft a correction for review; it is never applied directly."
          : " Prompt drafting is off (no LLM configured on the server); structured fields need no model.")}
      </p>
      <div>
        <Button variant="primary" onClick={recheck} {...button("recheck")}>Re-check this API</Button>
      </div>
      {http && (
        <form onSubmit={(event) => { event.preventDefault(); showPreview(); }}>
          <TextInput {...field("handler", "Correct handler (qualified symbol)", "module.Class.method")} />
          <Textarea rows={2} {...field("prompt", "Or describe what it should be (prompt draft)",
            "e.g. handled by orders.views.create_order and calls POST /score on fraud")} />
          <FieldGroup label="Add outbound call">
            <Grid min={180} stretch>
              <TextInput {...field("toRepo", "Target repository", "blank = local")} />
              <TextInput {...field("toService", "Target service", "service")} />
              <TextInput {...field("toMethod", "Target method", "GET")} />
              <TextInput {...field("toPath", "Target path", "/path")} />
              <TextInput {...field("evidenceFile", "Evidence file", "repo-relative path")} />
              <NumberInput label="Evidence line" min={1} value={fields.evidenceLine}
                onChange={(evidenceLine) => setFields({ ...fields, evidenceLine })} />
              <TextInput {...field("evidenceText", "Evidence text", "source text")} />
            </Grid>
          </FieldGroup>
          <FieldGroup label="Suppress a wrong outbound edge">
            <Grid min={180} stretch>
              <TextInput {...field("suppressRepo", "Suppress target repository", "blank = local")} />
              <TextInput {...field("suppressService", "Suppress target service", "optional")} />
              <TextInput {...field("suppressReason", "Suppress reason", "required to suppress")} />
            </Grid>
          </FieldGroup>
          <div className="row wrap">
            <Button type="submit" {...button("preview", complete || Boolean(body.prompt))}>Preview correction</Button>
            <Button variant="primary" onClick={apply} {...button("apply", complete && writable)}>
              Apply + re-check</Button>
          </div>
        </form>
      )}
      {preview && <>
        {!writable && <p className="muted t-sm">The checkout is read-only. Apply the previewed changes in a
          writable checkout and re-index it.</p>}
        {preview.warnings.map((warning) => <p key={warning} className="t-risk t-sm">{warning}</p>)}
        {Object.entries(preview.diffs).map(([file, diff]) => (
          <CodeBlock key={file} label={file} showLabel wrap code={diff} />))}
        {preview.effects.length > 0 && <p className="muted t-sm">
          Predicted effects: {preview.effects.map((effect) => String(effect.kind)).join(", ")} (MANUAL
          confidence, applied on re-check).</p>}
      </>}
      <StatusMessage busy={busy} notice={text} error={action.error || (job.error && withNotice(job.error))}
        busyLabel={text || (step === "recheck" ? "Starting re-check…" : undefined)} />
    </Card>
  );
}
