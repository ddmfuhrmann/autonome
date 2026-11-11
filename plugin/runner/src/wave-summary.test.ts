import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import type { Plan } from "./context.js";
import { retroFinishedWaves } from "./retro.js";
import { waveSummaryPrompt, withoutIds, writeWaveSummary } from "./wave-summary.js";

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
const wave = { id: 18, project: "p", status: "done", feature: null,
  body: { title: "MVP", tasks: [], features: [{ plan_id: 15 }] } } as unknown as Plan;
const build = { ready: [{ task_id: 4, title: "First", what: "The wallet shows the balance." }], decided: { shows: [], decides: 2, no_risk: 0 } };

function context(put: { text: string }[], waves: Plan[] = [wave]) {
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/gate-config")) return json({ config: { gates: [], language: "pt-BR" } });
    if (url.endsWith("/waves/without-retro")) return json(waves);
    if (url.endsWith("/waves/18/summary")) return json(build);
    if (url.endsWith("/waves/18/summary-text")) { put.push(JSON.parse(String(init?.body))); return json({ ok: true }); }
    return json({ ok: true });
  };
}

const opts = (logs: string[] = []) => ({ project: "p", repo: ".", log: (l: string) => { logs.push(l); } });
const retro = async () => "no proposals";

test("a finished wave gets its summary text before the retro, written from the build without internal ids", async () => {
  const put: { text: string }[] = [];
  context(put);
  const order: string[] = [];
  const prompts: string[] = [];
  await retroFinishedWaves(opts(), async () => { order.push("retro"); return "none"; },
    (w, o) => writeWaveSummary(w, o, async (prompt) => {
      order.push("summary"); prompts.push(prompt); return { text: "  The wallet shows the balance.  ", cost: 0 };
    }));
  assert.deepEqual(order, ["summary", "retro"]);
  assert.deepEqual(put, [{ text: "The wallet shows the balance." }]);
  assert.match(prompts[0], /4 to 8 sentences/);
  assert.match(prompts[0], /The wallet shows the balance\./);
  assert.doesNotMatch(prompts[0], /task_id/);
  assert.match(prompts[0], /pt-BR/);
});

test("a failing model writes no text, logs the error and the retro still runs", async () => {
  const put: { text: string }[] = [];
  context(put);
  const logs: string[] = [];
  let retros = 0;
  await retroFinishedWaves(opts(logs), async () => { retros++; return "none"; },
    (w, o) => writeWaveSummary(w, o, async () => { throw new Error("overloaded"); }));
  assert.deepEqual(put, []);
  assert.ok(logs.some((l) => /summary text failed: Error: overloaded/.test(l)));
  assert.equal(retros, 1);
});

test("an empty answer is an error, not a text", async () => {
  const put: { text: string }[] = [];
  context(put);
  const logs: string[] = [];
  await retroFinishedWaves(opts(logs), retro,
    (w, o) => writeWaveSummary(w, o, async () => ({ text: " ", cost: 0 })));
  assert.deepEqual(put, []);
  assert.ok(logs.some((l) => /no text/.test(l)));
});

test("a wave that already has its text is not summarized again", async () => {
  const put: { text: string }[] = [];
  context(put, [{ ...wave, body: { ...wave.body, summary_text: "done" } } as unknown as Plan]);
  let asked = 0;
  await retroFinishedWaves(opts(), retro, async () => { asked++; return true; });
  assert.equal(asked, 0);
});

test("the prompt caps the text below the endpoint's 3000 characters, and a longer answer is logged and not stored", async () => {
  assert.match(waveSummaryPrompt(wave, build, {} as never), /at most 2000 characters/);
  const put: { text: string }[] = [];
  context(put);
  const logs: string[] = [];
  globalThis.fetch = ((real) => async (input: string | URL | Request, init?: RequestInit) =>
    String(input).endsWith("/summary-text") ? new Response("{}", { status: 400 }) : real(input, init))(globalThis.fetch);
  assert.equal(await writeWaveSummary(wave, opts(logs), async () => ({ text: "x".repeat(3001), cost: 0 })), false);
  assert.ok(logs.some((l) => /summary text failed/.test(l)));
});

test("withoutIds drops every id key at any depth and the prompt names the wave", () => {
  assert.deepEqual(withoutIds({ id: 1, risk_id: 2, ready: [{ task_id: 3, title: "a" }] }), { ready: [{ title: "a" }] });
  assert.match(waveSummaryPrompt(wave, build, {} as never), /"MVP"/);
});
