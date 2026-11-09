import asyncio
import json

import psycopg_pool
import pytest
from starlette.testclient import TestClient

from autonome_context import plans, risks, server, services, store
from autonome_context.server import build_app

from conftest import add_feature
from test_waves import body, play


async def _risk(conn, indexer, project, title="Wallet", paths=("src/wallet/**",), status="active"):
    return await store.create_document(
        conn, indexer, project=project, type="risk", status=status,
        body={"title": title, "where": "w", "what_can_go_wrong": "x", "features": [], "paths": list(paths),
              "level": "shows", "protection": ""})


async def _escapes(conn, project):
    return await store.list_documents(conn, project, type="escape", oldest_first=True)


async def _merged_task(conn, indexer, project, diff):
    await add_feature(conn, project, "wallet")
    plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], body("Wallet"))
    [task] = await plans.approve(conn, indexer, plan_id)
    await play(conn, task)
    doc = await store.get_document(conn, task)
    await store.add_version(conn, indexer, task, {
        **doc["body"], "runs": [{"outcome": "merged", "merged_sha": "a3f9c1e0", "diff": diff}],
        "after_merge_review": {"status": "pending"}})
    return task


def test_a_fix_after_merge_on_the_paths_of_an_active_risk_makes_an_escape_tied_to_it(run_db, project, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        task = await _merged_task(conn, indexer, project, "diff --git a/src/wallet/ledger.py b/src/wallet/ledger.py\n+1")
        await plans.after_merge_fix(conn, indexer, task, "double charge")
        return risk, task, await _escapes(conn, project)

    risk, task, escapes = run_db(go)

    [e] = escapes
    assert e["body"]["source"] == "after_merge_fix" and e["body"]["source_id"] == str(task)
    assert e["body"]["risks"] == [risk] and e["body"]["paths"] == ["src/wallet/ledger.py"]


def test_rejecting_an_accepted_decision_makes_an_escape_and_a_proposed_one_does_not(run_db, project, indexer):
    async def decision(conn, status):
        return await store.create_document(conn, indexer, project=project, type="decision", status=status,
                                           body={"title": f"Use a cache ({status})", "decision": "cache it"})

    async def go(conn):
        accepted = await decision(conn, "accepted")
        proposed = await decision(conn, "proposed")
        await plans.reject_decision(conn, indexer, proposed)
        before = await _escapes(conn, project)
        await plans.reject_decision(conn, indexer, accepted)
        return accepted, before, await _escapes(conn, project)

    accepted, before, after = run_db(go)

    assert before == []
    [e] = after
    assert e["body"]["source"] == "decision_reversed" and e["body"]["source_id"] == str(accepted)


def test_the_same_origin_makes_one_escape(run_db, project, indexer):
    async def go(conn):
        first = await risks.record_escape(conn, indexer, project, "Charged twice", "reported", [], "charged twice")
        second = await risks.record_escape(conn, indexer, project, "Charged twice", "reported", [], "charged twice")
        other = await risks.record_escape(conn, indexer, project, "Charged twice", "red_main", [], "charged twice")
        return first, second, other, await _escapes(conn, project)

    first, second, other, escapes = run_db(go)

    assert first and second is None and other
    assert len(escapes) == 2


def test_an_escape_without_a_matching_risk_has_no_risks_and_counts_as_no_risk(run_db, project, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        await risks.record_escape(conn, indexer, project, "Docs broke", "red_main", ["docs/a.md"], "1")
        await risks.record_escape(conn, indexer, project, "Ledger", "smoke_test", ["src/wallet/a.py"], "2")
        return risk, await _escapes(conn, project), await risks.escape_counts(conn, project)

    risk, escapes, counts = run_db(go)

    assert {e["body"]["title"]: e["body"]["risks"] for e in escapes} == {"Docs broke": [], "Ledger": [risk]}
    assert counts == {"by_risk": {risk: 1}, "by_source": {"red_main": 1, "smoke_test": 1}, "no_risk": 1}


def test_a_failed_smoke_test_and_a_red_main_task_make_escapes(run_db, project, indexer):
    async def go(conn):
        await store.save_singleton(conn, indexer, project, "gate_config",
                                   {"yaml": "smoke_test: {up: 'true', down: 'true', url: 'http://127.0.0.1:8000', max_fixes: 1}\n"})
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", ["api"], body("Links"))
        [task] = await plans.approve(conn, indexer, plan_id)
        await play(conn, task)
        await store.finish_plan_if_complete(conn, plan_id)
        await plans.record_smoke_test(conn, indexer, plan_id, plans.SmokeTestResult(passed=False, report="500"))
        return plan_id, await _escapes(conn, project)

    plan_id, escapes = run_db(go)

    [e] = escapes
    assert e["body"]["source"] == "smoke_test" and e["body"]["source_id"].startswith(f"{plan_id}:")


@pytest.fixture
def call(db_url, indexer, monkeypatch):
    def run(tool, **args):
        async def go():
            pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
            await pool.open()

            async def get():
                return pool, indexer

            monkeypatch.setattr(services, "get", get)
            try:
                result = await server.mcp.call_tool(tool, args)
                return json.loads(result.content[0].text)
            finally:
                await pool.close()

        return asyncio.run(go())

    return run


def test_escape_report_records_once_and_ties_to_a_named_risk(call, run_db, project, indexer):
    risk = run_db(lambda conn: _risk(conn, indexer, project))

    first = call("escape_report", project=project, title="Charged twice", risk_id=risk)
    again = call("escape_report", project=project, title="charged  twice", risk_id=risk)
    bad = call("escape_report", project=project, title="x", risk_id=999999)

    assert first["duplicate"] is False and again["duplicate"] is True and "error" in bad
    [e] = run_db(lambda conn: _escapes(conn, project))
    assert e["body"]["source"] == "reported" and e["body"]["risks"] == [risk]


def test_concurrent_calls_with_the_same_origin_make_one_escape(db_url, run_db, project, indexer):
    async def one(pool):
        async with pool.connection() as conn:
            return await risks.record_escape(conn, indexer, project, "Charged twice", "reported", [], "same")

    async def go():
        pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=4, max_size=8)
        await pool.open()
        try:
            return await asyncio.gather(*[one(pool) for _ in range(6)])
        finally:
            await pool.close()

    ids = asyncio.run(go())

    assert len([i for i in ids if i]) == 1
    assert len(run_db(lambda conn: _escapes(conn, project))) == 1


@pytest.fixture
def client(db_url, indexer, monkeypatch):
    async def get():
        pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
        await pool.open()
        return pool, indexer

    monkeypatch.setattr(services, "get", get)
    with TestClient(build_app(), base_url="http://127.0.0.1:8765") as c:
        yield c


def test_a_red_main_task_makes_one_escape_and_a_task_without_the_field_makes_none(client, run_db, project):
    url = f"/api/projects/{project}/tasks"
    red = {"title": "Fix main: context failing", "spec": "red", "source": "schedule:main", "escape": "red_main"}

    first = client.post(url, json=red).json()
    again = client.post(url, json=red).json()
    plain = client.post(url, json={"title": "Bump deps", "spec": "old", "source": "schedule:deps"}).json()

    assert first["duplicate"] is False and again["duplicate"] is True and plain["duplicate"] is False
    [e] = run_db(lambda conn: _escapes(conn, project))
    assert e["body"]["source"] == "red_main" and e["body"]["source_id"] == str(first["task_id"])
    assert e["body"]["risks"] == []
