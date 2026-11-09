"""Approving in the session: the MCP server asks the human through the client (elicitation)."""

import asyncio
import json
import socket
import threading
import time

import psycopg_pool
import pytest
import uvicorn
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from autonome_context import plans, rules, services, store
from autonome_context.plans import PlanBody, ProposedGate, TaskSpec
from autonome_context.server import build_app

from conftest import add_feature


@pytest.fixture
def server(db_url, indexer, monkeypatch):
    pools = []

    async def get():  # one pool, opened on the server's own event loop
        if not pools:
            pools.append(psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=4))
            await pools[0].open()
        return pools[0], indexer

    monkeypatch.setattr(services, "get", get)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(build_app(), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    srv.should_exit = True


def call(url, tool, args, answer):
    """Calls a tool as a client whose human answers the elicitation with `answer` (None: cannot ask)."""
    asked = []

    async def elicit(context, params):
        asked.append(params.message)
        return types.ElicitResult(action=answer, content={"approve": True} if answer == "accept" else None)

    async def go():
        async with streamable_http_client(url) as (read, write, *_):
            async with ClientSession(read, write, elicitation_callback=elicit if answer else None) as session:
                await session.initialize()
                result = await session.call_tool(tool, args)
                return json.loads(result.content[0].text)

    return asyncio.run(go()), asked


@pytest.fixture
def draft(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="Shorten and redirect", out_of_scope=["auth"],
            tasks=[TaskSpec(title="Schema", spec="s"), TaskSpec(title="Routes", spec="s")],
            gates=[ProposedGate(name="imports", run="lint-imports", with_task=1)]))
        await conn.commit()
        return plan_id
    return run_db(go)


def status(run_db, doc_id):
    async def go(conn):
        return (await store.get_document(conn, doc_id))["status"]
    return run_db(go)


def test_the_human_approves_in_the_session_after_seeing_the_stored_plan(server, project, draft, run_db):
    result, asked = call(server, "plan_approve", {"project": project, "plan_id": draft}, "accept")
    assert result["status"] == "approved" and status(run_db, draft) == "approved"
    assert "Goal: Shorten and redirect" in asked[0] and "2. Routes" in asked[0]
    assert "imports (`lint-imports`, once task 1 merges)" in asked[0] and "/documents/" in asked[0]


@pytest.mark.parametrize("answer, human", [("decline", "declined"), ("cancel", "declined"), (None, "unavailable")])
def test_without_a_yes_from_the_human_nothing_is_approved(server, project, draft, run_db, answer, human):
    result, _ = call(server, "plan_approve", {"project": project, "plan_id": draft}, answer)
    assert result["status"] == "draft" and result["human"] == human and "approve_at" in result
    assert status(run_db, draft) == "draft"


def test_a_plan_in_a_wave_is_approved_with_its_wave(server, project, draft, run_db, indexer):
    async def go(conn):
        wave = await plans.draft_wave(conn, indexer, project, plans.WaveBody(
            title="MVP", goal="g", features=[plans.WaveFeature(plan_id=draft)]))
        await conn.commit()
        return wave
    wave = run_db(go)
    alone, _ = call(server, "plan_approve", {"project": project, "plan_id": draft}, "accept")
    assert "wave_approve" in alone["error"]
    result, asked = call(server, "wave_approve", {"project": project, "wave_id": wave}, "accept")
    assert result["status"] == "approved" and "1. Links: 2 tasks; adds gates imports" in asked[0]
    assert status(run_db, wave) == "approved" and status(run_db, draft) == "approved"


@pytest.fixture
def blocked(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="Routes", spec="add the routes")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await rules.transition(conn, task, "running", "runner")
        doc = await store.get_document(conn, task)
        await store.add_version(conn, indexer, task, {**doc["body"], "runs": [
            {"branch": "autonome/task-1", "outcome": "blocked", "reason": "gate hook: build: the same failure repeated"}]})
        await rules.transition(conn, task, "blocked", "runner")
        await conn.commit()
        return task
    return run_db(go)


def test_waiting_items_come_with_what_to_decide_and_their_actions(server, project, blocked):
    items, _ = call(server, "approvals_list", {"project": project}, None)
    items = items if isinstance(items, list) else [items]
    [item] = [i for i in items if i["id"] == blocked]
    assert item["kind"] == "blocked" and item["blocks"]
    assert "gate hook: build" in item["detail"] and "autonome/task-1" in item["detail"]
    assert {a["action"] for a in item["actions"]} == {"pending", "abandoned"}


def test_an_item_is_resolved_only_with_the_humans_yes(server, project, blocked, run_db):
    args = {"project": project, "doc_id": blocked, "action": "pending", "note": "the build failure was flaky"}
    result, _ = call(server, "approval_resolve", args, "decline")
    assert result["human"] == "declined" and status(run_db, blocked) == "blocked"
    result, asked = call(server, "approval_resolve", args, "accept")
    assert result["status"] == "pending" and status(run_db, blocked) == "pending"
    assert "Try again" in asked[0] and "The agent's reasoning: the build failure was flaky" in asked[0]
    again, _ = call(server, "approval_resolve", args, "accept")
    assert "waits on nobody" in again["error"]


def test_rejecting_a_decision_with_an_option_in_the_session(server, project, run_db, indexer):
    async def go(conn):
        d = await store.create_document(conn, indexer, project=project, type="decision", status="proposed", body={
            "title": "Dict", "decision": "d", "deviation": True, "triage_history": [{
                "verdict": "escalate", "state": {"task": {"acceptance": ["a one", "a two"]}}}]})
        await conn.commit()
        return d
    d = run_db(go)
    items, _ = call(server, "approvals_list", {"project": project}, None)
    [item] = [i for i in (items if isinstance(items, list) else [items]) if i["id"] == d]
    assert [o["text"] for o in item["options"]] == ["a one", "a two", ""]
    bad, _ = call(server, "approval_resolve", {"project": project, "doc_id": d, "action": "rejected", "option": "7"}, "accept")
    assert "option '7'" in bad["error"] and status(run_db, d) == "proposed"
    result, _ = call(server, "approval_resolve", {"project": project, "doc_id": d, "action": "rejected", "option": "2"}, "accept")
    assert result["status"] == "rejected"
    [undo] = [t for t in run_db(lambda c: store.list_documents(c, project, type="task")) if t["body"]["title"].startswith("Undo:")]
    assert undo["body"]["acceptance"] == ["a two", "the feature's gate passes"]


def test_asking_for_a_fix_with_an_option_in_the_session(server, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        t = await store.create_document(conn, indexer, project=project, type="task", status="done", feature="links", body={
            "title": "Routes", "spec": "add the routes", "acceptance": ["redirects work", "codes are unique"],
            "after_merge_review": {"status": "pending"}})
        await conn.commit()
        return t
    t = run_db(go)
    items, _ = call(server, "approvals_list", {"project": project}, None)
    [item] = [i for i in (items if isinstance(items, list) else [items]) if i["id"] == t]
    assert [o["text"] for o in item["options"]] == ["redirects work", "codes are unique", ""]
    args = {"project": project, "doc_id": t, "action": "fix"}
    empty, asked = call(server, "approval_resolve", {**args, "option": "other"}, "accept")
    assert "needs a text" in empty["error"] and not asked
    assert not [x for x in run_db(lambda c: store.list_documents(c, project, type="task")) if x["body"]["title"].startswith("Fix:")]
    result, _ = call(server, "approval_resolve", {**args, "option": "1"}, "accept")
    assert result["status"] == "fix queued"
    [fix] = [x for x in run_db(lambda c: store.list_documents(c, project, type="task")) if x["body"]["title"].startswith("Fix:")]
    assert fix["body"]["acceptance"] == ["a test proves: redirects work", "the feature's gate passes"]
