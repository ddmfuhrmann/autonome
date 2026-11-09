import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { type StaleRisk } from "./context.js";
import { protectionPrompt, updateProtections, type AskProtection } from "./risks.js";

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

const GATE_CONFIG = { version: 1, config: { gates: [], language: "Portuguese" } };
const risk = (over: Partial<StaleRisk> = {}): StaleRisk => ({
  id: 41, title: "Charges twice", where: "Checkout", what_can_go_wrong: "A customer is charged twice",
  controls: [{ kind: "gate", name: "context", mark: "deterministic" }], gap: false,
  escapes: [{ title: "Double charge after retry", source: "reported" }], basis: "b1", ...over });

/** A context with one risk whose text is stale until the PUT lands; returns the PUTs it saw. */
function fakeContext(stale: StaleRisk[]) {
  const puts: { url: string; body: Record<string, string> }[] = [];
  let current = stale;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const json = (b: unknown) => new Response(JSON.stringify(b), { headers: { "content-type": "application/json" } });
    if (init?.method === "PUT") {
      puts.push({ url, body: JSON.parse(String(init.body)) });
      current = [];
      return json({ document_id: 41 });
    }
    if (url.endsWith("/risks/stale")) return json(current);
    if (url.endsWith("/gate-config")) return json(GATE_CONFIG);
    return json({});
  }) as typeof fetch;
  return { puts, stale: () => current };
}

const opts = (log: string[]) => ({ project: "p", repo: "/nowhere", log: (l: string) => log.push(l) });

test("a stale risk gets the text and stops being stale", async () => {
  const ctx = fakeContext([risk()]);
  const log: string[] = [];
  const ask: AskProtection = async () => ({ text: "  Cada cobrança é testada.  ", cost: 0 });

  assert.equal(await updateProtections(opts(log), ask), 1);

  assert.deepEqual(ctx.puts, [{ url: ctx.puts[0].url, body: { protection: "Cada cobrança é testada.", basis: "b1" } }]);
  assert.ok(ctx.puts[0].url.endsWith("/api/risks/41/protection"));
  assert.deepEqual(ctx.stale(), []);
  assert.equal(await updateProtections(opts(log), ask), 0);
});

test("a failing model changes no text and logs an error", async () => {
  const ctx = fakeContext([risk()]);
  const log: string[] = [];

  const n = await updateProtections(opts(log), async () => { throw new Error("overloaded"); });

  assert.equal(n, 0);
  assert.deepEqual(ctx.puts, []);
  assert.equal(ctx.stale().length, 1);
  assert.ok(log.some((l) => l.includes("risk #41 protection failed: Error: overloaded")));
});

test("an empty answer is an error, not a text", async () => {
  const ctx = fakeContext([risk()]);
  const log: string[] = [];
  await updateProtections(opts(log), async () => ({ text: "  ", cost: 0 }));
  assert.deepEqual(ctx.puts, []);
  assert.ok(log.some((l) => l.includes("no text")));
});

test("the prompt carries where, what can go wrong, the controls, the escapes and the language", () => {
  const p = protectionPrompt(risk({ gap: true }), GATE_CONFIG.config as never);
  for (const part of ["Checkout", "A customer is charged twice", 'gate "context"', "Double charge after retry", "Portuguese", "2 to 4 sentences", "no code paths"])
    assert.ok(p.includes(part), part);
  assert.ok(p.includes("No gate checks this risk"));
});
