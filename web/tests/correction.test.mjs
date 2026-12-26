import test from "node:test";
import assert from "node:assert/strict";
import { EMPTY_CORRECTION, correctionBody, hasFailed, isRunning, recheckText, withDraft } from "../src/lib/correction.ts";

test("only complete parts of a correction are sent", () => {
  assert.deepEqual(correctionBody(EMPTY_CORRECTION), {});
  assert.deepEqual(correctionBody({ ...EMPTY_CORRECTION, toService: "stock", suppressService: "old", handler: "  " }), {});
  assert.deepEqual(correctionBody({
    ...EMPTY_CORRECTION, handler: " views.create ", prompt: " calls stock ", toRepo: "shop", toService: "stock",
    toPath: "/items ", evidenceFile: "views.py", evidenceLine: null, evidenceText: "post(url)", suppressReason: "test double",
  }), {
    handler: "views.create", prompt: "calls stock",
    add_calls: [{ to_repo: "shop", to_service: "stock", to_method: "GET", to_path: "/items",
      evidence_file: "views.py", evidence_line: 1, evidence_text: "post(url)" }],
    suppress: [{ to_repo: "", to_service: "", reason: "test double" }],
  });
});

test("a draft fills its own fields and keeps the typed ones", () => {
  const typed = { ...EMPTY_CORRECTION, handler: "mine", prompt: "calls stock", suppressReason: "test double" };
  const drafted = withDraft(typed, { add_calls: [{ to_service: "stock", to_method: "POST", to_path: "/items",
    evidence_file: "views.py", evidence_line: 12, evidence_text: "post(url)" }] });
  assert.deepEqual(drafted, { ...typed, toService: "stock", toMethod: "POST", toPath: "/items",
    evidenceFile: "views.py", evidenceLine: 12, evidenceText: "post(url)" });
  assert.equal(withDraft(typed, { handler: "views.create" }).handler, "views.create");
  assert.deepEqual(withDraft(typed, { suppress: [{ to_service: "old", reason: "gone" }] }),
    { ...typed, suppressService: "old", suppressReason: "gone" });
});

test("a re-check tells its phase, its outcome and its failure", () => {
  const job = (fields) => ({ job_id: "1", ...fields });
  assert.equal(recheckText(job({ status: "running", phase: "parse" })), "Re-checking… parse");
  assert.equal(recheckText(job({ status: "queued" })), "Re-checking… queued");
  assert.equal(recheckText(job({ status: "done", result: { changed: false } })),
    "Re-check finished with no graph changes for this API.");
  assert.equal(recheckText(job({ status: "done", result: null })), "Re-check finished: graph updated for this API.");
  assert.equal(recheckText(job({ status: "error", error: "no checkout" })), "Re-check error: no checkout");
  const states = ["queued", "running", "done", "error", "cancelled", "interrupted"].map((status) => job({ status }));
  assert.deepEqual(states.map(isRunning), [true, true, false, false, false, false]);
  assert.deepEqual(states.map(hasFailed), [false, false, false, true, true, true]);
});
