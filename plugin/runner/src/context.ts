// Client for autonome-context's HTTP API.

export const CONTEXT_URL = process.env.AUTONOME_CONTEXT_URL ?? "http://127.0.0.1:8765";

export interface Task {
  id: number;
  project: string;
  status: string;
  feature: string | null;
  layers: string[];
  body: {
    title: string;
    spec: string;
    acceptance: string[];
    plan_id: number;
    seq: number;
    /** Reviewed by the human after it merges (review forward). */
    after_merge?: boolean;
    after_plans?: number[];
    wave_id?: number;
    runs?: Run[];
  };
}

export interface Plan {
  id: number;
  project: string;
  status: string;
  feature: string | null;
  body: Record<string, unknown> & { title: string; tasks: unknown[] };
}

export interface Preflight {
  verdict: "ready" | "revise";
  notes: string;
  plan?: Record<string, unknown>;
}

export interface Run {
  at: string;
  session_id?: string;
  branch: string;
  worktree: string;
  base: string;
  outcome: string;
  reason?: string;
  tokens?: number;
  cost_usd?: number;
  diff_stat?: string;
  diff?: string;
  /** The last round, kept for readers that predate `reviews`. */
  review?: ReviewResult;
  /** Every reviewer round, in order. */
  reviews?: ReviewResult[];
  review_rounds?: number;
  duration_s?: number;
  merged_sha?: string;
  /** The work the task stopped with, committed as WIP on `branch`; Try again starts from it. */
  wip_sha?: string;
  /** Changed lines of code in the task's diff (tests, docs and binaries not counted). */
  code_lines?: number;
  /** The diff went over `task_size.max_lines`; `max_lines` is the limit it was measured against. */
  oversize?: boolean;
  max_lines?: number;
  /** merge.mode: pr — where the task's pull request is and who merges it. */
  pr_url?: string;
  pr_mode?: "manual" | "auto";
  /** The staff's one intervention in this attempt, whatever came of it. */
  staff?: { action: string; diagnosis: string; model: string; cost_usd: number;
    /** With "fix_rule": the rule files the staff changed, their diff and the Jev's verdict (answers as text). */
    rule_change?: { files: string[]; why: string; diff: string; verdict: string; answers: Record<string, string> } };
  /** Closed without a merge: the commit in main that already delivered the task, and the Jev's accept. */
  satisfied_by?: string;
  satisfied_triage?: { model: string; answers: Record<string, string>; verdict: "accept" };
}

/** The staff's revision of a running task's spec, with the Jev's verdict (answers as text, as the context stores them). */
export interface StaffRevisionBody {
  revised: { title: string; spec: string; acceptance: string[] };
  diagnosis: string;
  model: string;
  answers: Record<string, string>;
  verdict: "accept" | "hold";
}

export interface GateConfig {
  version: number | null;
  /** Gates of approved plans that join the config once their setup task merges (`with_task`). */
  pending?: { name: string; run: string; task_id: number; plan_id: number }[];
  config: {
    gates: { name: string; run: string }[];
    allowed_commands?: string[];
    /** How the implementer's sessions are permitted: the fixed allowlist (default) or the SDK's classifier. */
    permissions?: "allowlist" | "auto";
    retries: { max: number; stop_on_repeat: boolean };
    budget: { task_tokens: number; task_minutes: number; plan_tokens: number };
    task_size?: { max_lines: number };
    /** How a finished task reaches main: fast-forward, or a pull request merged by hand or by GitHub. */
    merge?: { mode: "ff" | "pr"; pr: "manual" | "auto" };
    schedules?: Schedule[];
    review: { enabled: boolean; max_rounds: number; retry_medium?: boolean };
    retro_after_wave?: boolean;
    models?: Record<string, RoleModel>;
    language?: string;
    smoke_test: SmokeTest | null;
    triage?: Triage | null;
  };
}

/** A classifier judges deviation decisions; the Jev key never lives here. */
export interface Triage {
  model: "jev-latest" | "haiku" | "off";
  fallback: "haiku" | "off";
  reject_at: number;
  max_rounds: number;
  /** Score at which a finding the acceptance requires rises to high; absent or null: `reject_at`; "off": never. */
  raise_at?: number | "off" | null;
  /** `grouped` (default): one `contradicts` question; `per_rule`: one per acceptance, out-of-scope item and convention. */
  questions?: "grouped" | "per_rule";
}

/** A deviation waiting for the classifier, at its current round. */
export interface TriageItem {
  decision_id: number;
  round: number;
  state: Record<string, unknown>;
}

/** A held plan whose preflight revision the classifier has yet to judge. */
export interface RevisionItem {
  plan_id: number;
  state: Record<string, unknown>;
  shape_changed: boolean;
}

export interface RevisionVerdictBody {
  model: string;
  /** What Jev was shown, as JSON text: the context keeps it with the verdict. */
  state: string;
  answers: Record<string, string>;
  verdict: "accept" | "hold";
}

/** An accepted decision waiting to be screened. */
export interface ScreenItem {
  decision_id: number;
  state: Record<string, unknown>;
}

export interface ScreeningBody {
  backend: string;
  model: string;
  is_deviation: number;
  reject_at: number;
  /** Only when the state had human choices; `human_choice_of` is the one the repeat is reported against. */
  repeats_human_choice?: number;
  human_choice_of?: number;
}

/** What the context stores of a verdict: answers are short noul strings, the state a JSON string. */
export interface TriageVerdictBody {
  backend: string;
  model: string;
  state: string;
  answers: Record<string, string>;
  verdict: "accept" | "reject" | "escalate";
  round: number;
  repeats_human_choice?: number;
  human_choice_of?: number;
  /** Per-rule questions left out by the cap. */
  skipped?: string[];
}

export type Effort = "low" | "medium" | "high" | "xhigh" | "max";

export interface RoleModel {
  model: string;
  effort: Effort;
  /** Model to switch to when `model` is overloaded or unavailable (the account's usage limit is not this). */
  fallback?: string;
}

/** Model and effort for a role: the command line overrides every role, then the gate config. */
/** The rule that keeps what agents write for people in the project's language; empty when none is set. */
export function languageRule(cfg: GateConfig["config"]): string {
  return cfg.language
    ? `Write everything meant for people (titles, specs, notes, findings, summaries, reports) in ${cfg.language}. ` +
      "Keep code, identifiers, file paths, commands, JSON keys and enum values as they are."
    : "";
}

export function roleModel(cfg: GateConfig["config"], role: string, override: { model?: string; effort?: Effort } = {}): RoleModel {
  const r: RoleModel = cfg.models?.[role] ?? { model: "sonnet", effort: "medium" as Effort };
  const model = override.model ?? r.model;
  // A fallback equal to the model would be refused by the SDK; drop it.
  const fallback = r.fallback && r.fallback !== model ? r.fallback : undefined;
  return { model, effort: override.effort ?? r.effort, ...(fallback ? { fallback } : {}) };
}

/** A role's model as Agent SDK options. */
export function sdkModel(r: RoleModel): { model: string; effort: Effort; fallbackModel?: string } {
  return { model: r.model, effort: r.effort, ...(r.fallback ? { fallbackModel: r.fallback } : {}) };
}

export interface SmokeTest {
  up: string;
  down: string;
  url: string;
  seed: string | null;
  checks: { name: string; run: string; timeout_s: number }[];
  tester: boolean;
  max_fixes: number;
}

export interface Fix {
  title: string;
  spec: string;
  acceptance: string[];
}

/** A criterion the tester could not exercise on the running app, and why: a note, not a failure. */
export interface Untested {
  criterion: string;
  why: string;
}

export interface SmokeTestResult {
  passed: boolean;
  report: string;
  checks: { name: string; passed: boolean; output: string }[];
  fixes: Fix[];
  untested: Untested[];
}

export interface Finding {
  kind?: "diverges" | "missing";
  severity: "high" | "medium" | "low";
  convention?: string;
  file?: string;
  issue: string;
  /** Triage's Jev check found the text advisory and took the finding from high to medium. */
  downgraded?: boolean;
  /** Jev's probability that the finding's text calls itself advisory, on every high finding it checked. */
  advisory?: number;
  /** The Jev check of this finding failed; the finding kept its severity. */
  advisory_error?: string;
  /** Triage's Jev check found the finding required by the task's acceptance and raised it to high. */
  raised?: boolean;
  /** Jev's probability that the task's acceptance requires what the finding names, on every medium or low one it checked. */
  required?: number;
  /** That check failed; the finding kept its severity. */
  required_error?: string;
  /** Set when the run ends: what became of the finding (see `settleOutcomes`). */
  outcome?: "resolved" | "repeated" | "merged" | "blocked";
}

export interface ReviewResult {
  verdict: "pass" | "fail";
  findings: Finding[];
}

export interface Schedule {
  name: string;
  kind: "command" | "doc-drift" | "main-red" | "simplify";
  every_hours: number;
  run?: string | null;
  task?: string | null;
  max_tasks?: number | null;
}

export interface Feature {
  slug: string;
  handoffs: number;
  documented: boolean;
  last_work_at: string | null;
  doc_updated_at: string | null;
}

/** The context API failed (down, 5xx, not JSON): an infrastructure problem, never the task's fault. */
export class ContextError extends Error {}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Polls /health with backoff until the context answers, for up to AUTONOME_CONTEXT_WAIT_S (300 s). */
export async function waitForContext(limitS = Number(process.env.AUTONOME_CONTEXT_WAIT_S ?? 300)): Promise<boolean> {
  const deadline = Date.now() + limitS * 1000;
  let delay = Number(process.env.AUTONOME_CONTEXT_RETRY_MS ?? 1000);
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`${CONTEXT_URL}/health`)).ok) return true;
    } catch {
      // still down
    }
    await sleep(Math.min(delay, Math.max(0, deadline - Date.now())));
    delay = Math.min(delay * 2, 15_000);
  }
  return false;
}

/** Calls the context API. A 4xx is an answer and throws at once; a 5xx, a non-JSON body or a network
 * error is retried with backoff, then thrown as a ContextError naming the call. */
export async function call<T>(path: string, init?: RequestInit, attempts = 3): Promise<T> {
  const what = `${init?.method ?? "GET"} ${path}`;
  const delay = Number(process.env.AUTONOME_CONTEXT_RETRY_MS ?? 500);
  let failure = "";
  let waited = false;
  for (let attempt = 1; attempt <= attempts; attempt++) {
    if (attempt > 1) await sleep(delay * 2 ** (attempt - 2));
    let res: Response;
    let text: string;
    try {
      res = await fetch(`${CONTEXT_URL}${path}`, {
        ...init,
        headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      });
      text = await res.text();
    } catch (e) {
      failure = `context API unreachable on ${what}: ${String(e)}`;
      // Unreachable usually means restarting: wait for it once, then pick up the same call.
      if (!waited && (await waitForContext())) {
        waited = true;
        attempt--;
      }
      continue;
    }
    let body: (T & { error?: string }) | undefined;
    if (res.headers.get("content-type")?.includes("application/json")) {
      try {
        body = JSON.parse(text);
      } catch {
        body = undefined;
      }
    }
    if (res.status < 500 && body !== undefined) {
      if (!res.ok) throw new Error(`${what}: ${res.status} ${body.error ?? ""}`);
      return body;
    }
    failure = `context API ${res.status} on ${what}: ${text.trim().split("\n")[0].slice(0, 200)}`;
  }
  throw new ContextError(failure);
}

/** Who paused a project's queue, when and why. */
export interface Pause {
  at: string;
  by: string;
  reason: string | null;
}

/** What the runner tells the context about its environment: whether the Jev key was found, never the key. */
export function runnerStatusBody(triageKey: boolean): { triage_key: boolean } {
  return { triage_key: triageKey };
}

/** A risk whose controls or escapes changed since its protection text was written. `basis` is sent back with the new text. */
export interface StaleRisk {
  id: number;
  title: string;
  where: string;
  what_can_go_wrong: string;
  controls: { kind: string; name: string; mark: string }[];
  gap: boolean;
  escapes: { title: string; source: string }[];
  basis: string;
}

export const context = {
  health: () => call<{ status: string }>("/health"),
  staleRisks: (project: string) => call<StaleRisk[]>(`/api/projects/${project}/risks/stale`),
  putProtection: (riskId: number, body: { protection: string; basis: string }) =>
    call<{ document_id: number }>(`/api/risks/${riskId}/protection`, { method: "PUT", body: JSON.stringify(body) }),
  /** One agent session's cost, for the roles outside the task's runs. Best effort: a record that does not
   * land never fails the work it measures. */
  spend: (project: string, role: string, cost_usd: number, ids: { task_id?: number; plan_id?: number; feature?: string | null } = {}) =>
    cost_usd > 0
      ? call("/api/spend", { method: "POST", body: JSON.stringify({ project, role, cost_usd, ...ids }) }).then(() => undefined, () => undefined)
      : Promise.resolve(),
  claim: (project: string) =>
    call<{ task: Task | null; preflight: Plan | null; smoke_test: Plan | null; paused?: Pause }>(
      `/api/projects/${project}/tasks/claim`, { method: "POST", body: "{}" }),
  /** The project's pause, or null while the queue runs. A failure is thrown, never read as a pause. */
  projectPause: async (project: string): Promise<Pause | null> =>
    (await call<{ paused?: Pause | null }>(`/api/projects/${project}/state`)).paused ?? null,
  /** The tasks waiting on their pull request, with its URL. */
  tasksInPr: async (project: string): Promise<{ id: number; title: string; feature: string | null; pr_url: string }[]> =>
    (await call<{ tasks: { id: number; title: string; status: string; feature: string | null; pr_url?: string }[] }>(
      `/api/projects/${project}/state`)).tasks
      ?.flatMap((t) => (t.status === "in_pr" && t.pr_url ? [{ id: t.id, title: t.title, feature: t.feature, pr_url: t.pr_url }] : [])) ?? [],
  /** The tasks the context has as `running`; with the run lock held, a runner that died left them. */
  tasksRunning: async (project: string): Promise<{ id: number; title: string }[]> =>
    (await call<{ tasks: { id: number; title: string; status: string }[] }>(`/api/projects/${project}/state`)).tasks
      ?.flatMap((t) => (t.status === "running" ? [{ id: t.id, title: t.title }] : [])) ?? [],
  runnerStatus: (project: string, triageKey: boolean) =>
    call<{ ok: boolean }>(`/api/projects/${project}/runner-status`, {
      method: "POST", body: JSON.stringify(runnerStatusBody(triageKey)) }),
  smokeTest: (planId: number, r: SmokeTestResult) =>
    call<{ outcome: "done" | "fixing" | "blocked" }>(`/api/plans/${planId}/smoke-test`, {
      method: "POST", body: JSON.stringify(r) }),
  preflight: (planId: number, r: Preflight) =>
    call<{ plan_status: string }>(`/api/plans/${planId}/preflight`, { method: "POST", body: JSON.stringify(r) }),
  transition: (taskId: number, to: string, run?: Run) =>
    call<{ status: string }>(`/api/tasks/${taskId}/transition`, {
      method: "POST",
      body: JSON.stringify({ to, run }),
    }),
  staffRevision: (taskId: number, r: StaffRevisionBody) =>
    call<{ status: string; verdict: string }>(`/api/tasks/${taskId}/staff-revision`, { method: "POST", body: JSON.stringify(r) }),
  triageState: (project: string) =>
    call<{ deviations: TriageItem[]; screen?: ScreenItem[]; revisions?: RevisionItem[] }>(`/api/projects/${project}/triage`),
  triageRevision: (planId: number, v: RevisionVerdictBody) =>
    call<{ status: string }>(`/api/plans/${planId}/preflight-triage`, { method: "POST", body: JSON.stringify(v) }),
  triageScreen: (decisionId: number, s: ScreeningBody) =>
    call<{ status: string; deviation: boolean }>(`/api/decisions/${decisionId}/screen`, {
      method: "POST", body: JSON.stringify(s) }),
  triageVerdict: (decisionId: number, v: TriageVerdictBody) =>
    call<{ status: string; triage_exhausted?: boolean }>(`/api/decisions/${decisionId}/triage`, {
      method: "POST", body: JSON.stringify(v) }),
  wavesWithoutRetro: (project: string) => call<Plan[]>(`/api/projects/${project}/waves/without-retro`),
  waveRetroDone: (waveId: number, summary: string) =>
    call<{ ok: boolean }>(`/api/waves/${waveId}/retro-done`, { method: "POST", body: JSON.stringify({ summary }) }),
  waveSummary: (waveId: number) => call<Record<string, unknown>>(`/api/waves/${waveId}/summary`),
  putWaveSummaryText: (waveId: number, text: string) =>
    call<{ ok: boolean }>(`/api/waves/${waveId}/summary-text`, { method: "PUT", body: JSON.stringify({ text }) }),
  briefing: (project: string, taskId: number) =>
    call<{ text: string }>(`/api/projects/${project}/briefing?task_id=${taskId}`),
  gateConfig: (project: string) => call<GateConfig>(`/api/projects/${project}/gate-config`),
  features: (project: string) => call<Feature[]>(`/api/projects/${project}/features`),
  enqueue: (project: string, task: { title: string; spec: string; source: string; feature?: string; escape?: "red_main" }) =>
    call<{ task_id: number; plan_id: number; plan_status?: string; duplicate: boolean }>(
      `/api/projects/${project}/tasks`, { method: "POST", body: JSON.stringify(task) }),
};
