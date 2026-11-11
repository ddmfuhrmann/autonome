// "How we are protected" of each risk, written by the docs role: when the controls that cover a risk or
// its escapes change, the text is rewritten. A failed call is logged and the previous text stays.
import { context, languageRule, roleModel, type Effort, type GateConfig, type StaleRisk } from "./context.js";
import { query } from "./models.js";
import { mainCheckout } from "./git.js";
import { sessionEnv } from "./secrets.js";

export interface RisksOptions {
  project: string;
  repo: string;
  model?: string;
  effort?: Effort;
  log: (line: string) => void;
}

/** What the model answers: the text and what the call cost. Injectable for tests. */
export type AskProtection = (prompt: string, opts: RisksOptions, cfg: GateConfig["config"]) => Promise<{ text: string; cost: number }>;

export function protectionPrompt(risk: StaleRisk, cfg: GateConfig["config"]): string {
  const controls = risk.controls.length
    ? risk.controls.map((c) => `- ${c.kind} "${c.name}" (${c.mark === "deterministic" ? "checked by a command" : "only the reviewer reads it"})`).join("\n")
    : "- none";
  const escapes = risk.escapes.length ? risk.escapes.map((e) => `- ${e.title} (${e.source})`).join("\n") : "- none so far";
  return [
    `Write the "how we are protected" text of one risk of the project, for a person who does not read code.`,
    `Where: ${risk.where}\nWhat can go wrong: ${risk.what_can_go_wrong}`,
    `Controls that cover it:\n${controls}`,
    `What got past it:\n${escapes}`,
    risk.gap ? "No gate checks this risk by command: say so plainly." : "",
    "Answer with 2 to 4 sentences of plain text, no lists, no headings, no code paths or file names, at most 450 characters.",
    languageRule(cfg),
  ].filter(Boolean).join("\n\n");
}

export async function askModel(prompt: string, opts: RisksOptions, cfg: GateConfig["config"]): Promise<{ text: string; cost: number }> {
  let text = "";
  let cost = 0;
  for await (const msg of query({
    prompt,
    options: {
      cwd: mainCheckout(opts.repo) ?? opts.repo,
      ...roleModel(cfg, "docs", opts),
      permissionMode: "dontAsk",
      allowedTools: [],
      settingSources: [],
      env: sessionEnv({ AUTONOME_HANDOFF_CHILD: "1", AUTONOME_PROJECT: opts.project }),
      maxTurns: 1,
    },
  })) {
    if (msg.type === "result") {
      if (msg.subtype !== "success") throw new Error(`the docs model stopped: ${msg.subtype}`);
      text = msg.result;
      cost = msg.total_cost_usd;
    }
  }
  return { text, cost };
}

/** Rewrites the protection text of every stale risk; returns how many were written. A failure on one risk is
 * logged and leaves its text as it was; the others go on. */
export async function updateProtections(opts: RisksOptions, ask: AskProtection = askModel): Promise<number> {
  const stale = await context.staleRisks(opts.project);
  if (!Array.isArray(stale) || !stale.length) return 0;
  const cfg = (await context.gateConfig(opts.project)).config;
  let written = 0;
  for (const risk of stale) {
    try {
      const { text, cost } = await ask(protectionPrompt(risk, cfg), opts, cfg);
      await context.spend(opts.project, "docs", cost);
      const protection = text.trim();
      if (!protection) throw new Error("the model answered with no text");
      await context.putProtection(risk.id, { protection, basis: risk.basis });
      written++;
    } catch (e) {
      opts.log(`  risk #${risk.id} protection failed: ${String(e)}`);
    }
  }
  if (written) opts.log(`  risks: ${written} protection text(s) rewritten`);
  return written;
}
