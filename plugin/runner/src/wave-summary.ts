// The product paragraph about a finished wave, written by the docs role from the wave summary the context
// builds. A failed call is logged and the wave is left without text: the page shows only the parts.
import { context, languageRule, type GateConfig, type Plan } from "./context.js";
import { askModel, type AskProtection, type RisksOptions } from "./risks.js";

/** The summary without its internal ids, so the model has nothing to repeat but the product words. */
export function withoutIds(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(withoutIds);
  if (v && typeof v === "object") {
    return Object.fromEntries(Object.entries(v).filter(([k]) => k !== "id" && !k.endsWith("_id")).map(([k, x]) => [k, withoutIds(x)]));
  }
  return v;
}

export function waveSummaryPrompt(wave: Plan, build: unknown, cfg: GateConfig["config"]): string {
  return [
    `Write a short product paragraph about the wave "${wave.body.title}", which just finished, for a person who does not read code.`,
    `What the wave left behind (JSON):\n${JSON.stringify(withoutIds(build), null, 1)}`,
    "Say what got ready, what was decided on the person's behalf, what was undone, what got past the checks and what waits on them.",
    "Answer with 4 to 8 sentences of plain text, no lists, no headings, no code paths or file names, no ids or numbers that name internal records, at most 2000 characters.",
    languageRule(cfg),
  ].filter(Boolean).join("\n\n");
}

/** Writes the text of one wave; true when it was stored. The model is injectable for tests. */
export async function writeWaveSummary(wave: Plan, opts: RisksOptions, ask: AskProtection = askModel): Promise<boolean> {
  try {
    const cfg = (await context.gateConfig(opts.project)).config;
    const { text, cost } = await ask(waveSummaryPrompt(wave, await context.waveSummary(wave.id), cfg), opts, cfg);
    await context.spend(opts.project, "docs", cost, { plan_id: wave.id });
    if (!text.trim()) throw new Error("the model answered with no text");
    await context.putWaveSummaryText(wave.id, text.trim());
    return true;
  } catch (e) {
    opts.log(`  wave #${wave.id} summary text failed: ${String(e)}`);
    return false;
  }
}
