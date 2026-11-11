# How the memory works

autonome-context is the project's memory: what was planned, decided, built and learned, kept so
that the next agent starts from it instead of from scratch. Agents read and write it through an MCP
server; the plugin's hooks and the runner through an HTTP API; the human through the web UI.

## The pieces

```mermaid
flowchart LR
  subgraph you["You"]
    ui["Web UI<br/>approvals, queue, waves, settings"]
  end
  subgraph claude["Claude Code"]
    plan["plan session"]
    hooks["plugin hooks<br/>briefing · gate hook · handoff"]
    runner["runner (autonome run)<br/>implementer · reviewer · preflight · tester · retro"]
  end
  subgraph context["autonome-context (Docker)"]
    mcp["MCP server<br/>/mcp"]
    api["HTTP API<br/>/api"]
    web["UI<br/>/ui"]
    db[("Postgres + pgvector<br/>documents · versions · chunks · gate runs")]
    ollama["Ollama<br/>nomic-embed-text"]
  end
  plan -- "search, plan_draft, plan_approve…" --> mcp
  runner -- "claim, transition, preflight, smoke test" --> api
  runner -- "search, conventions, history" --> mcp
  hooks -- "briefing, gate runs, handoffs" --> api
  ui --> web
  mcp & api & web --> db
  db -. "embeddings" .- ollama
```

Everything binds to localhost. Approvals and edits to conventions and the gate config happen only
in the UI or through a question the client shows the human (MCP elicitation); no agent can make them.

## What it stores

Every item is a **document** with a type, a status, a feature and layers. Changes never overwrite:
each one is a new **version**, and search only sees the latest.

| Type | What | Written by |
|---|---|---|
| `plan` | goal, scope, tasks, the conventions and gates it proposes | plan, with the human |
| `wave` | several plans approved together, in order | plan |
| `task` | one unit the runner runs, with every run (review, gates, diff, cost) | approval, then the runner |
| `handoff` | what a session did against its plan: deviations, decisions, friction | the handoff writer, after every session |
| `decision` | a choice and why (imported ADRs too); a deviation also keeps its `triage_history` | handoffs, `decision_propose`, imports, the runner's triage |
| `convention` | a rule per layer the agents follow and the reviewer enforces | the human, plans, retro |
| `gate_config` | the project's gates, review, models, review after merge… ([guide](configuration.md)) | the human, in the UI |
| `feature_doc` | the living doc of a feature, and the system overview | the docs writer, once the queue runs dry after merges |
| `backlog` | the roadmap's waves, not yet planned | imports |

Plus two tables outside the documents: **gate runs** (every gate result, the facts behind the
gate hook and the insights) and the **raw transcripts** of sessions, compressed and never indexed.

## The feature catalog

The `feature` table is the project's catalog: each feature has a slug, a **description** and the
**paths** it lives in, plus the embedding of the description. A feature is a stable capability of the
product, not a change.

Only `store.resolve_feature` adds a feature. It works like this:

- A slug already in the catalog comes back as it is; its description does not change.
- A new slug needs a description. Without one it is refused, and the error lists the catalog.
- The slug is normalized to lowercase kebab-case; one with nothing left is refused.
- The description is embedded and compared by cosine with the project's other features (same
  embedding model; features without an embedding are left out). At or above `FEATURE_SIMILAR_AT`
  nothing is created and the answer carries `similar_to`, the closest feature. The caller decides:
  refuse, or use that one. Scheduled maintenance creates `maintenance` with a fixed description.
- The handoff writer of an interactive session receives the catalog (slug, description, paths) in its
  prompt and picks the feature whose paths cover the changed files, the most specific winning. It only
  creates a feature when none fits, sending `feature_description` and `feature_paths` with the new
  slug; a real doubt between two gives `null`. If the context is down the prompt says there is no
  catalog. A task session takes the feature from the task, whatever the writer says.
- Two equal calls at once leave one row.

The living doc of a feature has two parts, **Product** (`problem`, `what_it_does`, `how_to_use`,
`limits`: no code paths, gates or function names) and **Technical** (`how_it_works`, `code`, `rules`,
`diagrams`, `entities`, `interfaces`, `decisions_in_effect`, `known_issues`, `development`), plus
`kind`. The feature page shows Product first; a doc in the old shape (`overview`, `how_it_works`)
still renders as it did. "Export as HTML" on the feature page (and on the full overview) downloads the doc alone as one HTML file with the stylesheet inline; diagrams still load mermaid from the CDN. `PUT /api/projects/{p}/features/{f}/doc` also takes an optional
`description` (re-embedded, no similarity check; empty is ignored) and `paths`, which update the
catalog. The features page lists every catalog feature with its description, documented or not; the
summary under it is `product.what_it_does`, or `overview` in the old shape.

The docs agent writes that shape. Product explains for the person who uses the feature (problem, what
it does, how to use, limits); Technical covers flows, where the code lives, rules, diagrams and gates.
It also answers with a `catalog` (`description`: one sentence of the capability; `paths`: the globs the
feature really occupies, read in the code), which it sends in the `PUT` so the catalog stays true. The
system overview reads each feature's `product.what_it_does` (or `overview` in the old shape).

`create_document` with a slug outside the catalog fails; it never creates the feature. The limit and
how it was measured: [benchmarks/feature-similarity.md](benchmarks/feature-similarity.md).

## From a session to something searchable

```mermaid
flowchart LR
  s["Session ends"] --> h["Handoff writer writes the handoff<br/>(another agent, facts from git and gate runs)"]
  h --> r["Redact<br/>CPF, emails, secrets"]
  r --> v["New document version"]
  v --> c["Chunk<br/>one chunk per section, several strategies"]
  c --> f["Fit<br/>split what exceeds the model's context"]
  f --> e["Embed<br/>Ollama"]
  e --> idx[("chunks + vectors<br/>+ full-text")]
  e -. "embedding fails" .-> d["version kept without chunks<br/>reindex picks it up"]
```

- **Redaction** runs before anything is stored: personal data never reaches the memory.
- **Chunking** is a lab variable: every version is indexed by several strategies (per section with
  context, per section bare, whole document) so they can be compared on the same questions.
- **An indexing failure never fails the write**: the version is saved, and
  `autonome-context reindex` indexes what was left behind.

## How agents find things

```mermaid
flowchart TB
  q["question: 'why is the balance derived?'"] --> m{mode}
  m -- "vector (default)" --> vec["closest chunks by meaning"]
  m -- "fts" --> fts["exact words: class and function names"]
  m -- "hybrid" --> rrf["both, fused by rank (RRF)"]
  vec & fts & rrf --> one["best chunk per document<br/>filtered by project, feature, layer, type"]
```

Vector search is the default because it measured best (paraphrases, and Portuguese questions over
English text: [retrieval benchmark](benchmarks/retrieval.md)). Vector hits below a cosine similarity
of 0.6 are dropped: on confere-v2, questions unrelated to the project topped out at 0.585 and related
ones started at 0.64, so an empty answer means the memory has nothing on it. Besides `search`, agents get the
memory already shaped for their job:

| Tool or call | Gives | Used by |
|---|---|---|
| briefing (SessionStart) | the task, its plan, the conventions of its layers, earlier friction, preflight notes | every session |
| `conventions_get` | the rules of the layers a change touches | plan, implementer, reviewer |
| `history_get` | what went off plan before on the same subject: skipped items, deviations and who judged them (`judged_by`: a triage backend or `human`, with the `verdict`), reviewer blocks, fixes, blocked tasks | plan, preflight |
| `insights_get` | adherence, gate failures, retries, friction grouped by meaning, advisory review findings, `open_debt` (medium and low findings merged tasks left), triage verdicts and what happened next, and `convention_effects`: per active convention, findings and friction before and after its adoption (`findings_before/after`, `friction_before/after`, `tasks_after`) and `holding` (true, false, or null when too little history) | retro |
| `plan_get`, `plan_list`, `gate_config_get` | plans and the gates that will judge the work | plan, preflight |

## How it learns

```mermaid
flowchart LR
  planning["plan<br/>reads decisions, conventions,<br/>history, backlog"] --> plan["plan + proposed<br/>conventions and gates"]
  plan --> run["run<br/>implementer → gates → reviewer → merge"]
  run --> handoff["handoffs, gate runs,<br/>review findings"]
  run --> after["smoke test · review after merge<br/>fixes as new tasks"]
  handoff & after --> retro["retro (after each wave)<br/>proposes conventions with evidence"]
  retro --> you{"you approve"}
  you --> planning
```

The loop closes in two places: **retro** turns what repeated into conventions the next plans start
from, and **plan** reads the history of the same subject so a lesson is applied, not relearned.

## Lifecycles

Only the transitions below exist; the context refuses any other, and those marked *human* only
come from the UI or an elicitation the human answers.

```mermaid
stateDiagram-v2
  direction LR
  state "plan" as P {
    [*] --> draft
    draft --> approved: human
    approved --> held: preflight needs a revision
    held --> approved: human (accept or keep), or the runner when Jev accepts the revision (preflight.triage)
    approved --> blocked: smoke test keeps failing
    blocked --> approved: human retries
    blocked --> done: human accepts as is
    approved --> done: every task merged (and smoke test passed)
  }
```

```mermaid
stateDiagram-v2
  direction LR
  state "task" as T {
    [*] --> pending
    pending --> running: runner claims it
    running --> done: gates + reviewer pass, merged
    running --> blocked: repeated failure or budget
    blocked --> pending: human retries
    running --> pending: infrastructure error, usage limit
  }
```

A task never waits for the human before its merge. What matters to the human is a **risk**; at the
"decides and shows" level the task merges as usual and the human sees it afterwards, in the approvals
queue, without anything blocking.

A decision recorded by a handoff is **in effect** unless it departs from the plan or a convention
(a deviation). With the triage on, the **runner** moves a proposed deviation (`proposed → accepted`
or `rejected`) with the classifier's verdict, which is kept in the decision's `triage_history`
(backend, model, the state shown, the answers, the verdict, the round). A rejection queues a task to
undo it; when `max_rounds` run out it stays proposed, marked exhausted, off the queue. A deviation that
follows one rule against another (`rule_conflict`) is escalated: it stays proposed, with no undo task,
in the approvals queue as a non-blocking rule conflict; the decision is marked `triage_conflict` and
insights lists it under `conflicts`. With the triage off it waits for the human as before. Every
reviewer round of a task is kept in the run's `reviews`, with each finding's outcome. Deviations are
triaged, and so is every accepted decision: the runner screens it first (one question, `is_deviation`; the result is kept in the decision's `screening`) and
reopens it as a deviation (`accepted → proposed`, `screened_as_deviation`) when the score reaches
`reject_at`, then the triage judges it as any other. The human's reject outranks the triage: a
decision from the handoff of an undo task for a decision the human rejected is marked
`undo_of_human_reject` and accepted as the human's choice, neither screened nor judged (an undo of a
triage reject is still judged, with its round). So is a decision the handoff writer marks
`human_choice` (`{"quote": ...}`, the human's own words, set only when the transcript shows the human
choosing it): it is recorded `accepted` even if flagged as a deviation, and is never screened, judged
or undone by the triage; only the human's reject in the UI undoes it. Proposed conventions, after-merge reviews, holds before merge and blocked
tasks stay with the human. A task under *review after merge* is merged and
waits for the human's review in the background; "needs a fix" becomes a new task.

## Where it lives and how to keep it

The data is the Postgres volume of the `compose.yml` stack. Back up and restore with the commands
in the [configuration guide](configuration.md#5-keeping-the-memory-safe); remove a project with
`autonome-context delete-project`.
