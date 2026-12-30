/* The form that corrects one API: its fields, the request they make and the words for a re-check. */
import type { CorrectionBody, IndexJobStatus } from "../../base/types.ts";

export interface CorrectionFields {
  handler: string; prompt: string;
  toRepo: string; toService: string; toMethod: string; toPath: string;
  evidenceFile: string; evidenceLine: number | null; evidenceText: string;
  suppressRepo: string; suppressService: string; suppressReason: string;
}

export const EMPTY_CORRECTION: CorrectionFields = {
  handler: "", prompt: "",
  toRepo: "", toService: "", toMethod: "GET", toPath: "",
  evidenceFile: "", evidenceLine: 1, evidenceText: "",
  suppressRepo: "", suppressService: "", suppressReason: "",
};

/** Holds only complete parts: a call needs a service and a path, a suppressed edge a reason. */
export function correctionBody(fields: CorrectionFields): CorrectionBody {
  const handler = fields.handler.trim(), prompt = fields.prompt.trim();
  const service = fields.toService.trim(), path = fields.toPath.trim();
  const reason = fields.suppressReason.trim();
  return {
    ...(handler && { handler }),
    ...(service && path && { add_calls: [{
      to_repo: fields.toRepo.trim(), to_service: service, to_method: fields.toMethod.trim(), to_path: path,
      evidence_file: fields.evidenceFile.trim(), evidence_line: fields.evidenceLine || 1,
      evidence_text: fields.evidenceText.trim(),
    }] }),
    ...(reason && { suppress: [{
      to_repo: fields.suppressRepo.trim(), to_service: fields.suppressService.trim(), reason,
    }] }),
    ...(prompt && { prompt }),
  };
}

/** Takes over what the server drafted from the prompt. The rest stays as it was typed. */
export function withDraft(fields: CorrectionFields, draft: CorrectionBody): CorrectionFields {
  const call = draft.add_calls?.[0], suppress = draft.suppress?.[0];
  return {
    ...fields,
    ...(draft.handler && { handler: draft.handler }),
    ...(call && {
      toRepo: call.to_repo ?? "", toService: call.to_service, toMethod: call.to_method, toPath: call.to_path,
      evidenceFile: call.evidence_file, evidenceLine: call.evidence_line, evidenceText: call.evidence_text,
    }),
    ...(suppress && {
      suppressRepo: suppress.to_repo ?? "", suppressService: suppress.to_service ?? "",
      suppressReason: suppress.reason,
    }),
  };
}

export function isRunning({ status }: IndexJobStatus): boolean {
  return !["done", "error", "cancelled", "interrupted"].includes(status);
}

export function hasFailed(job: IndexJobStatus): boolean {
  return !isRunning(job) && job.status !== "done";
}

export function recheckText(job: IndexJobStatus): string {
  if (isRunning(job)) return `Re-checking… ${job.phase ?? job.status}`;
  if (hasFailed(job)) return `Re-check ${job.status}: ${job.error ?? ""}`;
  return job.result?.changed === false
    ? "Re-check finished with no graph changes for this API."
    : "Re-check finished: graph updated for this API.";
}
