import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { consult, machineRule } from "./agents.js";
import { git } from "./git.js";
import { UsageLimitError } from "./limits.js";
import { implement, implementerPermissions, implementerPrompt,implementerTools, judgeTask,preflightPlan, recordRunnerError, runTask, verdictLine, type JudgeSeams, type RunOptions } from "./run.js";
import type { Finding, GateConfig, Plan, ReviewResult, Run, Task } from "./context.js";
import { runStaff } from "./staff.js";
import { earlierFindingsSection, gatesSection, recordRound, retryMessage, settleOutcomes, settleRun } from "./review.js";

const realFetch = globalThis.fetch;
const realKey = process.env.TYPESAFE_API_KEY;
const realHome = process.env.AUTONOME_HOME;
afterEach(() => {
  globalThis.fetch = realFetch;
  if (realKey === undefined) delete process.env.TYPESAFE_API_KEY; else process.env.TYPESAFE_API_KEY = realKey;
  if (realHome === undefined) delete process.env.AUTONOME_HOME; else process.env.AUTONOME_HOME = realHome;
});

/** A fake context for the preflight path: the preflight holds the plan, one revision waits for the triage. */
function preflightContext(shapeChanged = false) {
  const calls: { method: string; url: string; body?: any }[] = [];
  const json = (b: unknown) => new Response(JSON.stringify(b), { headers: { "content-type": "application/json" } });
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url.endsWith("/preflight")) return json({ plan_status: "held" });
    if (url.endsWith("/gate-config")) {
      return json({ config: { triage: { model: "jev-latest", fallback: "haiku", reject_at: 0.7, max_rounds: 2 } } });
    }
    if (url.endsWith("/triage")) {
      return json({ deviations: [], screen: [], revisions: [{ plan_id: 677, state: { original: [], revised: [] }, shape_changed: shapeChanged }] });
    }
    return json({ status: "ok" });
  };
  return calls;
}

const plan = { id: 677, body: { title: "shortlink-v6" } } as unknown as Plan;
const task = { id: 4, body: { title: "t" } } as unknown as Task;
const preflightOpts = (log: string[]) => ({ project: "p", repo: ".", maxTasks: 1, push: false, log: (l: string) => log.push(l) }) as RunOptions;
const fakePreflight = async () => ({ verdict: "revise" }) as never;
const noScores = { drops_acceptance: 0.01, adds_out_of_scope: 0.02, changes_design: 0.13 };

test("a preflight that holds the plan is judged by Jev; an accept starts the plan in the same run", async () => {
  process.env.TYPESAFE_API_KEY = "k";
  const calls = preflightContext();
  const log: string[] = [];
  const ready = await preflightPlan(plan, task, preflightOpts(log), { preflight: fakePreflight, ask: async () => noScores });
  assert.equal(ready, false); // the claim loop goes round again, and the approved plan is claimed
  const post = calls.find((c) => c.url.endsWith("/api/plans/677/preflight-triage"))!;
  assert.equal(post.method, "POST");
  assert.equal(post.body.verdict, "accept");
  assert.deepEqual(post.body.answers, { drops_acceptance: "0.01", adds_out_of_scope: "0.02", changes_design: "0.13" });
  assert.ok(calls.findIndex((c) => c.url.endsWith("/tasks/4/transition")) < calls.indexOf(post)); // handed back first
  assert.ok(log.includes("triage P677: accept (jev, changes_design 0.13)"));
});

test("a revision that changed shape does not call Jev and stays held", async () => {
  process.env.TYPESAFE_API_KEY = "k";
  const calls = preflightContext(true);
  const log: string[] = [];
  let asked = 0;
  await preflightPlan(plan, task, preflightOpts(log), { preflight: fakePreflight, ask: async () => { asked++; return noScores; } });
  assert.equal(asked, 0);
  assert.ok(!calls.some((c) => c.url.endsWith("/preflight-triage")));
  assert.ok(log.includes("triage P677: shape changed, left for you"));
});

test("without a Jev key the plan stays held and the run goes on", async () => {
  delete process.env.TYPESAFE_API_KEY;
  process.env.AUTONOME_HOME = mkdtempSync(join(tmpdir(), "autonome-nokey-"));
  const calls = preflightContext();
  const log: string[] = [];
  const ready = await preflightPlan(plan, task, preflightOpts(log), { preflight: fakePreflight });
  assert.equal(ready, false);
  assert.ok(!calls.some((c) => c.url.endsWith("/preflight-triage")));
  assert.ok(log.some((l) => l.startsWith("triage P677: left for you: ")));
  assert.ok(log.includes("  the plan needs revising; held for your approval"));
});

test("every round keeps its findings, each marked with what became of it", () => {
  const f = (severity: "high" | "medium", issue: string): Finding => ({ kind: "missing", severity, issue });
  const rounds: ReviewResult[] = [
    { verdict: "fail", findings: [f("high", "no test"), f("high", "raw 500")] },
    { verdict: "pass", findings: [f("high", "Raw 500 ")] },
  ];
  settleOutcomes(rounds, "merged");
  assert.deepEqual(rounds[0].findings.map((x) => x.outcome), ["resolved", "repeated"]);
  assert.deepEqual(rounds[1].findings.map((x) => x.outcome), ["merged"]);
  settleOutcomes(rounds, "blocked");
  assert.equal(rounds[1].findings[0].outcome, "blocked");
});

test("the run keeps each round as recorded and review stays the last; outcomes settle on the run", () => {
  const f = (issue: string): Finding => ({ kind: "missing", severity: "high", issue });
  const r1: ReviewResult = { verdict: "fail", findings: [f("no test")] };
  const r2: ReviewResult = { verdict: "pass", findings: [] };
  const run: Run = { at: "", branch: "", worktree: "", base: "", outcome: "" };
  recordRound(run, r1, 1);
  recordRound(run, r2, 2);
  assert.deepEqual(run.reviews, [r1, r2]);
  assert.equal(run.review, r2);
  assert.equal(run.review_rounds, 2);
  settleRun(run, "merged");
  assert.equal(r1.findings[0].outcome, "resolved"); // fixed in round 2: not reported again
  settleRun({}, "merged"); // review off: nothing to settle
});

test("a block that is not the reviewer's leaves the last round's findings unmarked", () => {
  const medium: Finding = { kind: "missing", severity: "medium", issue: "weak test" };
  const run: Run = { at: "", branch: "", worktree: "", base: "", outcome: "" };
  recordRound(run, { verdict: "pass", findings: [medium] }, 1);
  settleRun(run, undefined); // e.g. the merge failed
  assert.equal(medium.outcome, undefined);
});

/** Runs the real review loop of the run over a temp repo, with a scripted reviewer and fake gates. */
async function runLoop(rounds: ReviewResult[], maxRounds: number, briefings: string[] = [], retryMedium = false) {
  const dir = mkdtempSync(join(tmpdir(), "judge-"));
  const sh = (...a: string[]) => execFileSync("git", a, { cwd: dir, encoding: "utf8" }).trim();
  sh("init", "-q", "-b", "main");
  sh("config", "user.email", "t@t");
  sh("config", "user.name", "t");
  writeFileSync(join(dir, "a.txt"), "one\n");
  sh("add", "-A");
  sh("commit", "-q", "-m", "base");
  const base = sh("rev-parse", "HEAD");
  writeFileSync(join(dir, "a.txt"), "two\n");

  const run: Run = { at: "", branch: "", worktree: dir, base, outcome: "" };
  const task = { id: 1, project: "p", body: { title: "t", spec: "s" } } as unknown as Task;
  const cfg = { review: { enabled: true, max_rounds: maxRounds, retry_medium: retryMedium }, retries: { max: 1 }, models: {} } as unknown as GateConfig["config"];
  const opts = { project: "p", repo: dir, maxTasks: 1, push: false, log: () => {} } as RunOptions;
  let call = 0;
  let retries = 0;
  const seams: JudgeSeams = {
    gates: () => ({ passed: true, summary: "all gates passed", outcomes: [
      { gate: "lint", passed: true, output: "" },
      { gate: "test", passed: true, output: "12 passed\nTOTAL    210    9   96%\n" },
    ] }),
    briefing: async () => "briefing",
    // A fresh copy per call, as a real reviewer returns: rounds never share an object.
    review: (async (_task: Task, briefing: string) => {
      briefings.push(briefing);
      return { result: structuredClone(rounds[Math.min(call++, rounds.length - 1)]), cost: 0 };
    }) as JudgeSeams["review"],
  };
  const judged = await judgeTask({ task, cfg, opts, run, worktree: dir, base, current: () => ({ sessionId: "", stop: "" }),
    retry: async () => { retries++; } }, seams);
  return { run, judged, retries: () => retries };
}

test("the review loop keeps every round; fixed findings resolve and the last round's merge", async () => {
  const f = (severity: "high" | "medium" | "low", issue: string): Finding => ({ kind: "missing", severity, issue });
  const r1: ReviewResult = { verdict: "fail", findings: [f("high", "no test")] };
  const r2: ReviewResult = { verdict: "pass", findings: [f("medium", "weak name")] };
  const r3: ReviewResult = { verdict: "pass", findings: [f("low", "nit")] };
  const { run, judged, retries } = await runLoop([r1, r2, r3], 3, [], true);
  assert.equal(judged.failure, null);
  assert.equal(judged.blockedOnReview, false);
  assert.equal(retries(), 2); // round 1 high, round 2 medium once; round 3 only has a low one
  const rounds = run.reviews!;
  assert.equal(rounds.length, 3);
  assert.equal(new Set(rounds).size, 3); // each round is its own result
  assert.deepEqual(rounds.map((r) => r.findings[0].issue), ["no test", "weak name", "nit"]);
  assert.equal(run.review, rounds[2]);
  assert.equal(run.review_rounds, 3);
  settleRun(run, "merged");
  assert.deepEqual(rounds.map((r) => r.findings[0].outcome), ["resolved", "resolved", "merged"]);
});

test("without retry_medium, a pass with medium findings merges: they wait as loose ends, not another round", async () => {
  const f = (severity: "high" | "medium", issue: string): Finding => ({ kind: "missing", severity, issue });
  const r1: ReviewResult = { verdict: "fail", findings: [f("high", "no test")] };
  const r2: ReviewResult = { verdict: "pass", findings: [f("medium", "weak name")] };
  const { run, judged, retries } = await runLoop([r1, r2, r2], 3);
  assert.equal(judged.failure, null);
  assert.equal(retries(), 1); // only the high finding went back
  assert.equal(run.review_rounds, 2);
});

test("the review loop blocks when the reviewer keeps failing until max_rounds", async () => {
  const bad: Finding = { kind: "missing", severity: "high", issue: "raw 500" };
  const fail = (): ReviewResult => ({ verdict: "fail", findings: [{ ...bad }] });
  const { run, judged } = await runLoop([fail(), fail(), fail()], 2);
  assert.match(judged.failure!, /still blocking after 2 retries/);
  assert.equal(judged.blockedOnReview, true);
  assert.equal(run.reviews?.length, 3);
  settleRun(run, judged.blockedOnReview ? "blocked" : undefined);
  assert.deepEqual(run.reviews?.slice(0, 2).map((r) => r.findings[0].outcome), ["repeated", "repeated"]);
  assert.equal(run.review?.findings[0].outcome, "blocked");
});

test("the reviewer gets the gates the runner just ran, so it does not try to run them", async () => {
  const briefings: string[] = [];
  await runLoop([{ verdict: "pass", findings: [] }], 2, briefings);
  assert.equal(briefings.length, 1);
  assert.match(briefings[0], /^briefing\n\n## Gates \(already run on this diff\)\n/);
  assert.match(briefings[0], /- lint: passed\n- test: passed: TOTAL {4}210 {4}9 {3}96%$/);
});

test("the gates section is empty without outcomes and keeps one line per gate", () => {
  assert.equal(gatesSection(undefined), "");
  assert.equal(gatesSection([]), "");
  const long = "x".repeat(500);
  assert.equal(gatesSection([{ gate: "mypy", passed: false, output: `\n${long}\n\n` }]),
    `## Gates (already run on this diff)\n- mypy: failed: ${"x".repeat(200)}`);
});

test("the reviewer's verdict reads as a short list in the live view", () => {
  assert.equal(verdictLine({ verdict: "pass", findings: [] }), "**pass**, no findings");
  assert.equal(verdictLine({ verdict: "pass", findings: [
    { kind: "missing", severity: "low", issue: "No note on\nthe check.", file: "gradle/libs.versions.toml" }] }),
    "**pass**, 1 finding:\n- low missing in `gradle/libs.versions.toml`: No note on the check.");
});

test("medium findings go back while rounds remain; high ones always; low ones only alongside", () => {
  const f = (severity: "high" | "medium" | "low", issue: string) => ({ kind: "missing" as const, severity, issue });
  const mediumOnly = { verdict: "pass" as const, findings: [f("medium", "weak test"), f("low", "no edge test")] };
  assert.match(retryMessage(mediumOnly, true)!, /passed your diff[\s\S]*- weak test\n- no edge test$/);
  assert.equal(retryMessage(mediumOnly, false), null); // rounds spent: it becomes a loose end at merge
  assert.equal(retryMessage({ verdict: "pass", findings: [f("low", "no edge test")] }, true), null);
  const all = retryMessage({ verdict: "fail", findings: [f("high", "stray file"), f("medium", "weak test"), f("low", "no edge test")] }, false)!;
  assert.match(all, /blocking issues[\s\S]*stray file[\s\S]*Also worth fixing now[\s\S]*weak test\n- no edge test$/);
});

function errorsFor(outcomes: string[]) {
  const run = (outcome: string): Run => ({ at: "", branch: "", worktree: "", base: "", outcome });
  const task = { id: 7, body: { title: "t", runs: outcomes.map(run) } } as unknown as Task;
  const calls: { to: string; run?: Run }[] = [];
  const transition = async (_id: number, to: string, run?: Run) => { calls.push({ to, run }); };
  return { task, calls, transition };
}

test("a runner exception sends the task back to pending with the error run recorded", async () => {
  const { task, calls, transition } = errorsFor([]);
  const to = await recordRunnerError(task, new TypeError("x.map is not a function"), transition);
  assert.equal(to, "pending");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].to, "pending");
  assert.equal(calls[0].run?.outcome, "error");
  assert.match(calls[0].run!.reason!, /TypeError: x\.map is not a function/);
});

test("the third runner exception in a row blocks the task", async () => {
  const { task, calls, transition } = errorsFor(["error", "error"]);
  const to = await recordRunnerError(task, new TypeError("boom"), transition);
  assert.equal(to, "blocked");
  assert.equal(calls[0].to, "blocked");
  assert.equal(calls[0].run?.outcome, "error");
  assert.match(calls[0].run!.reason!, /^runner error \(3 in a row\): TypeError: boom/);
});

test("a merged run between two errors resets the count", async () => {
  const { task, calls, transition } = errorsFor(["error", "merged", "error"]);
  assert.equal(await recordRunnerError(task, new Error("boom"), transition), "pending");
  assert.equal(calls[0].to, "pending");
});

const gcWith = (permissions?: string) => ({
  version: 1,
  config: { gates: [{ name: "runner", run: "pnpm test" }], allowed_commands: [], permissions,
    retries: { max: 2, stop_on_repeat: true }, budget: { task_tokens: 1e6, task_minutes: 5, plan_tokens: 1e6 },
    review: { enabled: false, max_rounds: 1 }, smoke_test: null },
}) as unknown as GateConfig;

const GIT_DENIED = ["commit", "push", "reset", "checkout", "switch", "rebase", "merge", "tag", "branch", "stash", "-C"].map((c) => `Bash(git ${c}:*)`);

const SECRET_DENIED = ["Read(~/.autonome/**)", "Edit(~/.autonome/**)", "Bash(cat ~/.autonome:*)"];

test("allowlist, a missing key and an unknown value give today's dontAsk session", () => {
  for (const p of ["allowlist", undefined, "yolo"]) {
    const gc = gcWith(p);
    const perms = implementerPermissions(gc, "/wt");
    assert.equal(perms.permissionMode, "dontAsk");
    assert.equal("permissionPrompts" in perms, false);
    assert.deepEqual(perms.allowedTools, implementerTools(gc));
    assert.equal(perms.hooks.PreToolUse.length, 1);
    for (const d of [...GIT_DENIED, ...SECRET_DENIED]) assert.ok(perms.disallowedTools.includes(d), d);
  }
});

test("auto asks the classifier, never prompts, and keeps the hard limits by rule", () => {
  const gc = gcWith("auto");
  const perms = implementerPermissions(gc, "/wt");
  assert.equal(perms.permissionMode, "auto");
  assert.equal(perms.permissionPrompts, "none");
  assert.deepEqual(perms.allowedTools, implementerTools(gc));
  assert.equal(perms.hooks.PreToolUse.length, 1);
  assert.equal(perms.hooks.PreToolUse[0].matcher, "Bash");
  for (const d of [...GIT_DENIED, ...SECRET_DENIED]) {
    assert.ok(perms.disallowedTools.includes(d), d);
  }
});

test("in every mode the options' hook denies a file command outside the worktree", async () => {
  for (const mode of ["allowlist", "auto"]) {
    const hook = implementerPermissions(gcWith(mode), "/wt").hooks.PreToolUse[0].hooks[0];
    const ask = (command: string) => hook({ tool_input: { command } } as never, undefined, { signal: new AbortController().signal });
    assert.equal(((await ask("rm /etc/x")) as any).hookSpecificOutput.permissionDecision, "deny", mode);
    assert.equal(((await ask("rm -rf build")) as any).hookSpecificOutput.permissionDecision, "allow", mode);
  }
});

test("in every mode the options' hook lets git grep read but never run a command with -O", async () => {
  for (const mode of ["allowlist", "auto"]) {
    const hook = implementerPermissions(gcWith(mode), "/wt").hooks.PreToolUse[0].hooks[0];
    const ask = async (command: string) =>
      ((await hook({ tool_input: { command } } as never, undefined, { signal: new AbortController().signal })) as any).hookSpecificOutput.permissionDecision;
    assert.equal(await ask("git grep -n -iwE 'a|b' -- src"), "allow", mode);
    for (const c of ["git grep -Ovim x", "git grep -nO x", "git grep -iOvim x", "git grep --open-files-in-pager=sh x",
      "git grep --open=sh x", "git grep --op=sh x", "git grep x; rm -rf /", 'git grep x -- "$HOME"']) {
      assert.equal(await ask(c), "deny", `${mode}: ${c}`);
    }
  }
});

test("the implementer's query gets what implementerPermissions returns, and the prompt follows the mode", async () => {
  for (const mode of ["allowlist", "auto"]) {
    const gc = gcWith(mode);
    globalThis.fetch = async () => new Response(JSON.stringify(gc), { headers: { "content-type": "application/json" } });
    let seen: any;
    const fake = (async function* (args: { options: unknown }) { seen = args.options; }) as never;
    const opts = { ...preflightOpts([]), seams: { query: fake } } as RunOptions;
    try {
      await implement(task, "/wt", "main", opts);
    } finally {
      globalThis.fetch = realFetch;
    }
    const expected = implementerPermissions(gc, "/wt");
    for (const k of ["permissionMode", "permissionPrompts", "allowedTools", "disallowedTools"] as const) {
      assert.deepEqual(seen[k], expected[k], `${mode} ${k}`);
    }
    assert.equal(seen.hooks.PreToolUse.length, 1);
    const prompt: string = seen.systemPrompt.append;
    if (mode === "auto") assert.match(prompt, /script or `sed -i`/);
    else assert.match(prompt, /Writing through the shell[\s\S]*is denied/);
    assert.match(prompt, /more than 2 minutes without finishing is investigated, never waited for/);
    assert.equal(seen.env.BASH_MAX_TIMEOUT_MS, "300000", mode);
    assert.equal(seen.env.BASH_DEFAULT_TIMEOUT_MS, "120000", mode);
  }
});

test("the implementer's prompt says how the machine's shell and tools behave", () => {
  const mac = machineRule("darwin", "/bin/zsh");
  assert.match(mac, /start at the worktree root[\s\S]*instead of `cd`/);
  assert.match(mac, /`sed -i ''`/);
  assert.match(mac, /quote globs/);
  const linux = machineRule("linux", "/bin/bash");
  assert.ok(!linux.includes("sed -i") && !linux.includes("zsh"), linux);
  const prompt = implementerPrompt(gcWith("auto"), mac);
  assert.ok(prompt.includes(mac) && !prompt.includes("{{MACHINE}}"));
  assert.match(prompt, /Copy an Edit's old_string from a Read of those exact lines/);
});

test("the implementer's prompt asks for a last `Commit: <subject>` line in the project's language", () => {
  for (const mode of ["allowlist", "auto"]) {
    const prompt = implementerPrompt(gcWith(mode));
    assert.match(prompt, /as its last line, `Commit: <subject>`/, mode);
    assert.match(prompt, /Conventional Commits style without the scope/, mode);
    assert.match(prompt, /language of the project's code and commits, not the `language` setting/, mode);
  }
});

/** A fake gate config and a fake session that ends with each of `texts` as a successful result, one per call. */
async function commitSubjects(texts: (string | undefined)[], retryFrom?: string) {
  globalThis.fetch = async () => new Response(JSON.stringify(gcWith()), { headers: { "content-type": "application/json" } });
  const queue = [...texts];
  const fake = (async function* () {
    yield { type: "system", subtype: "init", session_id: "s1" };
    yield { type: "result", subtype: "success", total_cost_usd: 0, result: queue.shift() };
  }) as never;
  const opts = { ...preflightOpts([]), seams: { query: fake } } as RunOptions;
  try {
    const first = await implement(task, "/wt", "main", opts);
    const second = retryFrom === undefined ? undefined
      : await implement(task, "/wt", "main", opts, { sessionId: "s1", prompt: "fix it" });
    return { first: first.commitSubject, second: second?.commitSubject };
  } finally {
    globalThis.fetch = realFetch;
  }
}

test("implement keeps the last Commit: line of the final text, and undefined without one", async () => {
  assert.equal((await commitSubjects(["Done.\nCommit: feat: add x"])).first, "feat: add x");
  assert.equal((await commitSubjects(["Commit: docs: first\nmore\nCommit: fix: later"])).first, "fix: later");
  assert.equal((await commitSubjects(["Done, nothing else."])).first, undefined);
  assert.equal((await commitSubjects([undefined])).first, undefined);
});

test("a resumed session has its own Commit: line, and one without it returns undefined", async () => {
  const again = await commitSubjects(["Commit: feat: add x", "Commit: fix: handle y"], "s1");
  assert.deepEqual(again, { first: "feat: add x", second: "fix: handle y" });
  const quiet = await commitSubjects(["Commit: feat: add x", "Fixed it."], "s1");
  assert.deepEqual(quiet, { first: "feat: add x", second: undefined });
});

test("in every mode Monitor is off and the hook denies background Bash", async () => {
  for (const mode of ["allowlist", "auto"]) {
    const perms = implementerPermissions(gcWith(mode), "/wt");
    assert.ok(perms.disallowedTools.includes("Monitor"), mode);
    const hook = perms.hooks.PreToolUse[0].hooks[0];
    const ask = (tool_input: object) => hook({ tool_input } as never, undefined, { signal: new AbortController().signal });
    const bg = (await ask({ command: "rm -rf build", run_in_background: true })) as any;
    assert.equal(bg.hookSpecificOutput.permissionDecision, "deny", mode);
    assert.match(bg.hookSpecificOutput.permissionDecisionReason, /background commands are not allowed/);
    assert.equal(((await ask({ command: "rm -rf build" })) as any).hookSpecificOutput.permissionDecision, "allow", mode);
  }
});

test("consult stays read-only dontAsk even when the project turns auto on", async () => {
  let seen: any;
  const fake = (async function* (args: { options: unknown }) {
    seen = args.options;
    yield { type: "result", subtype: "success", total_cost_usd: 0, structured_output: {} };
  }) as never;
  await consult({ cwd: ".", prompt: "p", role: "r", schema: {}, query: fake });
  assert.equal(seen.permissionMode, "dontAsk");
  assert.equal(seen.permissionPrompts, undefined);
  assert.ok(seen.allowedTools.includes("Read"));
  assert.ok(!seen.allowedTools.some((t: string) => t === "Edit" || t === "Write"));
});

test("a later review round gets the earlier findings to check, and no new medium ones", () => {
  assert.equal(earlierFindingsSection(undefined), "");
  const s = earlierFindingsSection([{ kind: "missing", severity: "medium", issue: "weak test", file: "A.java" }]);
  assert.match(s, /^## Earlier findings[\s\S]*- medium missing in A\.java: weak test[\s\S]*only new high findings/);
});

/** A temp repo with a fake context, for runTask over the real git: the sessions and the gates are fakes. */
function wipEnv(commitWip?: RunOptions["seams"] extends infer S ? (S extends { commitWip?: infer C } ? C : never) : never) {
  const parent = mkdtempSync(join(tmpdir(), "wip-"));
  const repo = join(parent, "repo");
  mkdirSync(repo);
  git(repo, "init", "-q", "-b", "main");
  git(repo, "config", "user.email", "t@t");
  git(repo, "config", "user.name", "t");
  writeFileSync(join(repo, "a.txt"), "a\n");
  writeFileSync(join(repo, ".gitignore"), "cov.dat\n");
  git(repo, "add", ".");
  git(repo, "commit", "-qm", "init");
  const transitions: { to: string; run?: Run }[] = [];
  const order: string[] = []; // what happened, in order, for the tests of the merge sequence
  const revisions: Record<string, any>[] = [];
  const logs: string[] = [];
  let paused: unknown = null;
  let triage: unknown;
  let models: Record<string, unknown> = {};
  const json = (b: unknown) => new Response(JSON.stringify(b), { headers: { "content-type": "application/json" } });
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/gate-config")) {
      return json({ config: { gates: [], retries: { max: 1 }, review: { enabled: false, max_rounds: 1 }, smoke_test: null, models,
        triage, budget: { task_minutes: 5, task_tokens: 1e9, plan_tokens: 1e9 } } });
    }
    if (url.endsWith("/triage")) { order.push("triage"); return json({ deviations: [] }); }
    if (url.endsWith("/state")) return json({ paused });
    if (url.includes("/transition")) transitions.push(JSON.parse(String(init?.body)));
    if (url.endsWith("/staff-revision")) revisions.push(JSON.parse(String(init?.body)));
    return json({ status: "ok" });
  };
  const prompts: string[] = [];
  const seen: { cwd: string; files: string[]; status: string }[] = [];
  /** The next session writes `files` in its worktree and then ends with `stop` (a result subtype) or throws `fail`. */
  const session = (files: Record<string, string>, stop?: string, fail?: string, said?: string) => ((args: any) => {
    prompts.push(args.prompt);
    seen.push({ cwd: args.options.cwd, files: readdirSync(args.options.cwd).filter((f) => f !== ".git").sort(),
      status: git(args.options.cwd, "status", "--porcelain") });
    for (const [f, text] of Object.entries(files)) writeFileSync(join(args.options.cwd, f), text);
    return (async function* () {
      yield { type: "system", subtype: "init", session_id: "s-fake" };
      if (fail) throw new Error(fail);
      if (stop) yield { type: "result", subtype: stop, total_cost_usd: 0 };
      else if (said !== undefined) yield { type: "result", subtype: "success", total_cost_usd: 0, result: said };
    })();
  });
  let query: ReturnType<typeof session> = session({});
  const failGates = () => ({ passed: false, summary: "lint failed: x", outcomes: [] });
  let gatesFn: JudgeSeams["gates"] = failGates;
  // No staff unless a test asks for one: its session fails at once, and the block keeps the original failure.
  let staffFn: NonNullable<RunOptions["seams"]>["staff"] = async () => { throw new Error("no staff in this test"); };
  let askFn: NonNullable<RunOptions["seams"]>["ask"];
  const opts = (): RunOptions => ({ project: "p", repo, maxTasks: 1, push: false, log: (l) => logs.push(l),
    seams: { query: ((a: unknown) => query(a)) as never, gates: (c, b) => gatesFn(c, b), commitWip, ask: askFn,
      staff: (s) => (staffFn ?? runStaff)(s) } });
  const mk = (runs: Run[] = []) => ({ id: 5, project: "p", status: "pending", feature: null, layers: [],
    body: { title: "t", spec: "s", acceptance: [], plan_id: 1, seq: 1, runs } }) as unknown as Task;
  const exists = (branch: string) => {
    try { git(repo, "rev-parse", "--verify", `refs/heads/${branch}`); return true; } catch { return false; }
  };
  const mainHasWip = () => git(repo, "log", "main", "--format=%s").split("\n").some((s) => s.startsWith("wip("));
  return { repo, transitions, revisions, logs, prompts, seen, mk, exists, mainHasWip, opts, order,
    pause: () => { paused = { by: "test" }; }, withTriage: () => { triage = { model: "haiku", reject_at: 0.7, max_rounds: 1 }; },
    withJev: () => { triage = { model: "jev-latest", fallback: "off", reject_at: 0.7, max_rounds: 1 }; },
    ask: (a: NonNullable<RunOptions["seams"]>["ask"]) => { askFn = a; },
    next: (q: ReturnType<typeof session>) => { query = q; },
    gates: (g: JudgeSeams["gates"]) => { gatesFn = g; },
    staff: (s: NonNullable<RunOptions["seams"]>["staff"]) => { staffFn = s; },
    useRealStaff: () => { staffFn = undefined; }, setModels: (m: Record<string, unknown>) => { models = m; }, session };
}

const LIMIT_TEXT = "You've hit your session limit · resets 3:40pm";

test("blocking with changes leaves a WIP commit on the branch, without ignored files, and removes the worktree", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n", "cov.dat": "ignored\n" }));
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "blocked");
  assert.ok(run.wip_sha);
  assert.deepEqual(env.transitions.map((t) => t.to), ["blocked"]);
  assert.equal(env.transitions[0].run?.wip_sha, run.wip_sha);
  assert.equal(git(env.repo, "rev-parse", run.branch), run.wip_sha);
  assert.equal(git(env.repo, "log", "-1", "--format=%s", run.branch), "wip(task-5): lint failed: x");
  assert.equal(git(env.repo, "show", "--name-only", "--format=", run.branch), "b.txt");
  assert.ok(!existsSync(run.worktree));
  assert.ok(!env.mainHasWip());
});

test("blocking without changes creates no WIP commit", async () => {
  const env = wipEnv();
  const run = (await runTask(env.mk(), env.opts()))!; // the session changes nothing
  assert.equal(run.outcome, "blocked");
  assert.equal(run.wip_sha, undefined);
  assert.equal(git(env.repo, "rev-parse", run.branch), run.base);
  assert.ok(!existsSync(run.worktree));
});

test("a WIP commit that fails keeps the worktree", async () => {
  const env = wipEnv(() => { throw new Error("index.lock exists"); });
  env.next(env.session({ "b.txt": "b\n" }));
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "blocked");
  assert.equal(run.wip_sha, undefined);
  assert.ok(existsSync(join(run.worktree, "b.txt")));
});

test("the usage limit keeps the work as WIP and does not delete the branch", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }, LIMIT_TEXT));
  const err = await runTask(env.mk(), env.opts()).then(() => null, (e) => e);
  assert.ok(err instanceof UsageLimitError);
  const run = err.run!;
  assert.equal(run.outcome, "usage_limit");
  assert.ok(run.wip_sha);
  assert.equal(git(env.repo, "rev-parse", run.branch), run.wip_sha);
  assert.ok(!existsSync(run.worktree));
  assert.ok(!env.mainHasWip());
});

test("the implementer's own usage limit, before a run exists, also keeps the WIP", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }, undefined, LIMIT_TEXT)); // the session throws mid-way
  const err = await runTask(env.mk(), env.opts()).then(() => null, (e) => e);
  assert.ok(err instanceof UsageLimitError);
  assert.ok(err.run?.wip_sha);
  assert.ok(env.exists(err.run!.branch));
  assert.ok(!env.mainHasWip());
});

test("the usage limit without changes drops the branch and records no run", async () => {
  const env = wipEnv();
  env.next(env.session({}, LIMIT_TEXT));
  const err = await runTask(env.mk(), env.opts()).then(() => null, (e) => e);
  assert.ok(err instanceof UsageLimitError);
  assert.equal(err.run, undefined);
  assert.deepEqual(git(env.repo, "branch", "--list", "autonome/*"), "");
});

test("Try again applies the kept WIP in a new worktree and tells the session why it stopped", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }));
  const first = (await runTask(env.mk(), env.opts()))!;
  env.next(env.session({ "c.txt": "c\n" }));
  const again = (await runTask(env.mk([first]), env.opts()))!;
  const second = env.seen[1];
  assert.notEqual(second.cwd, first.worktree);
  assert.notEqual(again.branch, first.branch);
  assert.deepEqual(second.files, [".gitignore", "a.txt", "b.txt"]); // b.txt is there when the session starts
  assert.match(env.prompts[1], /A previous attempt stopped: lint failed: x\. Its work \(1 file changed, 1 insertion\(\+\)\) is applied in this worktree; check it before going on\./);
  assert.equal(git(env.repo, "rev-parse", again.branch), again.wip_sha); // the new WIP holds both files
  assert.deepEqual(git(env.repo, "show", "--name-only", "--format=", again.branch).split("\n").sort(), ["b.txt", "c.txt"]);
  assert.ok(!env.mainHasWip());
});

test("a WIP that does not apply on main starts clean and the prompt says where the branch is", async () => {
  const env = wipEnv();
  env.next(env.session({ "a.txt": "mine\n" }));
  const first = (await runTask(env.mk(), env.opts()))!;
  writeFileSync(join(env.repo, "a.txt"), "theirs\n");
  git(env.repo, "commit", "-qam", "main moved");
  env.next(env.session({}));
  await runTask(env.mk([first]), env.opts());
  assert.match(env.prompts[1], new RegExp(`A previous attempt stopped: lint failed: x\\. Its work is on branch ${first.branch} and did not apply on main; start from main\\.`));
  assert.equal(env.seen[1].status, ""); // clean at the start
  assert.equal(git(env.repo, "show", "main:a.txt"), "theirs");
  assert.ok(!env.mainHasWip());
});

test("a merge blocked after main moved keeps only the task's work for Try again", async () => {
  const env = wipEnv();
  const pass = { passed: true, summary: "all gates passed", outcomes: [] };
  let calls = 0;
  env.gates(() => (++calls === 1 ? pass : { passed: false, summary: "gates failed on top of main", outcomes: [] }));
  const work = env.session({ "b.txt": "b\n" });
  env.next(((args: any) => { // main gains a commit while the session runs, so the merge rebases
    writeFileSync(join(env.repo, "m.txt"), "m\n");
    git(env.repo, "add", "m.txt");
    git(env.repo, "commit", "-qm", "main moved");
    return work(args);
  }) as never);
  const first = (await runTask(env.mk(), env.opts()))!;
  assert.equal(first.outcome, "blocked");
  assert.match(first.reason!, /gates failed on top of main/);
  assert.equal(first.base, git(env.repo, "rev-parse", "main")); // where the branch leaves main, not the old base
  env.gates(() => ({ passed: false, summary: "lint failed: x", outcomes: [] }));
  env.next(env.session({}));
  await runTask(env.mk([first]), env.opts());
  assert.match(env.prompts[1], /Its work \(1 file changed, 1 insertion\(\+\)\) is applied/);
  assert.deepEqual(env.seen[1].files, [".gitignore", "a.txt", "b.txt", "m.txt"]);
});

test("a task without a WIP starts with the plain prompt", async () => {
  const env = wipEnv();
  await runTask(env.mk([{ at: "", branch: "x", worktree: "", base: "", outcome: "blocked", reason: "r" }]), env.opts());
  assert.equal(env.prompts[0], "Run task #5: t. Read the briefing, then implement it.");
});

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const passing = { passed: true, summary: "all gates passed", outcomes: [] };

/** The ff to main shows as main's sha moving; `order` has the rest. */
function mainSha(repo: string) { return git(repo, "rev-parse", "main"); }

test("the handoff is written while the gates run on top of main: the time is the longer of the two, not the sum", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }));
  let gateCalls = 0;
  env.gates(async () => { if (++gateCalls === 1) return passing; await sleep(800); return passing; });
  const opts = env.opts();
  opts.seams!.handoff = async () => { await sleep(800); };
  const t0 = Date.now();
  const run = (await runTask(env.mk(), opts))!;
  const ms = Date.now() - t0;
  assert.equal(run.outcome, "merged");
  assert.ok(ms < 1400, `took ${ms} ms; the gates and the handoff should overlap`);
});

test("no task waits for a release before the merge, even one queued with the old hold_before_merge flag", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }));
  env.gates(() => passing);
  const task = env.mk();
  (task.body as Record<string, unknown>).hold_before_merge = true;
  const before = mainSha(env.repo);
  const run = (await runTask(task, env.opts()))!;
  assert.equal(run.outcome, "merged");
  assert.ok(!env.transitions.some((t) => t.to === "on_hold"));
  assert.notEqual(mainSha(env.repo), before);
});

test("main only moves after the handoff and the triage", async () => {
  const env = wipEnv();
  env.withTriage();
  env.next(env.session({ "b.txt": "b\n" }));
  env.gates(() => passing);
  const before = mainSha(env.repo);
  const opts = env.opts();
  opts.seams!.handoff = async () => {
    await sleep(100);
    env.order.push(`handoff (main at ${mainSha(env.repo) === before ? "base" : "moved"})`);
  };
  const run = (await runTask(env.mk(), opts))!;
  assert.equal(run.outcome, "merged");
  assert.deepEqual(env.order.slice(-2), ["handoff (main at base)", "triage"]);
  assert.notEqual(mainSha(env.repo), before);
});

test("the commit's subject comes from the implementer's last Commit: line, the title when there is none", async () => {
  const said = "Done.\nCommit: docs: first\nmore\nCommit: fix: handle empty input";
  for (const [text, want] of [[said, "fix(runner): handle empty input"], ["Done, no subject.", "feat(runner): t"]]) {
    const env = wipEnv();
    env.next(env.session({ "b.txt": "b\n" }, undefined, undefined, text));
    env.gates(() => passing);
    const task = { ...env.mk(), feature: "runner" } as Task;
    const run = (await runTask(task, env.opts()))!;
    assert.equal(run.outcome, "merged");
    assert.equal(git(env.repo, "log", "-1", "--format=%s", "main"), want);
  }
});

test("a retry's Commit: line replaces the subject; one without it falls back to the title", async () => {
  for (const [second, want] of [["Fixed it.", "feat(runner): t"], ["Commit: docs: second", "docs(runner): second"]]) {
    const env = wipEnv();
    let n = 0;
    // The first session leaves a stray binary, which sends the implementer back; the retry ignores it.
    env.next(((args: any) => (++n === 1
      ? env.session({ "b.txt": "b\n", "x.bin": "a\0b" }, undefined, undefined, "Commit: fix: first")
      : env.session({ ".gitignore": "x.bin\n" }, undefined, undefined, second))(args)) as never);
    env.gates(() => passing);
    const run = (await runTask({ ...env.mk(), feature: "runner" } as Task, env.opts()))!;
    assert.equal(run.outcome, "merged");
    assert.ok(n >= 2, "the gate failure sent the session back");
    assert.equal(git(env.repo, "log", "-1", "--format=%s", "main"), want);
  }
});

test("a queue paused while the gates run merges nothing", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }));
  let gateCalls = 0;
  env.gates(() => { if (++gateCalls === 2) env.pause(); return passing; }); // the 2nd run is integrate's
  const before = mainSha(env.repo);
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "paused");
  assert.equal(mainSha(env.repo), before);
});

test("gates failing on top of main block the task only after the handoff finished", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }));
  let gateCalls = 0;
  env.gates(() => (++gateCalls === 1 ? passing : { passed: false, summary: "gates failed on top of main", outcomes: [] }));
  let handoffDone = false;
  const opts = env.opts();
  opts.seams!.handoff = async () => { await sleep(150); handoffDone = true; };
  const before = mainSha(env.repo);
  const run = (await runTask(env.mk(), opts))!;
  assert.equal(run.outcome, "blocked");
  assert.match(run.reason!, /gates failed on top of main/);
  assert.ok(handoffDone);
  assert.equal(mainSha(env.repo), before);
});

test("the handoff gets the task's diff: the task's files and nothing from main", async () => {
  const env = wipEnv();
  const work = env.session({ "b.txt": "b\n" });
  env.next(((args: any) => { // main moves while the session runs, so the branch is rebased
    writeFileSync(join(env.repo, "m.txt"), "m\n");
    git(env.repo, "add", "m.txt");
    git(env.repo, "commit", "-qm", "main moved");
    return work(args);
  }) as never);
  env.gates(() => passing);
  const opts = env.opts();
  let seen: { base?: string; files?: string } = {};
  opts.seams!.handoff = async (_s, cwd, _t, _p, _l, base) => {
    seen = { base, files: git(cwd, "diff", "--name-only", `${base}..HEAD`) };
  };
  const run = (await runTask(env.mk(), opts))!;
  assert.equal(run.outcome, "merged");
  assert.equal(seen.files, "b.txt");
  assert.notEqual(seen.base, run.base);
});

test("a task that conflicts with main still gets its handoff, from where the branch leaves main", async () => {
  const env = wipEnv();
  env.withTriage();
  const work = env.session({ "a.txt": "mine\n" });
  env.next(((args: any) => { // main edits the same file while the session runs
    writeFileSync(join(env.repo, "a.txt"), "theirs\n");
    git(env.repo, "commit", "-qam", "main moved");
    return work(args);
  }) as never);
  env.gates(() => passing);
  const opts = env.opts();
  let handedOff = false;
  opts.seams!.handoff = async () => { handedOff = true; };
  const run = (await runTask(env.mk(), opts))!;
  assert.equal(run.outcome, "blocked");
  assert.match(run.reason!, /conflicts with main/);
  assert.ok(handedOff);
  assert.equal(env.order.at(-1), "triage");
});

test("a handoff that throws is only logged: the gates and the merge go on", async () => {
  const env = wipEnv();
  env.next(env.session({ "b.txt": "b\n" }));
  env.gates(() => passing);
  const opts = env.opts();
  const logs: string[] = [];
  opts.log = (l) => { logs.push(l); };
  opts.seams!.handoff = async () => { throw new Error("boom"); };
  const run = (await runTask(env.mk(), opts))!;
  assert.equal(run.outcome, "merged");
  assert.ok(logs.some((l) => l.includes("handoff failed: Error: boom")));
});

// The staff: one look before a task blocks. The real `runStaff` runs on the same fake `query` as the implementer.
function staffEnv(answer: unknown, opts: { stop?: string; impl?: Record<string, string>; noFix?: boolean; fix?: Record<string, string> } = {}) {
  const env = wipEnv();
  env.useRealStaff();
  const calls: { options: any; prompt: string }[] = [];
  env.next(((args: any) => {
    calls.push({ options: args.options, prompt: args.prompt });
    // The first session is the implementer; the next is the staff, which writes a fix and answers.
    if (calls.length === 1) return env.session(opts.impl ?? { "b.txt": "b\n" })(args);
    return (async function* () {
      yield { type: "system", subtype: "init", session_id: `s-${calls.length}` };
      if (calls.length === 2 && !opts.noFix) {
        for (const [f, text] of Object.entries(opts.fix ?? { "fix.txt": "fix\n" })) writeFileSync(join(args.options.cwd, f), text);
      }
      if (opts.stop) yield { type: "result", subtype: opts.stop, total_cost_usd: 0 };
      else yield { type: "result", subtype: "success", total_cost_usd: 0.5, structured_output: calls.length === 2 ? (typeof answer === "function" ? answer(env.repo) : answer) : undefined, result: "" };
    })();
  }) as never);
  return { env, calls };
}
const fixedAnswer = { action: "fixed", diagnosis: "the lint rule needed a fix.txt" };

test("staff fixes: the gates pass again and the task merges", async () => {
  const { env, calls } = staffEnv(fixedAnswer);
  let n = 0;
  env.gates(() => (++n === 1 ? { passed: false, summary: "lint failed: x", outcomes: [] } : passing));
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "merged");
  assert.equal(run.staff?.action, "fixed");
  assert.equal(run.staff?.diagnosis, fixedAnswer.diagnosis);
  assert.equal(run.staff?.cost_usd, 0.5);
  assert.match(calls[1].prompt, /lint failed: x/);
  assert.equal(git(env.repo, "show", "main:fix.txt"), "fix");
});

test("staff fixes but the gates fail again: blocked with 'staff:' and the new failure, WIP committed", async () => {
  const { env, calls } = staffEnv(fixedAnswer);
  let n = 0;
  env.gates(() => ({ passed: false, summary: `lint failed: round ${++n}`, outcomes: [] }));
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "blocked");
  assert.match(run.reason!, /^staff: the lint rule needed a fix\.txt\nlint failed: round 2/);
  assert.ok(run.wip_sha);
  assert.equal(run.staff?.action, "fixed");
  assert.equal(calls.filter((c) => c.prompt.startsWith("# Task #5")).length, 1, "the staff is called once");
});

test("staff gives up: blocked with its diagnosis", async () => {
  const { env } = staffEnv({ action: "give_up", diagnosis: "the spec contradicts a convention" });
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "blocked");
  assert.equal(run.reason, "staff: the spec contradicts a convention");
  assert.equal(run.staff?.action, "give_up");
});

/** Runs `fn` with the Jev key set (or removed, and no secrets file), restoring the environment after. */
async function withKey<T>(key: string | undefined, fn: () => Promise<T>): Promise<T> {
  const was = { key: process.env.TYPESAFE_API_KEY, home: process.env.AUTONOME_HOME };
  if (key) process.env.TYPESAFE_API_KEY = key; else delete process.env.TYPESAFE_API_KEY;
  process.env.AUTONOME_HOME = mkdtempSync(join(tmpdir(), "nohome-"));
  try { return await fn(); } finally {
    if (was.key === undefined) delete process.env.TYPESAFE_API_KEY; else process.env.TYPESAFE_API_KEY = was.key;
    if (was.home === undefined) delete process.env.AUTONOME_HOME; else process.env.AUTONOME_HOME = was.home;
  }
}
const jevSays = (answers: Record<string, number>, seen: unknown[] = []) =>
  (async (state: Record<string, unknown>) => { seen.push(state); return answers; }) as never;
/** The staff answers that main's head delivered the task (or `sha`, when given). */
const dupAnswer = (sha?: string) => (repo: string) =>
  ({ action: "already_satisfied", diagnosis: "duplicate of #1627", satisfied_by: sha ?? git(repo, "rev-parse", "main") });
const lowSat = { unmet_acceptance: 0.1, different_task: 0.05 };
const revisedSpec = { title: "t2", spec: "smaller spec", acceptance: ["a1"] };

test("already_satisfied (the #1632 case): Jev accepts, the task is done without a merge", async () => {
  const { env } = staffEnv(dupAnswer(), { impl: {}, noFix: true });
  env.withJev();
  const seen: unknown[] = [];
  env.ask(jevSays(lowSat, seen));
  const mainBefore = git(env.repo, "rev-parse", "main");
  const run = (await withKey("k", () => runTask(env.mk(), env.opts())))!;
  assert.equal(run.outcome, "already_satisfied");
  assert.equal(run.satisfied_by, mainBefore);
  assert.equal(run.satisfied_triage?.verdict, "accept");
  assert.deepEqual(run.satisfied_triage?.answers, { unmet_acceptance: "0.1", different_task: "0.05" });
  assert.deepEqual(env.transitions.map((t) => t.to), ["done"]);
  assert.equal(git(env.repo, "rev-parse", "main"), mainBefore, "nothing merged");
  assert.equal(seen.length, 1);
  assert.ok(!existsSync(run.worktree));
});

test("already_satisfied with a commit that is not in main, or a dirty worktree: blocked, the Jev is not asked", async () => {
  for (const [files, sha] of [[{}, "a".repeat(40)], [{ "b.txt": "b\n" }, undefined]] as const) {
    const { env: e } = staffEnv(dupAnswer(sha), { impl: { ...files }, noFix: true });
    e.withJev();
    let asked = 0;
    e.ask((async () => { asked++; return lowSat; }) as never);
    const run = (await withKey("k", () => runTask(e.mk(), e.opts())))!;
    assert.equal(run.outcome, "blocked");
    assert.match(run.reason!, /^staff: duplicate of #1627/);
    assert.equal(asked, 0);
    assert.deepEqual(e.transitions.map((t) => t.to), ["blocked"]);
  }
});

test("already_satisfied with a Jev hold: blocked with the flag in the reason", async () => {
  const { env: e } = staffEnv(dupAnswer(), { impl: {}, noFix: true });
  e.withJev();
  e.ask(jevSays({ unmet_acceptance: 0.9, different_task: 0.1 }));
  const run = (await withKey("k", () => runTask(e.mk(), e.opts())))!;
  assert.equal(run.outcome, "blocked");
  assert.match(run.reason!, /^staff: duplicate of #1627 \(Jev: unmet_acceptance 0\.9\)/);
  assert.ok(!e.transitions.some((t) => t.to === "done"));
});

test("revise with a Jev accept: the revision is posted, the staff implements it, the gates pass and it merges", async () => {
  const { env, calls } = staffEnv({ action: "revise", diagnosis: "too big", revised: revisedSpec }, { noFix: true });
  env.withJev();
  env.ask(jevSays({ drops_acceptance: 0.1, adds_out_of_scope: 0.1, changes_design: 0.1 }));
  let n = 0;
  env.gates(() => (++n === 1 ? { passed: false, summary: "lint failed: x", outcomes: [] } : passing));
  const task = env.mk();
  const run = (await withKey("k", () => runTask(task, env.opts())))!;
  assert.equal(run.outcome, "merged");
  assert.equal(env.revisions.length, 1);
  assert.equal(env.revisions[0].verdict, "accept");
  assert.deepEqual(env.revisions[0].revised, revisedSpec);
  assert.match(calls[2].prompt, /^implement the revised task/);
  assert.equal(calls[2].options.resume, "s-2");
});

test("revise with a Jev hold: the revision is posted as hold and the task blocks", async () => {
  const { env, calls } = staffEnv({ action: "revise", diagnosis: "too big", revised: revisedSpec }, { noFix: true });
  env.withJev();
  env.ask(jevSays({ drops_acceptance: 0.8, adds_out_of_scope: 0.1, changes_design: 0.1 }));
  const run = (await withKey("k", () => runTask(env.mk(), env.opts())))!;
  assert.equal(run.outcome, "blocked");
  assert.match(run.reason!, /^staff: too big \(Jev: drops_acceptance 0\.8\)/);
  assert.deepEqual(env.revisions.map((r) => r.verdict), ["hold"]);
  assert.equal(calls.length, 2, "no session implements it");
});

test("no Jev key, or a Jev that throws: blocked with the diagnosis, nothing closed or revised", async () => {
  const answers = [dupAnswer(), () => ({ action: "revise", diagnosis: "too big", revised: revisedSpec })];
  for (const [i, answer] of answers.entries()) for (const key of [undefined, "k"]) {
    const { env } = staffEnv(answer, { impl: i === 0 ? {} : undefined, noFix: true });
    env.withJev();
    env.ask((async () => { throw new Error("jev down"); }) as never);
    const run = (await withKey(key, () => runTask(env.mk(), env.opts())))!;
    assert.equal(run.outcome, "blocked");
    assert.equal(run.reason, `staff: ${i === 0 ? "duplicate of #1627" : "too big"}`);
    assert.ok(!env.transitions.some((t) => t.to === "done"));
    assert.deepEqual(env.revisions, []);
    if (key) assert.ok(env.logs.some((l) => l.includes("jev failed: jev down")));
  }
});

// fix_rule (the shortlink-v9 #1828 case): the rule behind a gate, written by an earlier task, forbids what the plan allows.
const ruleAnswer = { action: "fix_rule", diagnosis: "the contract forbids an indirect import the plan allows",
  rule_change: { files: ["a.txt"], why: "the design lets stats use links.application" } };
const lowRule = { weakens_rule: 0.1, silences_failure: 0.1, code_is_wrong: 0.1 };

test("fix_rule with a Jev accept: the rule change stays, the gates and the reviewer run again, it merges", async () => {
  const { env } = staffEnv(ruleAnswer, { fix: { "a.txt": "a\nallow_indirect_imports = True\n" } });
  env.withJev();
  const seen: Record<string, any>[] = [];
  env.ask(jevSays(lowRule, seen));
  let n = 0;
  env.gates(() => (++n === 1 ? { passed: false, summary: "architecture failed: x", outcomes: [] } : passing));
  const run = (await withKey("k", () => runTask(env.mk(), env.opts())))!;
  assert.equal(run.outcome, "merged");
  assert.equal(run.staff?.action, "fix_rule");
  assert.equal(run.staff?.rule_change?.verdict, "accept");
  assert.deepEqual(run.staff?.rule_change?.files, ["a.txt"]);
  assert.match(seen[0].rule_diff, /\+allow_indirect_imports = True/);
  assert.equal(seen[0].why, ruleAnswer.rule_change.why);
  assert.match(seen[0].gates, /architecture failed/);
  assert.equal(git(env.repo, "show", "main:a.txt"), "a\nallow_indirect_imports = True");
});

test("fix_rule with a Jev hold, or no Jev: the rule change is undone and the task blocks with it as a proposal", async () => {
  for (const key of ["k", undefined]) {
    const { env } = staffEnv(ruleAnswer, { fix: { "a.txt": "a\nallow_indirect_imports = True\n" } });
    env.withJev();
    env.ask(jevSays({ ...lowRule, silences_failure: 0.9 }));
    const run = (await withKey(key, () => runTask(env.mk(), env.opts())))!;
    assert.equal(run.outcome, "blocked");
    const head = key ? /^staff: the contract forbids .* \(Jev: silences_failure 0\.9\)/ : /^staff: the contract forbids [^(]*\n\nProposed/;
    assert.match(run.reason!, head);
    assert.match(run.reason!, /Proposed rule change \(undone; apply it to unblock\):\n[\s\S]*\+allow_indirect_imports = True/);
    assert.equal(run.staff?.rule_change?.verdict, key ? "hold" : "none");
    assert.equal(git(env.repo, "show", `${run.branch}:a.txt`), "a", "the WIP keeps the rule as it was");
  }
});

test("fix_rule naming a file that is not on the base, or outside the worktree: blocked, the Jev is not asked", async () => {
  for (const files of [["new.cfg"], ["../a.txt"]]) {
    const { env } = staffEnv({ ...ruleAnswer, rule_change: { files, why: "w" } }, { fix: { "new.cfg": "x\n" } });
    env.withJev();
    let asked = 0;
    env.ask((async () => { asked++; return lowRule; }) as never);
    const run = (await withKey("k", () => runTask(env.mk(), env.opts())))!;
    assert.equal(run.outcome, "blocked");
    assert.match(run.reason!, /fix_rule without a change to rule files/);
    assert.equal(asked, 0);
  }
});

test("the usage limit and a conflict with main do not call the staff", async () => {
  let called = 0;
  const count = async () => { called++; throw new Error("not wanted"); };
  const limited = wipEnv();
  limited.staff(count);
  limited.next(limited.session({ "b.txt": "b\n" }, LIMIT_TEXT));
  assert.ok(await runTask(limited.mk(), limited.opts()).then(() => null, (e) => e) instanceof UsageLimitError);
  const env = wipEnv();
  env.staff(count);
  const work = env.session({ "a.txt": "mine\n" });
  env.next(((args: any) => {
    writeFileSync(join(env.repo, "a.txt"), "theirs\n");
    git(env.repo, "commit", "-qam", "main moved");
    return work(args);
  }) as never);
  env.gates(() => passing);
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.match(run.reason!, /conflicts with main/);
  assert.equal(run.staff, undefined);
  assert.equal(called, 0);
});

test("a failure the attempt already had the staff for does not call it again", async () => {
  const { staffEligible } = await import("./staff.js");
  assert.ok(staffEligible("lint failed: x", {}));
  assert.ok(!staffEligible("lint failed: x", { staff: { action: "give_up", diagnosis: "d", model: "m", cost_usd: 0 } }));
  assert.ok(!staffEligible("runner error: boom", {}));
  assert.ok(!staffEligible(null, {}));
});

test("a paused queue: the staff does not start", async () => {
  const env = wipEnv();
  let called = 0;
  env.staff(async () => { called++; throw new Error("not wanted"); });
  env.next(env.session({ "b.txt": "b\n" }));
  env.gates(() => { env.pause(); return { passed: false, summary: "lint failed: x", outcomes: [] }; });
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.equal(run.outcome, "paused");
  assert.equal(called, 0);
});

test("an answer outside the schema blocks with the original failure and 'staff failed'", async () => {
  for (const answer of [{ action: "delete_everything", diagnosis: "x" }, { action: "fixed" }, undefined]) {
    const { env } = staffEnv(answer);
    const run = (await runTask(env.mk(), env.opts()))!;
    assert.equal(run.outcome, "blocked");
    assert.match(run.reason!, /^lint failed: x\nstaff failed: /);
    assert.equal(run.staff?.action, "failed");
  }
  const { env } = staffEnv(fixedAnswer, { stop: "error_max_turns" });
  const run = (await runTask(env.mk(), env.opts()))!;
  assert.match(run.reason!, /^lint failed: x\nstaff failed: error_max_turns/);
});

test("the staff session uses models.staff and the implementer's permissions", async () => {
  const { env, calls } = staffEnv({ action: "give_up", diagnosis: "d" });
  env.setModels({ implementer: { model: "sonnet", effort: "medium" }, staff: { model: "opus", effort: "high" } });
  await runTask(env.mk(), env.opts());
  const [impl, staff] = [calls[0].options, calls[1].options];
  assert.equal(staff.model, "opus");
  assert.equal(staff.effort, "high");
  assert.equal(impl.model, "sonnet");
  for (const k of ["permissionMode", "allowedTools", "disallowedTools"]) assert.deepEqual(staff[k], impl[k], k);
  assert.equal(staff.hooks.PreToolUse.length, impl.hooks.PreToolUse.length);
  assert.equal(staff.cwd, impl.cwd);
  assert.deepEqual(staff.outputFormat.schema.properties.action.enum, ["fixed", "fix_rule", "already_satisfied", "revise", "give_up"]);
});
