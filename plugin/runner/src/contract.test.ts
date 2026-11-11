// The runner's side of contracts/runner-context.json: each body it POSTs to the context is built from
// the fixture's input and must match the fixture exactly. The context's tests validate the same bodies
// with its models, so a field one side drops or renames fails a gate instead of a live run.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runnerStatusBody, type Run } from "./context.js";
import { context, type StaleRisk } from "./context.js";
import { prOpenedRun } from "./pr.js";
import { testerResult } from "./smoke-test.js";
import { revisionBody, screeningBody, verdictBody } from "./triage-run.js";

const CONTRACT = JSON.parse(readFileSync(new URL("../../../contracts/runner-context.json", import.meta.url), "utf8"));

test("the deviation verdict body matches the contract, with the round as the context counts it", () => {
  const c = CONTRACT.triage_verdict;
  assert.deepEqual(verdictBody(c.item, c.judgment), c.body);
  assert.ok(!("human_choice_of" in c.body), "no human choices in the state, no repeat sent");
  assert.ok(c.item.round >= 1, "the context counts rounds from 1");
});

test("the screening body matches the contract", () => {
  const c = CONTRACT.screening;
  assert.deepEqual(screeningBody(c.screening, c.reject_at), c.body);
});

test("the human-choice verdict body matches the contract: accept, the repeat and the choice it repeats", () => {
  const c = CONTRACT.triage_verdict_human_choice;
  assert.deepEqual(verdictBody(c.item, c.judgment), c.body);
});

test("the human-choice screening body matches the contract", () => {
  const c = CONTRACT.screening_human_choice;
  assert.deepEqual(screeningBody(c.screening, c.reject_at), c.body);
});

test("the runner status body matches the contract", () => {
  const c = CONTRACT.runner_status;
  assert.deepEqual(runnerStatusBody(c.item.key_found), c.body);
});

test("the in_pr transition body matches the contract", () => {
  const c = CONTRACT.task_in_pr;
  const run = prOpenedRun({ branch: c.item.branch } as Run, { url: c.item.pr_url, mode: c.item.pr_mode });
  assert.deepEqual({ to: "in_pr", run }, c.body);
});

test("the smoke test body matches the contract, untested included", () => {
  const c = CONTRACT.smoke_test_untested;
  assert.deepEqual(testerResult(c.item.answer, c.item.checks), c.body);
});

test("the revision verdict body matches the contract, state included", () => {
  const c = CONTRACT.revision_verdict;
  assert.deepEqual(revisionBody(c.item, c.judgment), c.body);
});

test("the per-rule verdict body matches the contract: one answer per rule and what the cap skipped", () => {
  const c = CONTRACT.triage_verdict_per_rule;
  assert.deepEqual(verdictBody(c.item, c.judgment), c.body);
});

test("the risk endpoints match the contract: the stale list the runner reads and the protection body it sends", async () => {
  const real = globalThis.fetch;
  const calls: { method?: string; body?: string }[] = [];
  globalThis.fetch = (async (_url: string, init?: RequestInit) => {
    calls.push({ method: init?.method, body: init?.body as string | undefined });
    return new Response(JSON.stringify(init?.method === "PUT" ? { document_id: 1 } : CONTRACT.risks_stale.body), { headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  try {
    const stale: StaleRisk[] = await context.staleRisks("p");
    assert.deepEqual(stale, CONTRACT.risks_stale.body);
    const c = CONTRACT.risk_protection;
    await context.putProtection(c.item.risk_id, { protection: c.item.protection, basis: c.item.basis });
    assert.deepEqual(JSON.parse(calls[1].body!), c.body);
    assert.equal(calls[1].method, "PUT");
  } finally {
    globalThis.fetch = real;
  }
});

test("the wave summary text endpoint matches the contract", async () => {
  const real = globalThis.fetch;
  const calls: { url: string; method?: string; body?: string }[] = [];
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method, body: init?.body as string | undefined });
    return new Response(JSON.stringify({ ok: true }), { headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  try {
    assert.deepEqual(await context.waveSummary(18), { ok: true });
    assert.ok(calls[0].url.endsWith("/api/waves/18/summary"));
    calls.length = 0;
    const c = CONTRACT.wave_summary_text;
    await context.putWaveSummaryText(c.item.wave_id, c.item.text);
    assert.deepEqual(JSON.parse(calls[0].body!), c.body);
    assert.equal(calls[0].method, "PUT");
    assert.ok(calls[0].url.endsWith(`/api/waves/${c.item.wave_id}/summary-text`));
  } finally {
    globalThis.fetch = real;
  }
});

test("the runner does not read a task body key the contract says is gone", () => {
  const c = CONTRACT.task_body;
  for (const file of ["run.ts", "context.ts"]) {
    const text = readFileSync(new URL(`./${file}`, import.meta.url.replace("/dist/", "/src/")), "utf8");
    for (const key of c.absent) assert.ok(!text.includes(key), `${file} still names ${key}`);
  }
});
