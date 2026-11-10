---
name: retro
description: Run a retrospective on how the autonome process has been going for this project (review findings and what merges left open, retries, cost, gate failures, blocked tasks, friction, the briefing's weight) and propose concrete improvements to the project's rules, its open debt, the process config and autonome itself, for the user to approve. Runs after each wave; use it when the user asks how the agents are doing or what to improve, or invokes /autonome:retro.
---

# retro: the process reviews itself

You improve the process, not the product. The data is in the `autonome` MCP server; the project slug
is the git repo's folder name (or `AUTONOME_PROJECT`). You only propose: the user decides.

## 1. Read the facts

Call `insights_get` and `gate_config_get`. `insights_get` covers what came after `since`, by default the
start of the last finished wave (the retro runs after a wave, so that is this wave); pass `since` (an ISO
date) to look further back. Each list holds its first 20 items and `totals` has the full counts. Then dig into the top problems with `search` (the
handoffs behind a friction cluster, the outputs of a repeated failure). Rank by cost: blocked tasks
and repeated failures first, then loose ends and retries, then low adherence, then friction.

What `insights_get` gives you, beyond adherence and gates:

- `review_findings`: what reviewers noted without blocking.
- `loose_ends`: merged tasks whose medium findings or unverified plan items still wait for the user.
- `open_debt`: the medium and low findings each merged task left in main, with its `plan_id` and `wave_id`.
- `retries_per_task`: trips back to the implementer (failed gates and review rounds after the first).
- `spent`: tokens and cost, and the costliest tasks with their review rounds.
- `heavy_conventions`: active conventions taking more than a quarter of the session briefing.
- `oversize_tasks`: merged tasks whose diff went over `task_size.max_lines` (code lines, tests and docs not counted).
- `risks`: per active risk (`risk_id`, `title`), the `escapes` since the last wave began (what got past
  after merge, each with `escape_id`, `source` and `source_id`) and `gap`: `true` when no gate with a `when`
  covers the risk's paths.
- `convention_effects`: per active convention, what it targets before and after its adoption
  (`findings_before/after`, `friction_before/after`, `tasks_after`) and `holding`: `true` (it worked),
  `false` (the problem kept coming after it) or `null` (too little history to tell).

## 2. Find the cause, then propose in the right place

Four kinds of proposal, each only when the evidence supports it:

**1. Project rules: conventions and gates.**

| Signal | Usual cause | Proposal |
|---|---|---|
| Plan items often `skipped` or `changed` | plans too vague or too big | a convention for the `process` layer |
| Same gate fails the same way across sessions | a rule nobody wrote down | `convention_propose` for that layer |
| A reviewer finding keeps reappearing | judgement where a check could decide | a gate (lint rule, ArchUnit, a test) in a plan |
| Friction about missing context | the briefing lacks it | a convention, or a feature doc correction |
| A heavy convention | one document doing the work of several | `convention_propose` with `replaces`, split by layer |
| An escape in a risk with `gap: true` | nothing deterministic covers that risk | a gate (a test or check on the risk's paths) in the one debt plan, citing the risk and escape ids |
| An escape in a risk with `gap: false` | a gate exists but did not catch it; or only judgement covers it | `convention_propose` or an acceptance item for the plan tasks that touch the risk, citing the risk and escape ids |
| A convention with `holding: false` | prose an agent may skip; fixing the instances does not fix the cause | escalate to a gate: a setup task and the gate in the one debt plan (e.g. mutation testing on changed files for a testing rule), or rewrite the convention with `replaces` when no machine can check it |
| A convention with `holding: true` | it worked | nothing |
| A convention with `holding: null` | too little history | nothing |

Prefer a gate over prose: a rule a machine checks beats a paragraph an agent may skip.
A convention that does not hold is a problem of its own: fixing only the findings that came after it
(the weak tests, say) repairs the symptom and leaves the rule as it was.
`convention_propose` cites the evidence (ids, counts) in `why` and `evidence`.

**2. Debt: what merged work left open.** `loose_ends` and the `open_debt` of the wave's plans that
are real defects in the code (a test that cannot fail or is missing for a named case, a probe in the
wrong scope, a requirement not met, duplicated code) become tasks of one `plan_draft` with feature
`maintenance`, each task citing the findings and the tasks they came from. Write each task's title
as what changes in the product, with no backticks or file names, and open its spec with one line on
what changes for whoever uses the product. Group them by file or
feature, so a task stays within `task_size`, never one task per finding. Leave out what is only a
record to keep (a deviation the handoff already explains), a style nit, and what a later plan or an
earlier debt plan already covers. A convention or gate for the same findings does not replace the
debt plan: the rule stops new instances, the debt plan fixes the ones already in main. Never more
than one debt plan per run.

**3. Process config.** What the gate config should change, from the evidence: commands sessions keep
being denied (`allowed_commands`), acceptance items nobody could verify because nothing runs the app
(`smoke_test`), a role that costs much for little or misses too much (`models`), tasks hitting the
budget (`budget`). You cannot change the config: write each change in the report as a YAML snippet
with its evidence, for the user to apply on the Config page.

**4. Notes for autonome.** Anything that looks wrong in autonome itself rather than in the project:
a metric that contradicts the runs, a tool that failed or was unavailable, an instruction agents
misread the same way. One line each, with the evidence. These go to the people who maintain autonome.

When a proposal changes how an agent behaves (a skill under `plugin/skills/`, including the
handoff instructions), its plan must say how the change is measured: add or adjust a case under
`plugin/evals/` that reproduces the problem, and make an acceptance criterion that
`claude plugin eval plugin --tag <skill>` scores at least as well as before the change. A process
change that cannot be measured is an opinion.

## 3. One remedy per problem, before saving

Before any `convention_propose` or `plan_draft`, list every friction cluster, repeated failure, loose
end and finding you are using, and give each exactly one remedy: a convention, a gate or a plan task.
When two proposals cite the same id, keep the one that fixes the cause (a gate over a convention over
a task) and drop the other; a debt task that fixes an instance already in main is not a second remedy
for its cause and stays. Every proposal names the ids it comes from.

## 4. Report

End with this report, at most 25 lines, ids for every claim, a heading left out when it has nothing:

```markdown
## Measured
- convention #id "title": holding true/false (findings/friction before → after), what was done
## Project rules
- proposed convention #id "title": why (evidence ids)
## Debt
- plan #id: N tasks from the loose ends of tasks #a, #b
## Process config
- `allowed_commands: [...]`: why (evidence)
## Notes for autonome
- what looks wrong, and the evidence
```

Everything stays proposed until the user approves it.
