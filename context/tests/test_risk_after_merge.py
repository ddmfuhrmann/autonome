from autonome_context import cards, plans, server, store
from autonome_context.plans import PlanBody, TaskSpec

from conftest import add_feature
from test_escapes import _escapes, _risk
from test_web import client  # noqa: F401  (fixture)

DIFF = "diff --git a/src/wallet/ledger.py b/src/wallet/ledger.py\n+1"


async def _approved_task(conn, indexer, project):
    await add_feature(conn, project, "wallet")
    plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
        title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit", acceptance=["debit works"])]))
    [task] = await plans.approve(conn, indexer, plan_id)
    await conn.commit()
    return task


def _merge(client, task, diff=DIFF):
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    r = client.post(f"/api/tasks/{task}/transition",
                    json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0", "diff": diff}})
    assert r.status_code == 200


def test_a_task_that_touches_a_shows_risk_goes_to_review_after_merge_citing_it(client, project, run_db, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project, title="Money moves")
        return risk, await _approved_task(conn, indexer, project)
    risk, task = run_db(go)

    _merge(client, task)

    [item] = [i for i in run_db(lambda c: server.approvals_list(project)) if i["kind"] == "after_merge"]
    assert "it touches the risk Money moves" in item["detail"] or "toca o risco Money moves" in item["detail"]
    assert [o["source"] for o in item["options"]] == ["acceptance", f"risk:{risk}", "other"]


def test_a_shows_risk_without_what_can_go_wrong_does_not_break_the_merge(client, project, run_db, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        doc = await store.get_document(conn, risk)
        await store.add_version(conn, indexer, risk, {k: v for k, v in doc["body"].items() if k != "what_can_go_wrong"})
        return await _approved_task(conn, indexer, project)
    task = run_db(go)

    _merge(client, task)

    doc = run_db(lambda c: store.get_document(c, task))
    assert doc["status"] == "done" and doc["body"]["after_merge_review"]["status"] == "pending"
    assert [o["source"] for o in cards.fix_options(doc)] == ["acceptance", "other"]


def test_a_task_that_touches_only_a_decides_risk_is_not_reviewed(client, project, run_db, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        doc = await store.get_document(conn, risk)
        await store.add_version(conn, indexer, risk, {**doc["body"], "level": "decides"})
        return await _approved_task(conn, indexer, project)
    task = run_db(go)

    _merge(client, task)

    assert not [i for i in run_db(lambda c: server.approvals_list(project)) if i["kind"] == "after_merge"]
    assert "after_merge_review" not in run_db(lambda c: store.get_document(c, task))["body"]


def test_the_risk_option_appears_and_a_fix_chosen_from_it_makes_an_escape_tied_to_the_risk(client, project, run_db, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        return risk, await _approved_task(conn, indexer, project)
    risk, task = run_db(go)
    _merge(client, task)
    doc = run_db(lambda c: store.get_document(c, task))
    option = next(o for o in cards.fix_options(doc) if o["source"] == f"risk:{risk}")
    assert option["text"] == "x"

    r = client.post(f"/ui/p/{project}/documents/{task}/after-merge-review",
                    data={"verdict": "fix", "option": option["id"]}, headers={"x-requested-with": "fetch"})

    assert r.status_code == 200
    [e] = run_db(lambda c: _escapes(c, project))
    assert e["body"]["source"] == "after_merge_fix" and e["body"]["risks"] == [risk]
