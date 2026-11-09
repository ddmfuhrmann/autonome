"""Plans, waves and their tasks. A plan is drafted by an agent with the human, approved only by the
human, and approval turns its tasks into the queue the runner plays. A wave groups the plans of
several features: the human approves them together, and they play in dependency order."""

import fnmatch
import re
from datetime import UTC, datetime
from typing import Literal

import yaml
from psycopg import AsyncConnection
from pydantic import BaseModel, Field, model_validator

from . import backlog, risks, rules, store
from .gates import Gate, GateConfig


class TaskSpec(BaseModel):
    title: str
    spec: str = Field(description="what to do, concretely enough to be done without asking. Markdown, laid out "
                                  "to be scanned, never one paragraph: a line on what changes, then **Where** "
                                  "(files, endpoints, entities, as a list) and **How** (the steps, as a list)")
    layers: list[str] = []
    acceptance: list[str] = Field(default=[], description="verifiable criteria, ideally checked by gates")
    depends_on: list[int] = Field(default=[], description="1-based positions of earlier tasks in this plan")


class ProposedGate(Gate):
    with_task: int | None = Field(
        default=None, description="1-based position of the task that sets this gate up; the gate joins the "
                                  "gate config when that task is merged. Omit if the tooling already exists.")


class ProposedConvention(BaseModel):
    title: str
    rule: str = Field(description="short and checkable, e.g. 'every API response uses a response model'")
    why: str = ""
    layers: list[str] = Field(default=[], description="the layers it applies to; empty for all")


class DesignOption(BaseModel):
    name: str = Field(description="short, e.g. 'repository per aggregate'")
    tradeoffs: str = Field(description="what it costs and what it buys, in one or two lines")


class DesignChoice(BaseModel):
    """A choice of approach or pattern the plan makes up front, so the implementers do not make it."""

    topic: str = Field(description="what is being decided, e.g. 'data access'")
    options: list[DesignOption] = Field(min_length=2, description="the options weighed, the chosen one included")
    chosen: str = Field(description="the name of the chosen option")
    why: str = Field(description="why this one, for this project now")

    @model_validator(mode="after")
    def _chosen_is_an_option(self):
        if self.chosen not in {o.name for o in self.options}:
            raise ValueError(f"chosen {self.chosen!r} is not one of the options of {self.topic!r}")
        return self


class Turn(BaseModel):
    role: str
    text: str


class PlanRisk(BaseModel):
    """How the plan treats one active risk its tasks touch."""

    risk_id: int = Field(description="id of the active risk (risks_get)")
    what_changes: str = Field(description="what the plan changes in that part of the product")
    protected_by: str = Field(description="how the risk stays protected while and after the change: gates, "
                                          "conventions, tests")
    gap: str = Field(default="", description="what is not covered, if anything")


class PlanBody(BaseModel):
    title: str
    goal: str = Field(description="one or two sentences: what changes, and for whom")
    context: str = Field(default="", description="Markdown, laid out to be scanned: short sections under bold "
                                                 "labels, lists over paragraphs")
    scope: list[str] = []
    out_of_scope: list[str] = []
    acceptance: list[str] = []
    risks: list[PlanRisk | str] = Field(
        default=[], description="one entry per active risk the tasks touch (paths in backticks under **Where** "
                                "that a risk covers); plans from before are plain text and stay readable")
    tasks: list[TaskSpec]
    gates: list[ProposedGate] = Field(
        default=[], description="gates this plan needs that the project's gate config lacks; approving the "
                                "plan adds them")
    conventions: list[ProposedConvention] = Field(
        default=[], description="rules for layers the project has none (or nothing relevant) for; approving "
                                "the plan makes them active, before its tasks play")
    design: list[DesignChoice] = Field(
        default=[], description="choices of approach or pattern the plan makes, each with the options weighed; "
                                "the tasks follow the chosen option, and going another way is a deviation")
    discussion: list[Turn] = Field(default=[], description="the questions and answers that shaped the plan")
    backlog_items: list[str] = Field(
        default=[], description="ids of the backlog items this plan delivers (e.g. w2-ledger); approving the plan "
                                "marks them doing, finishing it marks them done, abandoning it puts them back to next")


async def mark_backlog(conn: AsyncConnection, plan: dict, status: str) -> None:
    """Keeps the backlog in step with the plans that deliver it. A plan that ends done closes its items;
    one abandoned puts them back. An item already done stays done."""
    for key in plan["body"].get("backlog_items") or []:
        try:
            doc, i = await backlog._locate(conn, plan["project"], key)
        except rules.Forbidden:
            continue  # removed from the backlog since the plan was written
        if doc["body"]["items"][i].get("status") == "done" and status != "done":
            continue
        await backlog.update_item(conn, None, plan["project"], key, by=f"plan #{plan['id']}", status=status)


class WaveFeature(BaseModel):
    plan_id: int = Field(description="a draft plan of this project")
    depends_on: list[int] = Field(default=[], description="1-based positions of earlier features in this wave")


class WaveBody(BaseModel):
    title: str
    goal: str
    out_of_scope: list[str] = []
    features: list[WaveFeature] = Field(description="in the order they should be played")
    discussion: list[Turn] = Field(default=[], description="the questions and answers that shaped the wave")


class Preflight(BaseModel):
    """The runner's check of a wave plan against the code as it is when its turn comes."""

    verdict: Literal["ready", "revise"]
    notes: str = Field(default="", description="what the implementers should know about the code as it is now")
    plan: PlanBody | None = Field(default=None, description="the revised plan, when the verdict is revise")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def task_paths(spec: str) -> list[str]:
    """The paths a task names: what is in backticks under its **Where**."""
    where = re.split(r"\*\*Where\*\*", spec, maxsplit=1)
    if len(where) < 2:
        return []
    section = re.split(r"\*\*How\*\*", where[1], maxsplit=1)[0]
    return list(dict.fromkeys(p for p in re.findall(r"`([^`\s]+)`", section)))


async def check_risks(conn: AsyncConnection, project: str, body: PlanBody) -> None:
    """Refuses a plan whose tasks name paths of an active risk that has no entry in `risks`."""
    for r in body.risks:
        if isinstance(r, PlanRisk):
            doc = await store.get_document(conn, r.risk_id)
            if not doc or doc["type"] != "risk" or doc["project"] != project:
                raise rules.Forbidden(f"risks entry {r.risk_id} is not a risk of {project}; use an id from risks_get")
    paths = [p for t in body.tasks for p in task_paths(t.spec)]
    if not paths:
        return
    treated = {r.risk_id for r in body.risks if isinstance(r, PlanRisk)}
    missing = [d for d in await risks.risks_for(conn, project, paths=paths) if d["id"] not in treated]
    if missing:
        raise rules.Forbidden(
            "the plan touches active risks it does not treat; add an entry to `risks` "
            "(risk_id, what_changes, protected_by, gap) for: "
            + "; ".join(f"#{d['id']} {d['body']['title']}" for d in missing))


async def draft(
    conn: AsyncConnection, indexer: store.Indexer, project: str, feature: str | None, layers: list[str],
    body: PlanBody, plan_id: int | None = None, feature_description: str | None = None,
    feature_paths: list[str] = [],
) -> int:
    """Creates a draft plan, or revises one that is still a draft (the feature is not checked again).
    A feature outside the catalog needs a description, and must not be similar to a catalog one. A plan whose
    tasks touch an active risk needs an entry for it in `risks`."""
    await check_risks(conn, project, body)
    data = body.model_dump(mode="json")
    for key in body.backlog_items:
        await backlog._locate(conn, project, key)  # an unknown id answers with close matches
    async with conn.transaction():
        if plan_id is None:
            if feature:
                r = await store.resolve_feature(conn, indexer.embedder, project, feature, feature_description, feature_paths)
                if r["similar_to"]:
                    raise rules.Forbidden(
                        f"feature {r['slug']!r} is similar to {r['similar_to']!r}: use {r['similar_to']!r} "
                        "or describe how it differs")
                feature = r["slug"]
            return await store.create_document(conn, indexer, project=project, type="plan", body=data,
                                               feature=feature, layers=layers, status="draft")
        doc = await store.get_document(conn, plan_id)
        if not doc or doc["type"] != "plan" or doc["project"] != project:
            raise rules.Forbidden(f"plan {plan_id} does not exist in {project}")
        if doc["status"] != "draft":
            raise rules.Forbidden(f"plan {plan_id} is {doc['status']}; only drafts can be revised")
        await store.add_version(conn, indexer, plan_id, data)
        return plan_id


async def apply_gates(conn: AsyncConnection, indexer: store.Indexer | None, project: str, gates: list[dict],
                      source: dict) -> None:
    """Adds gates (by name, never replacing one) to the project's gate config. Only called on behalf of
    a human: the approval of the plan that proposed them. Comments in the YAML do not survive. `source`
    ({"plan_id", "task_id"}) is kept on the new version, so it says who wrote it."""
    doc = await store.latest_of_type(conn, project, "gate_config")
    cfg = (yaml.safe_load(doc["body"]["yaml"]) if doc else None) or {}
    names = {g.get("name") for g in cfg.get("gates", [])}
    new = [Gate.model_validate({k: v for k, v in g.items() if k != "with_task"}).model_dump(mode="json", exclude_defaults=True)
           for g in gates if g["name"] not in names]
    if not new:
        return
    cfg["gates"] = cfg.get("gates", []) + new
    text = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)
    GateConfig.from_yaml(text)
    await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": text, "source": source})


async def apply_conventions(conn: AsyncConnection, indexer: store.Indexer | None, project: str,
                            conventions: list[ProposedConvention]) -> None:
    """Makes a plan's proposed conventions active, skipping any whose title is already active. Only
    on behalf of a human: the approval of the plan. It never changes an existing convention."""
    active = {c["body"].get("title") for c in await store.list_documents(conn, project, type="convention",
                                                                         status="active", limit=500)}
    for c in conventions:
        if c.title not in active:
            await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                        layers=c.layers, body={"title": c.title, "rule": c.rule, "why": c.why})


async def _queue_tasks(
    conn: AsyncConnection, indexer: store.Indexer, plan: dict, body: PlanBody, *,
    after_plans: list[int], wave_id: int | None,
) -> list[int]:
    gate_doc = await store.latest_of_type(conn, plan["project"], "gate_config")
    hold_before_merge, after_merge = await store.review_flags(conn, plan["project"], plan["feature"])
    gates = [g.model_dump(mode="json") for g in body.gates]
    await apply_gates(conn, indexer, plan["project"], [g for g in gates if not g["with_task"]],
                      {"plan_id": plan["id"], "task_id": None})
    await apply_conventions(conn, indexer, plan["project"], body.conventions)
    task_ids: list[int] = []
    for seq, t in enumerate(body.tasks, start=1):
        task = {"title": t.title, "spec": t.spec, "acceptance": t.acceptance, "plan_id": plan["id"],
                "seq": seq, "depends_on": [task_ids[i - 1] for i in t.depends_on if 0 < i < seq],
                "hold_before_merge": hold_before_merge, "after_merge": after_merge}
        if after_plans:
            task["after_plans"] = after_plans
        if wave_id:
            task["wave_id"] = wave_id
        if adds := [g for g in gates if g["with_task"] == seq]:
            task["adds_gates"] = adds
        task_id = await store.create_document(conn, indexer, project=plan["project"], type="task",
                                              status="pending", feature=plan["feature"],
                                              layers=t.layers or plan["layers"], body=task)
        await store.link(conn, plan["id"], task_id, "has_task")
        task_ids.append(task_id)
    return task_ids


async def wave_of(conn: AsyncConnection, plan: dict) -> dict | None:
    """The live (draft or approved) wave a plan belongs to."""
    for w in await store.list_documents(conn, plan["project"], type="wave", limit=200):
        if w["status"] in ("draft", "approved") and any(f["plan_id"] == plan["id"] for f in w["body"]["features"]):
            return w
    return None


async def approve(conn: AsyncConnection, indexer: store.Indexer, plan_id: int) -> list[int]:
    """Human-only. Approves a plan on its own and queues its tasks in order."""
    async with conn.transaction():
        plan = await store.get_document(conn, plan_id)
        if plan and plan["type"] == "plan" and (wave := await wave_of(conn, plan)):
            raise rules.Forbidden(f"plan {plan_id} belongs to wave #{wave['id']}; approve the wave")
        plan = await rules.transition(conn, plan_id, "approved", "human")
        await mark_backlog(conn, plan, "doing")
        return await _queue_tasks(conn, indexer, plan, PlanBody.model_validate(plan["body"]),
                                  after_plans=[], wave_id=None)


async def draft_wave(
    conn: AsyncConnection, indexer: store.Indexer, project: str, body: WaveBody, wave_id: int | None = None,
) -> int:
    """Creates a draft wave over draft plans, or revises one that is still a draft."""
    async with conn.transaction():
        if wave_id is not None:
            doc = await store.get_document(conn, wave_id)
            if not doc or doc["type"] != "wave" or doc["project"] != project or doc["status"] != "draft":
                raise rules.Forbidden(f"wave {wave_id} is not a draft wave of {project}")
        if not body.features:
            raise rules.Forbidden("a wave needs at least one feature")
        for pos, f in enumerate(body.features, start=1):
            plan = await store.get_document(conn, f.plan_id)
            if not plan or plan["type"] != "plan" or plan["project"] != project or plan["status"] != "draft":
                raise rules.Forbidden(f"feature {pos}: plan {f.plan_id} is not a draft plan of {project}")
            other = await wave_of(conn, plan)
            if other and other["id"] != wave_id:
                raise rules.Forbidden(f"plan {f.plan_id} already belongs to wave #{other['id']}")
            if any(not 0 < d < pos for d in f.depends_on):
                raise rules.Forbidden(f"feature {pos}: depends_on may only name earlier features")
        data = body.model_dump(mode="json")
        if wave_id is None:
            return await store.create_document(conn, indexer, project=project, type="wave", body=data,
                                               status="draft")
        await store.add_version(conn, indexer, wave_id, data)
        return wave_id


async def approve_wave(conn: AsyncConnection, indexer: store.Indexer, wave_id: int) -> dict[int, list[int]]:
    """Human-only. Approves the wave and every plan in it. A plan waits for the plans of the features it
    depends on to be done, and is checked in preflight against the code before it plays."""
    async with conn.transaction():
        wave = await rules.transition(conn, wave_id, "approved", "human")
        body = WaveBody.model_validate(wave["body"])
        plan_ids = [f.plan_id for f in body.features]
        queued: dict[int, list[int]] = {}
        for f in body.features:
            plan = await rules.transition(conn, f.plan_id, "approved", "human")
            await mark_backlog(conn, plan, "doing")
            await store.link(conn, wave_id, f.plan_id, "has_plan")
            queued[f.plan_id] = await _queue_tasks(
                conn, indexer, plan, PlanBody.model_validate(plan["body"]),
                after_plans=[plan_ids[d - 1] for d in f.depends_on], wave_id=wave_id)
    return queued


def needs_preflight(task: dict, plan: dict) -> bool:
    """A wave plan that waited for other features is checked against the code before its first task."""
    return bool(task["body"].get("after_plans")) and "preflight" not in plan["body"]


async def preflight(conn: AsyncConnection, indexer: store.Indexer, plan_id: int, r: Preflight) -> str:
    """Runner. Records the preflight; a plan that needs revising is held until the human decides."""
    async with conn.transaction():
        plan = await store.get_document(conn, plan_id)
        if not plan or plan["type"] != "plan" or plan["status"] != "approved":
            raise rules.Forbidden(f"plan {plan_id} is not an approved plan")
        if r.verdict == "revise" and r.plan is None:
            raise rules.Forbidden("a revise verdict needs the revised plan")
        await store.add_version(conn, indexer, plan_id, {**plan["body"], "preflight": {
            "at": _now(), **r.model_dump(mode="json", exclude_none=True)}})
        if r.verdict == "revise":
            await rules.transition(conn, plan_id, "held", "runner")
            return "held"
    return "ready"


async def resolve_preflight(conn: AsyncConnection, indexer: store.Indexer, plan_id: int, accept: bool,
                            actor: rules.Actor = "human") -> None:
    """Accepts the revised plan (its tasks replace the unplayed old ones) or keeps the original. The human,
    or the runner carrying a triage verdict."""
    async with conn.transaction():
        plan = await rules.transition(conn, plan_id, "approved", actor)
        preflight = plan["body"].get("preflight", {})
        if not accept or not preflight.get("plan"):
            await store.add_version(conn, indexer, plan_id, {
                **plan["body"], "preflight": {**preflight, "verdict": "kept", "plan": None}})
            return
        old = [await store.get_document(conn, l["id"]) for l in await store.links_of(conn, plan_id)
               if l["kind"] == "has_task" and l["direction"] == "out"]
        if any(t["status"] not in ("pending", "abandoned") for t in old):
            raise rules.Forbidden("tasks of this plan already started; the revision cannot replace them")
        for t in old:
            if t["status"] == "pending":  # replaced by the revision, whoever accepted it
                await rules.transition(conn, t["id"], "abandoned", "human")
        original = PlanBody.model_validate(plan["body"]).model_dump(mode="json")
        revised = PlanBody.model_validate(preflight["plan"])
        # A revision changes the tasks, not what was decided: the backlog items and design stay with the plan.
        revised.backlog_items = revised.backlog_items or original.get("backlog_items", [])
        revised.design = revised.design or [DesignChoice.model_validate(d) for d in original.get("design", [])]
        await check_risks(conn, plan["project"], revised)  # a revision cannot drop the risk entries
        await store.add_version(conn, indexer, plan_id, {
            **revised.model_dump(mode="json"),
            "preflight": {**preflight, "verdict": "revised", "plan": None, "original": original}})
        first = old[0]["body"] if old else {}
        await _queue_tasks(conn, indexer, plan, revised,
                           after_plans=first.get("after_plans", []), wave_id=first.get("wave_id"))


async def finish_wave_if_complete(conn: AsyncConnection, plan_id: int) -> None:
    plan = await store.get_document(conn, plan_id)
    if not plan or plan["status"] not in ("done", "abandoned"):
        return
    if plan["status"] == "done":
        await mark_backlog(conn, plan, "done")
    for w in await store.list_documents(conn, plan["project"], type="wave", status="approved", limit=200):
        ids = [f["plan_id"] for f in w["body"]["features"]]
        statuses = [(await store.get_document(conn, i))["status"] for i in ids] if plan_id in ids else []
        if statuses and all(s in ("done", "abandoned") for s in statuses):
            await rules.transition(conn, w["id"], "done", "runner")


class Fix(BaseModel):
    title: str
    spec: str = Field(description="what is wrong, how to reproduce it on the running app, and what to change")
    acceptance: list[str] = Field(default=[], description="ideally: a test that reproduces the failure now passes")


class CheckRun(BaseModel):
    name: str
    passed: bool
    output: str = ""


class Untested(BaseModel):
    criterion: str = Field(max_length=500)
    why: str = Field(max_length=500, description="why the running app could not exercise it")


class SmokeTestResult(BaseModel):
    """The runner's try of a finished feature in a running environment."""

    passed: bool
    report: str = Field(description="what was exercised and what happened")
    checks: list[CheckRun] = []
    fixes: list[Fix] = Field(default=[], description="tasks that would make it pass, when it did not")
    untested: list[Untested] = Field(default=[], max_length=30, description="criteria the tester could not exercise: a note, never a failure")


def _rounds(plan: dict) -> list[dict]:
    """Smoke tests since the last human retry."""
    runs = plan["body"].get("smoke_tests", [])
    since = max((i for i, r in enumerate(runs) if r.get("retry")), default=-1)
    return [r for r in runs[since + 1:] if not r.get("retry")]


async def smoke_test_due(conn: AsyncConnection, project: str) -> dict | None:
    """The oldest approved plan whose tasks are all finished but whose feature has not passed a smoke_test."""
    for plan in reversed(await store.list_documents(conn, project, type="plan", status="approved", limit=200)):
        if plan["body"].get("kind") == "maintenance":
            continue
        tasks = [l for l in await store.links_of(conn, plan["id"]) if l["kind"] == "has_task" and l["direction"] == "out"]
        if tasks and all(t["status"] in ("done", "abandoned") for t in tasks) \
                and any(t["status"] == "done" for t in tasks) and await store.awaits_smoke_test(conn, plan):
            return plan
    return None


async def record_smoke_test(conn: AsyncConnection, indexer: store.Indexer, plan_id: int, r: SmokeTestResult) -> str:
    """Runner. A pass finishes the plan; a failure queues fix tasks in it, or blocks it once the fix rounds
    are spent (or there is nothing concrete to fix)."""
    async with conn.transaction():
        plan = await store.get_document(conn, plan_id)
        if not plan or plan["type"] != "plan" or plan["status"] != "approved":
            raise rules.Forbidden(f"plan {plan_id} is not an approved plan")
        runs = plan["body"].get("smoke_tests", []) + [{"at": _now(), **r.model_dump(mode="json")}]
        await store.add_version(conn, indexer, plan_id, {**plan["body"], "smoke_tests": runs})
        plan = await store.get_document(conn, plan_id)
        if r.passed:
            await store.finish_plan_if_complete(conn, plan_id)
            await finish_wave_if_complete(conn, plan_id)
            return "done"
        paths: list[str] = []
        for l in await store.links_of(conn, plan_id):
            if l["kind"] == "has_task" and l["direction"] == "out":
                t = await store.get_document(conn, l["id"])
                paths += risks.touched_paths(((t or {}).get("body", {}).get("runs") or [{}])[-1])
        await risks.record_escape(conn, indexer, plan["project"], f"Smoke test failed: {plan['body'].get('title')}",
                                  "smoke_test", list(dict.fromkeys(paths)), f"{plan_id}:{len(runs)}", feature=plan["feature"])
        doc = await store.latest_of_type(conn, plan["project"], "gate_config")
        max_fixes = GateConfig.from_yaml(doc["body"]["yaml"]).smoke_test.max_fixes if doc else 0
        if not r.fixes or len(_rounds(plan)) > max_fixes:
            await rules.transition(conn, plan_id, "blocked", "runner")
            return "blocked"
        old = [await store.get_document(conn, l["id"]) for l in await store.links_of(conn, plan_id)
               if l["kind"] == "has_task" and l["direction"] == "out"]
        last = max(old, key=lambda t: t["body"]["seq"])
        for i, fix in enumerate(r.fixes, start=1):
            task_id = await store.create_document(
                conn, indexer, project=plan["project"], type="task", status="pending", feature=plan["feature"],
                layers=last["layers"],
                body={"title": fix.title, "spec": fix.spec, "acceptance": fix.acceptance, "plan_id": plan_id,
                      "seq": last["body"]["seq"] + i, "depends_on": [], "hold_before_merge": last["body"].get("hold_before_merge", False),
                      "after_merge": last["body"].get("after_merge", False),
                      "source": "smoke_test"} | ({"wave_id": last["body"]["wave_id"]} if last["body"].get("wave_id") else {}))
            await store.link(conn, plan_id, task_id, "has_task")
    return "fixing"


async def retry_smoke_test(conn: AsyncConnection, indexer: store.Indexer, plan_id: int) -> None:
    """Human-only. A blocked plan gets one more smoke_test with fresh fix rounds."""
    async with conn.transaction():
        plan = await rules.transition(conn, plan_id, "approved", "human")
        runs = plan["body"].get("smoke_tests", []) + [{"at": _now(), "retry": True}]
        await store.add_version(conn, indexer, plan_id, {**plan["body"], "smoke_tests": runs})


async def accept_as_is(conn: AsyncConnection, plan_id: int) -> None:
    """Human-only. A blocked plan is done as it is; the features after it may play."""
    async with conn.transaction():
        await rules.transition(conn, plan_id, "done", "human")
        await finish_wave_if_complete(conn, plan_id)


def plan_summary(plan: dict) -> str:
    """What the human approves, written from the stored plan, never from the agent's words."""
    b = PlanBody.model_validate(plan["body"])
    lines = [f"Plan #{plan['id']} {b.title}" + (f" (feature {plan['feature']})" if plan["feature"] else ""),
             f"Goal: {b.goal}", f"{len(b.tasks)} tasks:"]
    lines += [f"  {i}. {t.title}" for i, t in enumerate(b.tasks, start=1)]
    if b.out_of_scope:
        lines.append("Out of scope: " + "; ".join(b.out_of_scope))
    if b.design:
        lines.append("Design: " + "; ".join(
            f"{d.topic}: {d.chosen} (over {', '.join(o.name for o in d.options if o.name != d.chosen)})"
            for d in b.design))
    if b.conventions:
        lines.append("Adds conventions: " + "; ".join(
            f"{c.title} ({', '.join(c.layers) or 'all layers'}): {c.rule}" for c in b.conventions))
    if b.gates:
        lines.append("Adds gates: " + "; ".join(
            f"{g.name} (`{g.run}`" + (f", once task {g.with_task} merges)" if g.with_task else ")") for g in b.gates))
    return "\n".join(lines)


def wave_summary(wave: dict, wave_plans: list[dict]) -> str:
    body = WaveBody.model_validate(wave["body"])
    lines = [f"Wave #{wave['id']} {body.title}", f"Goal: {body.goal}", "Features, in order:"]
    for i, (f, p) in enumerate(zip(body.features, wave_plans), start=1):
        pb = PlanBody.model_validate(p["body"])
        after = f" (after {', '.join(map(str, f.depends_on))})" if f.depends_on else ""
        gates = f"; adds gates {', '.join(g.name for g in pb.gates)}" if pb.gates else ""
        gates += f"; adds conventions {', '.join(c.title for c in pb.conventions)}" if pb.conventions else ""
        lines.append(f"  {i}. {pb.title}: {len(pb.tasks)} tasks{after}{gates}")
    if body.out_of_scope:
        lines.append("Out of scope: " + "; ".join(body.out_of_scope))
    return "\n".join(lines)


async def reject_decision(conn: AsyncConnection, indexer: store.Indexer, decision_id: int,
                          actor: rules.Actor = "human", acceptance: list[str] | None = None) -> dict:
    """The human, or the runner with a triage verdict. A rejected deviation is undone, not just
    remembered: a task to change it goes into the project's maintenance plan."""
    async with conn.transaction():
        was = await store.get_document(conn, decision_id)
        d = await rules.transition(conn, decision_id, "rejected", actor)
        if was and was["status"] == "accepted":
            await risks.record_escape(conn, indexer, d["project"], f"Decision reversed: {d['body'].get('title')}",
                                      "decision_reversed", [], str(decision_id), feature=d["feature"])
        handoffs = [l["id"] for l in await store.links_of(conn, decision_id) if l["kind"] == "records"]
        b = d["body"]
        last = (b.get("triage_history") or [{}])[-1]
        who = f"The triage ({last.get('backend')})" if actor == "runner" and last.get("backend") else "The human"
        chosen = [a for a in acceptance or [] if a.strip()]
        original = chosen or await _original_acceptance(conn, last, handoffs)
        ref = f"Decision #{decision_id}" + (f", recorded by handoff #{handoffs[0]}." if handoffs else ".")
        spec = (f"{who} rejected this choice, made in an earlier session: {b.get('title')}.\n\n"
                f"What was done and why: {b.get('decision', '')}\n\n")
        if original:
            spec += (("Make the code meet the acceptance below, chosen by the human as what should hold instead of "
                      "this choice, following the plan and the conventions that apply.\n\nChosen acceptance:\n")
                     if chosen else
                     ("Make the code meet the original acceptance below without this choice, following the plan "
                      "and the conventions that apply.\n\nOriginal acceptance:\n"))
            spec += "\n".join(f"- {a}" for a in original) + f"\n\n{ref}"
        else:
            spec += f"Change the code so it no longer does this, following the plan and the conventions that apply. {ref}"
        return await store.enqueue_task(conn, indexer, d["project"], title=f"Undo: {b.get('title')}", spec=spec,
                                        feature=d["feature"], layers=d["layers"], source=f"decision:{decision_id}",
                                        acceptance=[*original, "the feature's gate passes"] if original else [])


async def _original_acceptance(conn: AsyncConnection, last_triage: dict, handoffs: list[int]) -> list[str]:
    """What the task that made the choice asked for: from the state the triage was shown, else from the
    task the recording handoff reports on. Empty when neither is found."""
    state = last_triage.get("state")
    items = ((state.get("task") or {}).get("acceptance") if isinstance(state, dict) else None) or []
    if not items:
        for h in handoffs:
            for t in await store.links_of(conn, h):
                if t["kind"] == "reports" and t["direction"] == "out" and t["type"] == "task":
                    task = await store.get_document(conn, t["id"])
                    items = ((task or {}).get("body") or {}).get("acceptance") or []
                    if items:
                        break
            if items:
                break
    return [str(a) for a in items]


async def undo_of_human_reject(conn: AsyncConnection, task: dict | None) -> int | None:
    """Y when the task undoes decision Y (`source` is `decision:Y`) and the human rejected Y: no verdict
    of the runner's triage stands last on it. A reject by the triage returns None; it is judged again."""
    source = str(((task or {}).get("body") or {}).get("source", ""))
    if not source.startswith("decision:"):
        return None
    try:
        y = int(source.split(":", 1)[1])
    except ValueError:
        return None
    d = await store.get_document(conn, y)
    if not d or d["type"] != "decision" or d["status"] != "rejected":
        return None
    last = (d["body"].get("triage_history") or [None])[-1]
    return None if last and last.get("verdict") == "reject" else y


async def accept_human_undo(conn: AsyncConnection, indexer: store.Indexer | None, handoff_id: int, rejected: int) -> None:
    """The handoff of the undo of a decision the human rejected: what it records is the human's choice.
    Each decision gets the mark; a proposed deviation is accepted by the runner. Safe to repeat."""
    async with conn.transaction():
        for link in await store.links_of(conn, handoff_id):
            if link["kind"] != "records" or link["direction"] != "out":
                continue
            d = await store.get_document(conn, link["id"])
            if not d or d["type"] != "decision" or d["body"].get("undo_of_human_reject") == rejected:
                continue
            await store.add_version(conn, indexer, d["id"], {**d["body"], "undo_of_human_reject": rejected})
            if d["status"] == "proposed" and d["body"].get("deviation"):
                await rules.transition(conn, d["id"], "accepted", "runner")


def loose_ends(run: dict | None) -> list[str]:
    """What a merged run left open: reviewer findings of medium severity (high ones never merge).
    They do not block; they wait for the human's review instead of vanishing."""
    run = run or {}
    review = (run.get("reviews") or [run.get("review") or {}])[-1]
    return [f"review, {f['severity']} {f.get('kind', '')}: " + " ".join(str(f.get("issue", "")).split())
            for f in review.get("findings", []) if f.get("severity") in ("medium", "high")]


def unverified(items: list[dict]) -> list[str]:
    """Plan items a handoff reports as not fully done: partial or skipped."""
    return [f"handoff, {i['status']}: {i['item']}" + (f" ({i['note']})" if i.get("note") else "")
            for i in items if i.get("status") in ("partial", "skipped")]


def with_loose_ends(body: dict, ends: list[str]) -> dict:
    """The task body with these loose ends added to its after-merge review, opened when needed."""
    if not ends:
        return body
    review = dict(body.get("after_merge_review") or {})
    if review.get("status") != "pending":
        review = {"status": "pending"}
    seen = review.get("loose_ends", [])
    return {**body, "after_merge_review": {**review, "loose_ends": seen + [e for e in ends if e not in seen]}}


async def note_handoff(conn: AsyncConnection, indexer: store.Indexer | None, task_id: int, items: list[dict]) -> None:
    """A handoff arrives after the merge: its unverified items join the task's after_merge review."""
    task = await store.get_document(conn, task_id)
    ends = unverified(items)
    if task and task["type"] == "task" and task["status"] == "done" and ends:
        await store.add_version(conn, indexer, task_id, with_loose_ends(task["body"], ends))


async def after_merge_reviewed(conn: AsyncConnection, indexer: store.Indexer, task_id: int) -> dict:
    """Human-only. The merged work of a review-after-merge feature was reviewed and is fine."""
    async with conn.transaction():
        task = await _after_merge_task(conn, task_id)
        await store.add_version(conn, indexer, task_id, {**task["body"], "after_merge_review": {"status": "reviewed", "at": _now()}})
    return {"status": "reviewed"}


async def after_merge_fix(conn: AsyncConnection, indexer: store.Indexer, task_id: int, reason: str,
                          acceptance: list[str] | None = None) -> dict:
    """Human-only. Review forward: what needs fixing in merged work becomes a new task, never a block.
    The acceptance of the fix task is the chosen option's, when there is one."""
    reason = reason.strip()
    if not reason:
        raise rules.Forbidden("say what needs fixing: it becomes the fix task's instruction")
    async with conn.transaction():
        task = await _after_merge_task(conn, task_id)
        b = task["body"]
        commit = ((b.get("runs") or [{}])[-1]).get("merged_sha", "")
        spec = (f"In review after merge, the human asked for a fix to task #{task_id} ({b['title']})"
                + (f", merged as {commit[:10]}" if commit else "") + f":\n\n{reason}\n\n"
                f"The original task, for context: {b.get('spec', '')}")
        fix = await store.enqueue_task(conn, indexer, task["project"], title=f"Fix: {b['title']}", spec=spec,
                                       feature=task["feature"], layers=task["layers"], source=f"after_merge:{task_id}",
                                       acceptance=acceptance or [])
        await store.add_version(conn, indexer, task_id, {**b, "after_merge_review": {
            "status": "fix", "at": _now(), "reason": reason, "fix_task_id": fix["task_id"]}})
        await risks.record_escape(conn, indexer, task["project"], f"Fix: {b['title']}", "after_merge_fix",
                                  risks.touched_paths((b.get("runs") or [{}])[-1]), str(task_id), feature=task["feature"])
    return {"status": "fix", **fix}


async def _after_merge_task(conn: AsyncConnection, task_id: int) -> dict:
    task = await store.get_document(conn, task_id)
    if not task or task["type"] != "task" or (task["body"].get("after_merge_review") or {}).get("status") != "pending":
        raise rules.Forbidden(f"task {task_id} has no after-merge review waiting")
    return task
