"""One process: the MCP server for agents, an HTTP API for hooks and runners, and the web UI."""

import argparse
import asyncio
import logging
import base64
from datetime import UTC, datetime
import gzip
from dataclasses import asdict
from typing import Annotated, Literal

from pathlib import Path

import psycopg
import uvicorn
from mcp.server.elicitation import AcceptedElicitation
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import api, backlog, cards, evaluation, history, i18n, imports, insights, plans, risks, rules, services, settings_proposal, store, summary, web
from .chunking import DEFAULT_STRATEGY, STRATEGIES
from .handoff import Handoff
from .migrate import migrate

mcp = MCPServer(
    name="autonome-context",
    instructions=(
        "Memory of a software project, built from handoffs of past AI sessions, plans and decisions. "
        "Search it before planning or changing a feature to find earlier decisions, deviations and friction."
    ),
)


async def _put_handoff(h: Handoff, raw_transcript: str | None, task_id: int | None = None) -> int:
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        return await store.put_handoff(conn, indexer, h, raw_transcript, task_id)


@mcp.tool()
async def handoff_put(handoff: Handoff) -> dict:
    """Store the handoff of a finished unit of work and index it for search."""
    return {"document_id": await _put_handoff(handoff, None)}


@mcp.tool()
async def search(
    query: Annotated[str, Field(description="Natural language or exact terms, e.g. class names")],
    project: Annotated[str, Field(description="Project slug")],
    feature: str | None = None,
    layer: str | None = None,
    type: Annotated[str | None, Field(description="plan, task, handoff, decision, convention, ...")] = None,
    mode: Annotated[Literal["hybrid", "vector", "fts"], Field(
        description="vector (default) finds paraphrases and Portuguese questions over English text; fts for exact names")] = "vector",
    k: int = 8,
) -> list[dict]:
    """Search the project's memory. Returns the best chunk of each matching document."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        hits = await store.search(
            conn, query, project, STRATEGIES[DEFAULT_STRATEGY], indexer.embedder,
            feature=feature, layer=layer, doc_type=type, mode=mode, k=k,
        )
    return [asdict(h) for h in hits]


@mcp.tool()
async def gate_config_get(project: Annotated[str, Field(description="Project slug")]) -> dict:
    """The project's current gate configuration: which gates run, in which order, retries and budget."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        return await api.gate_config_body(conn, project)


@mcp.tool()
async def settings_propose(
    project: Annotated[str, Field(description="Project slug")],
    yaml: Annotated[str, Field(description="The proposed gate config, as YAML (at most 64 KB)")],
    note: Annotated[str, Field(description="Why these settings, for the human reviewing them (at most 500 characters)")] = "",
) -> dict:
    """Propose the project's settings. The proposal is kept apart from the gate config: only the human
    turns it into a version, reviewing it in the Settings. A new proposal replaces the previous one."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        result = await settings_proposal.propose(conn, project, yaml, note)
    if "error" in result:
        return result
    return {"ok": True, "review_at": f"{services.settings.public_url}/ui/p/{project}/settings/proposal"}


@mcp.tool()
async def features_get(project: Annotated[str, Field(description="Project slug")]) -> list[dict]:
    """The project's feature catalog: slug, description, code paths and last_activity of each feature.
    A feature is a stable capability of the product, not the change being made. Read it before
    planning and pick the feature whose paths fit the work (the most specific wins)."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        return await store.catalog_with_activity(conn, project)


@mcp.tool()
async def feature_add(
    project: Annotated[str, Field(description="Project slug")],
    slug: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,40}$", description="kebab-case slug of the feature")],
    description: Annotated[str, Field(
        min_length=1, max_length=300, pattern=r"^[^\x00-\x1f\x7f]+$",
        description="what the feature is, as a stable capability of the product (1 to 300 characters)")],
    paths: Annotated[list[str], Field(max_length=30, description="code path globs of the feature")] = [],
) -> dict:
    """Add a feature to the project's catalog, the same way a plan does. A known slug is returned as it
    is; one too similar to an existing feature is not created: `similar_to` names that one."""
    if any(not p or len(p) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in paths):
        return {"error": "paths must be non-empty globs of at most 200 characters, without control characters"}
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            r = await store.resolve_feature(conn, indexer.embedder, project, slug, description, paths)
        except rules.Forbidden as e:
            return {"error": str(e)}
    if r["similar_to"]:
        return {"error": "similar", "similar_to": r["similar_to"]}
    return {"slug": r["slug"]}


@mcp.tool()
async def plan_draft(
    project: str,
    plan: plans.PlanBody,
    feature: Annotated[str | None, Field(description="kebab-case slug of a feature from features_get, or a new one")] = None,
    layers: list[str] = [],
    plan_id: Annotated[int | None, Field(description="revise this draft instead of creating a new one")] = None,
    feature_description: Annotated[str | None, Field(
        description="what the new feature is, as a stable capability of the product; required when `feature` is not in the catalog")] = None,
    feature_paths: Annotated[list[str], Field(description="code paths of the new feature")] = [],
) -> dict:
    """Save a draft plan for the human to approve in the UI. Agents cannot approve plans. Put the gates
    the plan needs and the gate config lacks in `plan.gates`: approving the plan adds them. The feature
    is a stable capability of the product, not the change: use one from features_get; a new one needs
    `feature_description` and is refused when it is similar to an existing one."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            doc_id = await plans.draft(conn, indexer, project, feature, layers, plan, plan_id,
                                       feature_description, feature_paths)
        except rules.Forbidden as e:
            return {"error": str(e)}
    return {"plan_id": doc_id, "status": "draft",
            "approve_at": f"{services.settings.public_url}/ui/p/{project}/documents/{doc_id}"}


@mcp.tool()
async def wave_draft(
    project: str,
    wave: plans.WaveBody,
    wave_id: Annotated[int | None, Field(description="revise this draft instead of creating a new one")] = None,
) -> dict:
    """Group draft plans of several features into a wave the human approves at once in the UI. Each
    feature's plan is drafted first with plan_draft. Approved waves play in order; a feature that
    depends on others is checked against the code (preflight) before it plays."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            doc_id = await plans.draft_wave(conn, indexer, project, wave, wave_id)
        except rules.Forbidden as e:
            return {"error": str(e)}
    return {"wave_id": doc_id, "status": "draft",
            "approve_at": f"{services.settings.public_url}/ui/p/{project}/documents/{doc_id}"}


class _Approval(BaseModel):
    approve: bool = Field(default=True, title="Approve", description="Leave checked and accept to approve")


async def _ask_human(ctx: Context, question: str, link: str) -> str:
    """Asks the person in the session, through MCP elicitation: the client shows it to them and the
    agent never sees or answers it. Returns approved, declined, or unavailable."""
    try:
        result = await ctx.elicit(f"{question}\n\nOr decide in the UI: {link}", _Approval)
    except Exception:  # the client cannot ask (a headless run session, an old client)
        return "unavailable"
    return "approved" if isinstance(result, AcceptedElicitation) and result.data.approve else "declined"


async def _approve(ctx: Context, project: str, doc_id: int, kind: str) -> dict:
    link = f"{services.settings.public_url}/ui/p/{project}/documents/{doc_id}"
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        doc = await store.get_document(conn, doc_id)
        if not doc or doc["type"] != kind or doc["project"] != project:
            return {"error": f"{kind} {doc_id} does not exist in {project}"}
        if doc["status"] != "draft":
            return {"error": f"{kind} {doc_id} is {doc['status']}, not a draft"}
        if kind == "plan" and (wave := await plans.wave_of(conn, doc)):
            return {"error": f"plan {doc_id} belongs to wave #{wave['id']}; ask with wave_approve"}
        if kind == "plan":
            summary = plans.plan_summary(doc)
        else:
            summary = plans.wave_summary(doc, [await store.get_document(conn, f["plan_id"]) for f in doc["body"]["features"]])
    answer = await _ask_human(ctx, f"Approve this {kind}? Its tasks start running when the runner runs.\n\n{summary}", link)
    if answer != "approved":
        return {"status": "draft", "human": answer, "approve_at": link,
                "note": "Nothing was approved. The draft waits; the human can approve it in the UI."}
    async with pool.connection() as conn:
        try:
            if kind == "plan":
                await plans.approve(conn, indexer, doc_id)
            else:
                await plans.approve_wave(conn, indexer, doc_id)
        except rules.Forbidden as e:
            return {"error": str(e)}
    return {"status": "approved", "human": "approved", "url": link}


@mcp.tool()
async def plan_approve(project: str, plan_id: int, ctx: Context) -> dict:
    """Ask the human, right in their session, to approve a draft plan. The question and a summary of
    the stored plan go to the person through their client (MCP elicitation); the agent cannot answer
    it. If they decline, or the client cannot ask, the plan stays a draft for the UI."""
    return await _approve(ctx, project, plan_id, "plan")


@mcp.tool()
async def wave_approve(project: str, wave_id: int, ctx: Context) -> dict:
    """Ask the human, right in their session, to approve a draft wave and every plan in it, the same
    way as plan_approve."""
    return await _approve(ctx, project, wave_id, "wave")


@mcp.tool()
async def queue_pause(
    project: str,
    reason: Annotated[str, Field(max_length=500, pattern=api._NO_CONTROL,
                                 description="why the queue is paused, shown to the human")] = "",
) -> dict:
    """Pause the project's queue: the runner takes no new task and stops the one in progress, keeping its
    session and worktree. Anyone may pause; only the human resumes (queue_resume or the UI)."""
    reason = reason.strip()
    pool, _ = await services.get()
    async with pool.connection() as conn:
        paused = await store.pause_project(conn, project, "agent:mcp", reason or None)
    if paused is None:
        return {"error": f"project {project!r} does not exist"}
    return {"paused": api.jsonable(paused), "resume_at": f"{services.settings.public_url}/ui/p/{project}/queue"}


@mcp.tool()
async def queue_resume(project: str, ctx: Context) -> dict:
    """Ask the human, right in their session, to resume the project's paused queue. The question goes to
    the person through their client (MCP elicitation); the agent cannot answer it. If they decline, or
    the client cannot ask, the queue stays paused for the UI."""
    link = f"{services.settings.public_url}/ui/p/{project}/queue"
    pool, _ = await services.get()
    async with pool.connection() as conn:
        paused = await store.project_pause(conn, project)
        exists = paused is not None or await store.project_exists(conn, project)
    if not exists:
        return {"error": f"project {project!r} does not exist"}
    if paused is None:
        return {"status": "running", "note": "the queue is not paused"}
    why = f" ({paused['reason']})" if paused["reason"] else ""
    answer = await _ask_human(ctx, f"Resume the queue of {project}? It was paused by {paused['by']}{why}. "
                                   "Paused tasks go back to pending and continue in the same session.", link)
    if answer != "approved":
        return {"status": "paused", "human": answer, "resume_at": link,
                "note": "Nothing changed. The queue stays paused; the human can resume it in the UI."}
    async with pool.connection() as conn:
        task_ids = await store.resume_project(conn, project)
    return {"status": "running", "human": "approved", "resumed_tasks": task_ids}


def _cut(text, n: int = 1500) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n] + "…"


async def _detail(conn, kind: str, doc: dict, lang: str = i18n.DEFAULT) -> str:
    """What the human needs to decide an item, read from the stored document."""
    def T(key: str, **kw) -> str:
        return i18n.t(key, lang, **kw)

    b = doc["body"]
    last = (b.get("runs") or [{}])[-1]
    spec = T("mcp.spec", text=_cut(b.get("spec"), 600))
    if kind == "paused":
        return "\n".join(filter(None, [T("mcp.paused"), spec, T("mcp.worktree", text=last.get("worktree", ""))]))
    if kind == "in_pr":
        return f"{T('mcp.in_pr', url=store.task_pr(doc)[0] or '')}\n{spec}"
    if kind == "blocked":
        return "\n".join(filter(None, [T("mcp.plan", id=b.get("plan_id")) if b.get("plan_id") else "",
                                         spec, T("mcp.branch", text=last.get("branch", "")),
                                         T("mcp.why_stopped", text=_cut(last.get("reason"))) if last.get("reason") else ""]))
    if kind == "held":
        r = b.get("preflight") or {}
        revised = r.get("plan") or {}
        return "\n".join(filter(None, [
            T("mcp.preflight_notes", text=_cut(r.get("notes"))),
            T("mcp.revision", titles="; ".join(t.get("title", "") for t in revised.get("tasks", [])))
            if revised else T("mcp.no_revision"),
            web.revision_triage_line(r.get("triage"), lang)]))
    if kind == "smoke_test":
        runs = [r for r in b.get("smoke_tests", []) if r.get("report")]
        return T("mcp.smoke", text=_cut(runs[-1]["report"])) if runs else T("mcp.no_smoke")
    if kind == "plans":
        if doc["type"] == "wave":
            return plans.wave_summary(doc, [await store.get_document(conn, f["plan_id"]) for f in b["features"]])
        return plans.plan_summary(doc)
    if kind == "after_merge":
        ends = (b.get("after_merge_review") or {}).get("loose_ends") or []
        touched = (b.get("after_merge_review") or {}).get("risks") or []
        sha = str(last.get("merged_sha", ""))[:10]
        gates = await store.last_gate_results(conn, doc["id"])
        return "\n".join(filter(None, [
            T("mcp.after_merge_risk", risks=", ".join(r["title"] for r in touched)) if touched
            else T("mcp.after_merge", feature=doc["feature"]),
            T("mcp.merged_as", sha=sha) if sha else "",
            T("mcp.gates_last", gates=", ".join(
                f"{g['gate']} {T('mcp.gate_passed' if g['passed'] else 'mcp.gate_failed')}" for g in gates)) if gates else "",
            T("mcp.left_open") + "\n" + "\n".join(f"- {_cut(e, 400)}" for e in ends) if ends else "",
            T("mcp.spec", text=_cut(b.get("spec"), 800))]))
    if kind == "decision":
        answers = (b.get("triage") or {}).get("answers") or {}
        return "\n".join(filter(None, [
            T("mcp.conflict")
            + (T("mcp.flags", flags=", ".join(f"{q}={a}" for q, a in answers.items())) if answers else "")
            if b.get("triage_conflict") else "",
            T("mcp.exhausted") if b.get("triage_exhausted") and not b.get("triage_conflict") else "",
            T("mcp.decision", text=_cut(b.get("decision"))), T("mcp.context", text=_cut(b.get("context"), 600)),
            T("mcp.consequences", text=_cut(b.get("consequences"), 600))]))
    return (f"{T('mcp.rule', text=_cut(b.get('rule')))}\n{T('mcp.why', text=_cut(b.get('why'), 600))}\n"
            + T("mcp.layers", text=", ".join(doc["layers"] or []) or T("mcp.all_layers")))


async def _choices(conn, kind: str, doc: dict, lang: str = i18n.DEFAULT) -> list[dict]:
    if kind == "after_merge":
        return [{"action": "reviewed", "label": i18n.t("mcp.review.reviewed", lang),
                 "effect": i18n.t("mcp.review.reviewed_effect", lang)},
                {"action": "fix", "label": i18n.t("mcp.review.fix", lang), "effect": i18n.t("mcp.review.fix_effect", lang)}]
    in_wave = await plans.wave_of(conn, doc) if doc["type"] == "plan" else None
    return [{"action": a["to"], "label": a["label"], "effect": a["effect"]} for a in web.actions(doc, in_wave, lang)]


@mcp.tool()
async def approvals_list(project: str) -> list[dict]:
    """What waits on the human, most blocking first, with what each needs to be decided and the actions
    available. `blocks` is true for what holds up the queue; the rest is reviewed when they like.
    Bring each item to the person, discuss it, and resolve it with approval_resolve."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        out, lang = [], i18n.lang_of(await web._gate_config(conn, project))
        for i in await web._queue(conn, project):
            d = i["doc"]
            item = {"id": d["id"], "kind": i["kind"], "type": d["type"], "status": d["status"],
                    "title": d["body"].get("title") or _cut(d["body"].get("summary"), 80),
                    "feature": d["feature"], "blocks": i["kind"] in web.BLOCKING,
                    "detail": await _detail(conn, i["kind"], d, lang), "actions": await _choices(conn, i["kind"], d, lang),
                    "url": f"{services.settings.public_url}/ui/p/{project}/documents/{d['id']}"}
            if d["type"] == "decision" and d["status"] == "proposed":
                item["options"] = cards.reject_options(d)
            elif i["kind"] == "after_merge":
                item["options"] = cards.fix_options(d)
            out.append(item)
    return out


@mcp.tool()
async def approval_resolve(
    project: str,
    doc_id: int,
    action: Annotated[str, Field(description="one of the item's actions from approvals_list")],
    ctx: Context,
    reason: Annotated[str, Field(description="for an after-merge review fix: what to fix; it becomes the fix task's spec")] = "",
    note: Annotated[str, Field(description="why you recommend it, shown to the human as your words")] = "",
    option: Annotated[str, Field(description="rejecting a decision or asking for a fix: the id of one of its `options` from "
                                             "approvals_list (what should hold, or what the fix proves); with 'other', "
                                             "`reason` is the text")] = "",
) -> dict:
    """Resolve one waiting item, only with the human's yes: the item and the chosen action go to the
    person through their client (MCP elicitation), and the agent cannot answer it. Discuss it with
    them first; declined or unavailable leaves it waiting for the UI."""
    pool, indexer = await services.get()
    link = f"{services.settings.public_url}/ui/p/{project}/documents/{doc_id}"
    async with pool.connection() as conn:
        doc = await store.get_document(conn, doc_id)
        if not doc or doc["project"] != project:
            return {"error": f"#{doc_id} does not exist in {project}"}
        item = next((i for i in await web._queue(conn, project) if i["doc"]["id"] == doc_id), None)
        if not item:
            return {"error": f"#{doc_id} is {doc['status']} and waits on nobody"}
        lang = i18n.lang_of(await web._gate_config(conn, project))
        choice = next((c for c in await _choices(conn, item["kind"], doc, lang) if c["action"] == action), None)
        if not choice:
            return {"error": f"{action!r} is not an action for #{doc_id}; use one from approvals_list"}
        if option and doc["type"] == "decision" and action == "rejected":
            try:
                cards.chosen_acceptance(doc, option, reason)
            except cards.BadOption as e:
                return {"error": str(e)}
        fix_chosen = None
        if action == "fix":
            try:
                fix_chosen = cards.fix_request(doc, option, reason, lang=lang)
            except cards.BadOption as e:
                return {"error": str(e)}
            if not fix_chosen and not reason.strip():
                return {"error": i18n.t("card.fix_need_reason", lang)}
            reason = fix_chosen[0] if fix_chosen else reason
        title = doc["body"].get("title") or doc["type"]
        question = (f"{web.question(doc, lang) or i18n.t('mcp.resolve_default', lang)}\n\n"
                    f"#{doc_id} {title} ({doc['type']}, {doc['status']})\n\n"
                    + i18n.t("mcp.action", lang, label=choice["label"], effect=choice["effect"])
                    + (f"\n\n{i18n.t('mcp.fix_to_queue', lang, reason=reason)}" if reason else "")
                    + (f"\n\n{i18n.t('mcp.agent_reasoning', lang, note=note)}" if note else ""))
    answer = await _ask_human(ctx, question, link)
    if answer != "approved":
        return {"status": doc["status"], "human": answer, "url": link,
                "note": "Nothing changed. The item waits; the human can decide it in the UI."}
    async with pool.connection() as conn:
        try:
            if action == "reviewed":
                await plans.after_merge_reviewed(conn, indexer, doc_id)
                return {"status": "reviewed", "human": "approved", "url": link}
            if action == "fix":
                fix = await plans.after_merge_fix(conn, indexer, doc_id, reason, fix_chosen[1] if fix_chosen else None,
                                                  risk_ids=cards.fix_risk_ids(doc, option))
                return {"status": "fix queued", "fix_task_id": fix["task_id"], "human": "approved", "url": link}
            return {"status": await web.decide(conn, indexer, doc, action, option, reason), "human": "approved", "url": link}
        except rules.Forbidden as e:
            return {"error": str(e)}


@mcp.tool()
async def history_get(
    project: str,
    subject: Annotated[str, Field(description="What is being planned, in plain words")],
    feature: Annotated[str | None, Field(description="The feature slug, if known")] = None,
) -> dict:
    """What went off plan before on the same subject (the feature and the closest related ones): plan
    items changed or skipped, deviations, decisions taken against the plan and how the human judged them,
    preflight revisions, reviewer blocks, fixes from smoke tests, after-merge reviews and rejected decisions, blocked
    tasks and friction. Read it before planning, and turn each pattern into acceptance, out of scope, a
    convention or a question."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        return api.jsonable(await history.build(conn, project, subject, indexer.embedder, feature))


@mcp.tool()
async def backlog_list(project: str, wave: Annotated[int | None, Field(description="only this wave")] = None) -> list[dict]:
    """The backlog by wave (the roadmap's waves): each wave's title and status, and its items with id,
    title, status (backlog, next, doing, done), note and prd."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        return api.jsonable(await backlog.list_backlog(conn, project, wave))


@mcp.tool()
async def backlog_item_update(
    project: str,
    item_id: Annotated[str, Field(description="the item's id, e.g. w1-ci")],
    status: Annotated[str | None, Field(description="backlog, next, doing or done")] = None,
    title: str | None = None,
    note: str | None = None,
    prd: bool | str | None = None,
    wave: Annotated[int | None, Field(description="move the item to this wave")] = None,
) -> dict:
    """Change a backlog item, or move it to another wave. Use it to record what a planning conversation
    decided (an item moved, left out, its note). Every change is kept with who and when."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            return api.jsonable(await backlog.update_item(conn, indexer, project, item_id, by="agent:mcp", wave=wave,
                                                          status=status, title=title, note=note, prd=prd))
        except rules.Forbidden as e:
            return {"error": str(e)}


@mcp.tool()
async def backlog_item_add(project: str, wave: int, item_id: str, title: str, status: str = "backlog",
                           note: str | None = None, prd: bool | str | None = None) -> dict:
    """Add an item to a wave of the backlog. Ids are unique in the project (e.g. w2-audit)."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            return api.jsonable(await backlog.add_item(conn, indexer, project, wave, item_id, title, by="agent:mcp",
                                                       status=status, note=note, prd=prd))
        except rules.Forbidden as e:
            return {"error": str(e)}


@mcp.tool()
async def backlog_item_remove(project: str, item_id: str,
                              reason: Annotated[str, Field(description="why it leaves the backlog")] = "") -> dict:
    """Take an item out of the backlog. Its earlier versions and the reason are kept."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            return api.jsonable(await backlog.remove_item(conn, indexer, project, item_id, by="agent:mcp", reason=reason))
        except rules.Forbidden as e:
            return {"error": str(e)}


@mcp.tool()
async def plan_get(plan_id: int) -> dict:
    """A plan with its status and the status of its tasks."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        doc = await store.get_document(conn, plan_id)
        if not doc or doc["type"] != "plan":
            return {"error": f"plan {plan_id} not found"}
        tasks = [l for l in await store.links_of(conn, plan_id) if l["kind"] == "has_task"]
    return api.jsonable({**doc, "body": plan_for_reading(doc["body"]), "tasks": tasks})


def plan_for_reading(body: dict) -> dict:
    """The plan as an agent reads it: without the copy of the plan from before a preflight revision
    (`preflight.original`, ~10k characters; the UI and the triage read it from the store). Every turn
    after the call re-reads what it returned."""
    out = dict(body)
    if isinstance(out.get("preflight"), dict):
        out["preflight"] = {k: v for k, v in out["preflight"].items() if k != "original"}
    return out


@mcp.tool()
async def plan_list(project: str, status: str | None = None) -> list[dict]:
    """Plans of a project, newest first: id, title, status, feature."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        docs = await store.list_documents(conn, project, type="plan", status=status, limit=50)
    return [{"id": d["id"], "title": d["body"].get("title"), "status": d["status"], "feature": d["feature"]}
            for d in docs]


@mcp.tool()
async def conventions_get(
    project: str,
    layers: Annotated[list[str] | None, Field(description="only conventions for these layers; omit for all")] = None,
) -> list[dict]:
    """The project's conventions (code style, testing, patterns...). Read-only: humans edit them in the UI."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        docs = await store.conventions_for(conn, project, layers)
    return [{"id": d["id"], "title": d["body"].get("title"), "layers": d["layers"], "rule": d["body"].get("rule")}
            for d in docs]


@mcp.tool()
async def decision_propose(project: str, title: str, decision: str, context: str = "",
                           consequences: str = "", feature: str | None = None, layers: list[str] = []) -> dict:
    """Propose an architectural or product decision. A human accepts or rejects it in the UI."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        async with conn.transaction():
            feature = await store.feature_for(conn, indexer, project, feature)
            doc_id = await store.create_document(
                conn, indexer, project=project, type="decision", status="proposed", feature=feature, layers=layers,
                body={"title": title, "context": context, "decision": decision, "consequences": consequences})
    return {"decision_id": doc_id, "status": "proposed"}


@mcp.tool()
async def insights_get(project: str, since: str | None = None) -> dict:
    """How the process is going: adherence by feature and layer, plan items skipped or changed, gate
    failure rates, failures that repeat across sessions, retries, blocked tasks, and friction grouped
    by meaning. The retro loop reads this. It covers what came after `since` (ISO date; default: the
    start of the last finished wave); each list keeps its first 20 items and `totals` has the full counts."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        return api.jsonable(await insights.build(conn, project, indexer.embedder, since=since))


@mcp.tool()
async def summary_get(project: str,
                      wave_id: Annotated[int | None, Field(description="the wave to summarize; omit to use `since`")] = None,
                      since: Annotated[str | None, Field(description="ISO date; used when no wave_id is given")] = None) -> dict:
    """What a wave (or the period since a date) left in product words: `ready`, `decided` (by risk),
    `undone`, `escaped` and `needs_you`, plus `text` (the wave's written paragraph) when it has one."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        try:
            built = await summary.build(conn, project, wave_id=wave_id, since=since)
        except ValueError as e:
            return {"error": str(e)}
        if wave_id is not None:
            wave = await store.get_document(conn, wave_id)
            if wave["body"].get("summary_text"):
                built["text"] = wave["body"]["summary_text"]
    return api.jsonable(built)


@mcp.tool()
async def convention_propose(project: str, title: str, rule: str, why: str, layers: list[str] = [],
                             replaces: Annotated[int | None, Field(description="id of the convention it would replace")] = None,
                             evidence: Annotated[list[int], Field(description="ids of the documents that justify it: tasks, handoffs, plans")] = []) -> dict:
    """Suggest a new or changed convention. It stays proposed until a human activates it in the UI."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        async with conn.transaction():
            doc_id = await store.create_document(
                conn, indexer, project=project, type="convention", status="proposed", layers=layers,
                body={"title": title, "rule": rule, "why": why, "replaces": replaces, "evidence": evidence})
            for e in evidence:
                found = await store.get_document(conn, e)
                if found and found["project"] == project:
                    await store.link(conn, doc_id, e, "evidence")
    return {"convention_id": doc_id, "status": "proposed"}


@mcp.tool()
async def risks_get(project: str) -> list[dict]:
    """The project's active risks: where, what can go wrong, the features and paths they cover, the level
    (`decides` or `shows`) and how they are protected. Read-only: the human adopts them in the UI."""
    pool, _ = await services.get()
    async with pool.connection() as conn:
        docs = await store.list_documents(conn, project, type="risk", status="active", limit=500)
    return [{"id": d["id"], **d["body"]} for d in docs]


@mcp.tool()
async def escape_report(
    project: str,
    title: Annotated[str, Field(description="what got past, in product language (a bug the human brought to the plan)")],
    paths: Annotated[list[str], Field(description="paths of the code involved; they match the risks")] = [],
    risk_id: Annotated[int | None, Field(description="id of the risk it belongs to, when the human names one")] = None,
) -> dict:
    """Record something that got past as an escape, tied to the risks its paths match. Reporting the
    same title twice records it once."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            async with conn.transaction():
                if risk_id is not None:
                    risk = await store.get_document(conn, risk_id)
                    if not risk or risk["type"] != "risk" or risk["project"] != project:
                        return {"error": f"risk {risk_id} is not a risk of {project}"}
                title = title.strip()
                # the day is part of the origin: the same title on another day is a new bug, not a repeat
                day = datetime.now(UTC).date().isoformat()
                doc_id = await risks.record_escape(conn, indexer, project, title, "reported", paths,
                                                   f"{day}:{' '.join(title.lower().split())}", [risk_id] if risk_id else [])
        except rules.Forbidden as e:
            return {"error": str(e)}
    if doc_id is None:
        return {"escape_id": None, "duplicate": True,
                "note": "an escape with this title was already reported today; nothing new was recorded"}
    return {"escape_id": doc_id, "duplicate": False}


@mcp.tool()
async def risk_propose(
    project: str,
    title: Annotated[str, Field(description="short name of the risk, in product language")],
    where: Annotated[str, Field(description="where in the product the risk lives (at most 500 characters)")],
    what_can_go_wrong: Annotated[str, Field(description="what can go wrong, in product language (at most 500 characters)")],
    features: Annotated[list[str], Field(description="catalog slugs of the features it touches")] = [],
    paths: Annotated[list[str], Field(description="code path globs it touches")] = [],
    level: Annotated[Literal["decides", "shows"], Field(
        description="`decides`: decides alone, only counted; `shows`: each decision and escape is shown to the human")] = "decides",
) -> dict:
    """Propose a risk of the project. It stays proposed until a human adopts it in the UI."""
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        try:
            async with conn.transaction():
                doc_id = await risks.propose(conn, indexer, project, title=title, where=where,
                                             what_can_go_wrong=what_can_go_wrong, features=features,
                                             paths=paths, level=level)
        except rules.Forbidden as e:
            return {"error": str(e)}
    return {"risk_id": doc_id, "status": "proposed"}


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/api/handoffs", methods=["POST"])
async def post_handoff(request: Request) -> JSONResponse:
    """Used by the SessionEnd hook: {"handoff": {...}, "raw_transcript_gz_b64": "..."}."""
    body = await request.json()
    try:
        h = Handoff.model_validate(body.get("handoff"))
    except ValidationError as e:
        return JSONResponse({"error": "invalid_handoff", "detail": e.errors()}, status_code=422)
    raw = body.get("raw_transcript_gz_b64")
    transcript = gzip.decompress(base64.b64decode(raw)).decode() if raw else None
    doc_id = await _put_handoff(h, transcript, int(body["task_id"]) if body.get("task_id") else None)
    if body.get("task_id"):
        pool, indexer = await services.get()
        async with pool.connection() as conn:
            await store.link(conn, doc_id, int(body["task_id"]), "reports")
            await plans.note_handoff(conn, None, int(body["task_id"]), [i.model_dump() for i in h.plan_adherence])
            rejected = await plans.undo_of_human_reject(conn, await store.get_document(conn, int(body["task_id"])))
            if rejected:  # the human already chose; the undo only carried it out
                await plans.accept_human_undo(conn, indexer, doc_id, rejected)
    return JSONResponse({"document_id": doc_id}, status_code=201)


def build_app():
    # Only local clients, even when bound to 0.0.0.0 inside a container (DNS rebinding protection).
    local = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
    )
    app = mcp.streamable_http_app(transport_security=local)
    app.router.routes.extend(api.routes() + web.routes())
    return app


async def _cli(args: argparse.Namespace) -> None:
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        if args.command == "reindex":
            names = [args.strategy] if args.strategy else list(STRATEGIES)
            for name in names:
                print(f"{name}: {await store.reindex(conn, STRATEGIES[name], indexer.embedder)} versions indexed")
        elif args.command == "import-conventions":
            for path in sorted(Path(args.dir).glob("*.md")):
                text = path.read_text()
                title = next((l.lstrip("# ").strip() for l in text.splitlines() if l.startswith("#")), path.stem)
                async with conn.transaction():
                    await store.create_document(conn, indexer, project=args.project, type="convention",
                                                status="active", body={"title": title, "rule": text},
                                                layers=args.layer or [])
                print(f"imported {path.name}")
        elif args.command == "import-adrs":
            for line in await imports.import_adrs(conn, indexer, args.project, Path(args.dir)):
                print(line)
        elif args.command == "import-backlog":
            waves = imports.parse_roadmap(Path(args.roadmap).read_text())
            for line in await imports.import_backlog(conn, indexer, args.project, waves):
                print(line)
        elif args.command == "delete-project":
            counts = await store.delete_project(conn, args.project)
            print(", ".join(f"{t} {n}" for t, n in counts.items() if n) or f"no project {args.project}")
        elif args.command == "eval-generate":
            print(f"{await evaluation.generate(conn, args.project, args.per_document)} questions created")
        elif args.command == "eval-run":
            for name in STRATEGIES:
                for mode in ("hybrid", "vector", "fts"):
                    print(await evaluation.run(conn, args.project, STRATEGIES[name], indexer.embedder, mode, args.k))


async def _migrate_legacy() -> None:
    # its own connection: the shared pool belongs to the event loop of the command that uses it
    # a failure here must not keep the context from starting: it is logged and the next start tries again
    try:
        async with await psycopg.AsyncConnection.connect(services.settings.database_url, autocommit=True) as conn:
            # two starts at once wait for each other, so the second finds the keys already gone
            await conn.execute("SELECT pg_advisory_lock(hashtext('autonome.migrate_legacy'))")
            try:
                if n := await risks.migrate_legacy(conn):
                    print(f"proposed {n} risks from review_after_merge")
            finally:
                await conn.execute("SELECT pg_advisory_unlock(hashtext('autonome.migrate_legacy'))")
    except Exception:
        logging.getLogger(__name__).exception("migrate_legacy failed; the context starts anyway")


def main() -> None:
    parser = argparse.ArgumentParser(prog="autonome-context")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="migrate and serve MCP, API and UI (default)")
    reindex = sub.add_parser("reindex", help="index documents a strategy has not seen yet")
    reindex.add_argument("--strategy", choices=list(STRATEGIES))
    conv = sub.add_parser("import-conventions", help="import every *.md in a folder as a convention")
    conv.add_argument("--project", required=True)
    conv.add_argument("--dir", required=True)
    conv.add_argument("--layer", action="append", help="layers the conventions apply to (repeatable)")
    adrs = sub.add_parser("import-adrs", help="import every ADR (*.md) in a folder as a decision; again updates")
    adrs.add_argument("--project", required=True)
    adrs.add_argument("--dir", required=True)
    backlog = sub.add_parser("import-backlog", help="import a kanban roadmap's JSON block as one backlog per wave")
    backlog.add_argument("--project", required=True)
    backlog.add_argument("--roadmap", required=True, help="the roadmap HTML file")
    delete = sub.add_parser("delete-project", help="remove a project and everything in it (back up first)")
    delete.add_argument("--project", required=True)
    generate = sub.add_parser("eval-generate", help="synthetic eval questions from handoffs and decisions")
    generate.add_argument("--project", required=True)
    generate.add_argument("--per-document", type=int, default=2)
    run = sub.add_parser("eval-run", help="evaluate every strategy and search mode")
    run.add_argument("--project", required=True)
    run.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)

    for name in migrate(services.settings.database_url):
        print(f"applied migration {name}")
    asyncio.run(_migrate_legacy())
    if args.command in (None, "serve"):
        uvicorn.run(build_app(), host=services.settings.host, port=services.settings.port)
    else:
        asyncio.run(_cli(args))


if __name__ == "__main__":
    main()
