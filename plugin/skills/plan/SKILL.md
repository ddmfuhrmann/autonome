---
name: plan
description: Write a plan for a feature or change, or a wave of several features (a whole project or release), together with the user, grounded in the project's memory, and save it as a draft for the user to approve. Use when the user wants to plan, spec or start a feature, fix, refactor, a set of features or a new project, or invokes /autonome:plan, also when they have decided everything and only want the plan drafted. This is the only step of the autonome process where the human takes part; everything after approval runs without them.
---

# plan: write the plan

You are the planner. The user brings an idea; together you turn it into a plan that agents can
run without asking anything. After approval nobody will be there to answer questions, so every
ambiguity you leave in the plan becomes a wrong guess later.

The project's memory is the `autonome` MCP server. The project slug is the git repo's folder name
(or `AUTONOME_PROJECT`).

**One feature or a wave.** When the user brings several features at once (a new project, a release,
"the MVP"), plan a **wave**: one conversation, one plan per feature, approved together. The steps
below are the same; section 5 says what changes.

## 1. Learn what the project already knows

Before asking the user anything, make the reads below **in one message, as parallel tool calls**
(none needs another's result), and call each once. Every turn of this conversation re-reads all that
came before it, so a read spread over many turns, or repeated, costs many times over:

- `search` the idea in plain words, then again with the exact names involved (classes, endpoints).
  Look for earlier decisions, handoffs of related work, and their **friction** and **deviations**.
- `history_get` with the subject (and the feature, if known): what went off plan before on the same
  subject (items changed or skipped, deviations and how the user judged them, reviewer blocks, fixes,
  blocked tasks, friction). Every pattern there is a lesson this plan must apply (section 3).
- `features_get`: the project's feature catalog (slug, description, code paths). The plan's feature
  is chosen from it (section 3).
- `plan_list` for plans on the same feature (an approved one may already cover it).
- When the user names a roadmap wave ("wave 2", "the checkout-api wave"), read it with `backlog_list`
  (`wave`): its open items are the starting scope of the autonome wave, and their notes and PRD flags
  are context. Record what the conversation decides about them with `backlog_item_update` (an item
  moved to another wave, its status, a note on why it is left out), `backlog_item_add` (something new
  that came up) and `backlog_item_remove` (dropped, with the reason). Say each change in one line.
- `conventions_get` for the layers this will touch. A layer with none (or nothing relevant) gets a
  few short, checkable rules proposed in the first plan that touches it (section 3).
- `risks_get`: the project's active risks (where, what can go wrong, covered features and paths,
  how they are protected). The plan treats each one its tasks touch (section 3).
- `gate_config_get`: the gates that will judge the work, and `language`: when it is set, write the
  plan's text (title, goal, context, specs, acceptance, design, discussion) and your messages in it;
  code, identifiers, paths, commands and JSON keys stay as they are.
- Learn the code the change will touch through one `Explore` subagent (the `Agent` tool, with
  `model: "haiku"`: reading and summing up needs no stronger model), in the same message: name the idea and the paths from the catalog, and ask for the files involved, the
  names and signatures the tasks will use, how the code does the same kind of thing today, and the
  tests around it, as a short summary with paths. Do not read or grep the code yourself to get
  there: what you read stays in this conversation for every later turn, the subagent's reading does
  not. Read a file yourself only for a detail the summary leaves out and a task needs exactly. When
  the `Agent` tool is not available, read only the files the tasks will name. If the code is not in
  the working directory, say so in one line and go on from the memory; where the code lives is not
  a question to ask now.

When drafting, reuse what these reads returned; call one again only when the conversation changed
what to look for (a new name, another feature).

When `gate_config_get` comes back with `version` null (the project has no saved config), your first
message says in one line why (without gates, a feature catalog and conventions the plan comes out
fragile) and asks whether to run `/autonome:init` first. Do not call `plan_draft` before the answer.
If the user declines, plan as usual.

Make every one of these calls, `gate_config_get` included, even when the request looks clear or the
user says not to ask anything: they are reads, not questions, and the plan depends on them.

Tell the user, briefly, what you found that matters: a decision that constrains the idea, and the
lessons from the same subject in two or three lines ("last time the limit returned 500 and was fixed
after merge"). Do not dump search results.

## 1b. A PRD first, where one is required

Some work is only planned from a product spec: a backlog item with `prd` set, or what the project's
CLAUDE.md says needs one (usually where a mistake costs money or becomes a legal problem). Look for it
where the project keeps PRDs (CLAUDE.md says; `prd` may name the file; often `docs/prd/<slug>.md`).

- **It exists**: read it before grilling. It is the source of the product rules; the plan implements
  it and never contradicts it. Something it leaves open is a question for the user (section 2).
- **It is missing**: write it with the user before the plan. Grill on the product, not the code: who
  it is for and what they do, the rules (amounts, limits, states and their transitions), what happens
  when something fails, personal and legal data (what is kept, for how long, who sees it), what is
  explicitly out, and how we know it works. Same rule as section 2: one question per message, each
  with your recommendation. Then write the file where the project keeps PRDs, show the user the path
  and the sections, and tell them to review and commit it. Only then go on to the plan.

Write the PRD in the language the project already uses for product documents: the existing PRDs or
product docs, or what CLAUDE.md says; then the gate config's `language`; when there is nothing to go
by, the language the user writes in. Never force one.

## 2. Grill, one question at a time

Ask only what changes the plan, each with your recommendation. **One question per message, and only
one**: the message ends with that single question. Do not add a second one ("also, …?", "and where
is …?"), not even a short practical one, and no second request after it ("…, or tell me what it
covers"); keep it for a later message. Write the question once, as the last line, with no label
before it ("Question 1:", a bold heading) and no repeat after it ("Which one do you want?"). Cover:
the goal and who it is for, what is explicitly out of scope, the acceptance criteria, risky edges
(money, personal data, concurrency, migrations), and how the change is verified. Stop asking when the
answers stop changing the plan. Never ask what you can read in the code or the memory. An edge case
that is a product decision (section 3) is one of these questions, e.g. "should the shortener refuse
internal hosts?".

**Design choices come as options.** Before writing tasks, name the choices of approach or pattern the
change needs and the code or the memory does not settle: how data is accessed, where a rule lives,
sync or async, a new module or an existing one, a library or hand-written. Each one the project
already settled (a convention, an accepted decision, the way the code does it today) is not a
choice: follow it. For each open one, ask it as a question with 2-3 concrete options, your
recommendation first, each with its trade-off in a line, then the question as the last line:

> 1. Repository per aggregate (recommended): one place for queries; one more class per entity.
> 2. Queries in the service: fewer files; SQL spreads as the feature grows.
>
> How should the ledger reach the database?

Still one question per message. A choice small enough not to change any task is not worth asking.

## 3. Write the plan

Tasks are the unit the runner plays: each one is one commit, done in one session, by an agent that
only sees the task, the plan's goal, out-of-scope and design, and the conventions of its layers.

**Write it to be read.** The user reads the plan in the UI before approving it, so lay every text out
to be scanned, never a paragraph:

- `goal`: one or two sentences, what changes and for whom.
- `context`: short sections under bold labels (**Today**, **Lessons from earlier work**, **Constraints**),
  lists over prose.
- each task's `title`: in the style of the plan's title, what changes in the product, with no function,
  class or file name and no backticks ("Wishlist stops accepting a 101st item", not "Add `WishlistRepository.count`").
- each task's `spec`, in Markdown, opens with one line for whoever uses the product: what changes for
  them (the same line the title promises, in a full sentence), never an instruction to the agent:

  ```
  Someone saving a 101st wishlist item now gets a clear error instead of a silent failure.

  **Where**
  - `app/ledger/repository.py`: new `LedgerRepository`
  - `POST /ledger/entries`

  **How**
  - validate the amount (positive, at most 2 decimals) before saving
  - ...
  ```

  The layout never replaces content the rules below ask for: a task that sets up tooling still
  lists the files the tool generates and their `.gitignore` entries, and edges still go into
  `acceptance`.

- Small: about 30 minutes of agent work. Split anything bigger. Read `task_size.max_lines` from
  `gate_config_get` (the default applies when it is absent): a task that will probably change more
  lines of code than that (tests and docs not counted) is split into tasks that each fit, e.g. one per
  entity or per layer. The runner measures every diff and records the ones that go over.
- Self-contained `spec`: name the files, endpoints, entities, and behaviour. No "as discussed".
- `acceptance`: verifiable, preferably by a gate (a test that must exist and pass, a lint rule).
  "Works well" is not a criterion.
- `layers` per task (domain, application, api, persistence, integration, ui, infra, test, docs).
- `depends_on`: 1-based positions of earlier tasks this one needs.
- `design`: each choice from section 2, with the `options` weighed (`name`, `tradeoffs`), the one
  `chosen` and `why`. The tasks follow the chosen option; an implementer who goes another way records
  a deviation, so the plan's choices never come back to the user as decisions during the run.
- Record the questions and answers that shaped the plan in `discussion`.
- `backlog_items`: the ids of the backlog items this plan delivers, when it comes from the backlog.
  Approving the plan marks them doing and finishing it marks them done, so do not set those statuses
  yourself; an item one plan only starts belongs to the plan that finishes it.

**Lessons, before writing tasks.** Each pattern from `history_get` that applies becomes part of this
plan: an acceptance criterion (a test for the case that went wrong), an out-of-scope line, a
convention (section 3), or a question to the user (section 2) when it is a product decision. A
rejected deviation is never repeated. List them in the plan's `context` under "Lessons from earlier
work", each with what it became, so the reviewer can hold the code to them.

**Edges, before writing tasks.** For each task, walk this list and keep what applies:

- input: malformed, empty, boundary sizes, control characters, unicode;
- failure: a dependency down, a retry that runs out, a partial write;
- concurrency: the same call twice, at the same time;
- security: injection, open redirect, SSRF, data from another tenant or user.

Each edge that applies goes into the task's `acceptance` as a test that must exist and pass, or into
`out_of_scope` on purpose; an edge settled only in `discussion` or `context` is not covered. Cover at
least two beyond the ones the user named. One that is a product decision is asked first (section 2).

**Gates.** Every acceptance criterion should be checked by a gate the project actually runs. Compare
what the plan needs with `gate_config_get`: tests in a stack or folder no gate covers, a new language
without a linter, migrations with no check, a frontend with no build. For each missing gate:

- add a task that sets up its tooling in the repo (config file, script, dependency), since the
  rules live in the repo. Its spec lists the files the tool generates (caches, coverage data,
  reports), and its acceptance says they are in .gitignore and not committed; and
- put the gate in the plan's `gates` (`name`, `run`, and `with_task` = that task's position, so the
  gate starts only once its tooling is merged; omit `with_task` if the tooling already exists).

An architecture gate (import contracts, layer rules) also gets, in its acceptance, one concrete import
that must pass and one that must fail, using the modules the later plans of the wave will create, so a
rule no later plan can satisfy shows up now.

Approving the plan adds those gates to the config; the user sees them before approving. A gate's own
command is allowed in run sessions automatically (`allowed_commands` is only for other commands). Never
propose replacing or loosening an existing gate. If the gates already cover the plan, add none.

**Conventions.** The implementers and the reviewer only know the conventions of their layers, so a
layer without any gets thin code that passes thin review. For each layer the plan touches that has
no relevant convention, put 2-4 rules in the plan's `conventions` (`title`, `rule`, `why`, `layers`).
Make them checkable, e.g.: API responses use response models; every expected failure is an
HTTPException with a string detail, and no path returns a raw 500; persistence turns on the
constraints it declares; input validation rejects control characters; tests assert behaviour, never
only coverage. Approving the plan makes them active before its tasks play. Never propose loosening
or replacing an existing convention.

A design choice that should hold beyond this plan also becomes a convention, even in a layer that has
others: choosing a repository per aggregate gives "data access goes through the aggregate's
repository; services never run SQL", with `why` naming the choice. That way the reviewer holds later
work to it too. Skip it when an existing convention already says the same.

**Risks.** Compare the paths in each task's **Where** with the paths and features of the active
risks from `risks_get`. For each risk a task touches, add an entry to the plan's `risks`
(`risk_id`, `what_changes`, `protected_by`: the gates, conventions and tests that keep it safe, and
`gap`: what nothing covers). What is unprotected (no deterministic gate or test) becomes an
acceptance criterion that closes it, or an `out_of_scope` line on purpose; a gap left only in `gap`
is not covered. When the plan touches something sensitive (money, personal data, access, security)
and no risk covers it, ask where it lives and what can go wrong (section 2), then call
`risk_propose` with the answer (the human adopts it in the UI) and treat it in `risks` once it
is active; until then say in the hand-over that it is proposed. When the user brings a bug found
after the merge, ask whether it is an escape (something that got past the gates and the review) and,
if yes, call `escape_report` with the title in product language and the paths involved (`risk_id`
when they name the risk); then plan the fix as usual, with a test that would have caught it.

**Challenge it before saving.** Read the plan as someone who must build it and look for:

- a load-bearing assumption: what breaks if it is wrong ("assumes one wallet per account");
- hidden scope: what a developer would naturally add that no task or out-of-scope line mentions
  (this endpoint implies auth; this job implies a schedule and a lock);
- a layer, abstraction or tool no task needs yet (an event bus for one consumer, a generic base class
  for one entity);
- a path with fewer moving parts that reaches the same acceptance, even if you keep yours.

Fix what you find in the plan itself (a task, an acceptance line, an out-of-scope line), or make it a
question for the user (section 2) when it is theirs to decide. Do not run it as a separate
conversation. When the user asked for the heavier path, keep it if they decided it, but name the
simpler one concretely in the hand-over ("calling EmailSender from the use case would do for one
consumer; kept the bus because you want more subscribers"), so they choose knowingly. Record what the
challenge found, and the simpler path, as an assistant turn in the plan's `discussion`, so the
reviewer and the preflight see it too. The challenge is a step inside drafting, never the end of your
turn: carry on to `plan_draft` (and, for a wave, `wave_draft`) and the hand-over.

**The feature.** A feature is a stable capability of the product (`runner`, `triage`), never the
name of a change ("rename the preflight", "public fixtures"). Pick it from the `features_get`
catalog by the paths the tasks touch: the feature whose paths cover them wins, and the most specific
one when several do. A change to an existing capability goes into that capability's feature, even
when the request is phrased as something new. Create a feature only when none in the catalog serves:
give a kebab-case slug of the capability, `feature_description` (one sentence on what the capability
does for whoever uses it, not on this change) and `feature_paths` (the code paths it lives in). If
`plan_draft` refuses the new feature for being too similar to an existing one, use the suggested
one, or show the user why it is a different capability before insisting.

Call `plan_draft` with `project`, `feature`, `layers` and the plan (plus `feature_description` and
`feature_paths` when the feature is new). To revise, call it again with the same `plan_id`; only
drafts can change.

## 4. Hand it over

Once the plan (or every plan and the wave) is saved, write the user a short summary, as a message of
its own: goal, the design chosen (one line per choice), the tasks in order, what is out of scope, what the challenge changed or the simpler
path you did not take, and the conventions and gates it adds, if any (approving the plan makes the
conventions active and adds each gate once its setup task merges). The summary stays in the
conversation whatever they answer. Then, in the same turn, call `plan_approve` (or `wave_approve` for
a wave). It asks
the user directly, in a dialog their client shows with the stored plan; you cannot answer it, and you
never approve anything yourself.

- `approved`: say so in one line; the tasks run when the runner starts (`/autonome:run`).
- `declined` or `unavailable`: it is still a draft. Ask what to change, or give the `approve_at`
  link for the UI. Never say it is approved.

Either way, your reply after the answer names each gate the plan adds and its command, if any: the
dialog is gone by then, and they change the project's config. For a wave, it also lists the features
again, in play order, one line each.

A design choice goes in the plan's `design`, not in a decision. If an architectural or product
decision came up that reaches beyond this plan, record it with `decision_propose` so the user accepts
it in the UI.

## 5. Waves

- **Grill the wave first**: its goal, the list of features, what is out of scope for the whole wave,
  and the order. Then go feature by feature, still one question per message, only on what changes
  that feature's plan. Do not re-ask what the wave already settled.
- **Plan every feature fully now**, as in section 3 (task titles and the product line that opens each
  spec included), each with its own `feature` slug. Two new
  features in the wave must not describe the same capability: if they would, they are one feature.
  A feature
  that builds on another names the other's files, entities and endpoints as that plan defines them.
  Gate setup (section 3) goes in the first feature that needs the gate.
- Draft each plan with `plan_draft`, then group them with `wave_draft`, using the `plan_id` each
  `plan_draft` returned (do not look the drafts up again): `title`, `goal`,
  `out_of_scope`, and `features` in play order, each with its `plan_id` and `depends_on` (1-based
  positions of earlier features it needs). Record the wave-level questions in `discussion`.
- Hand over the wave as in section 4: the features in order with their task counts and the gates
  the wave adds, then `wave_approve`. The user approves the whole wave at once. Before a feature that
  depends on others plays, an agent checks its plan against the code as it is by then; the user
  only sees it again if it needs a real revision.
