import pytest

from autonome_context import briefing, plans, rules, store
from autonome_context.plans import PlanBody, PlanRisk, TaskSpec

from conftest import add_feature
from test_web import client  # noqa: F401  (the fixture)

WHERE = "Change the wallet.\n\n**Where**\n- `src/lib/server/wallet/x.ts`: the rounding\n\n**How**\n- use cents"


def _body(risks=()) -> PlanBody:
    return PlanBody(title="Wallet", goal="Fix rounding", risks=list(risks),
                    tasks=[TaskSpec(title="Round", spec=WHERE, layers=["domain"], acceptance=["rounds"])])


def _risk(run_db, indexer, project) -> int:
    async def go(conn):
        await add_feature(conn, project, "wallet")
        async with conn.transaction():
            doc = await store.create_document(
                conn, indexer, project=project, type="risk", status="active",
                body={"title": "Double charge", "where": "checkout", "what_can_go_wrong": "charged twice",
                      "features": [], "paths": ["src/lib/server/wallet/**"], "level": "shows", "protection": ""})
        await conn.commit()
        return doc
    return run_db(go)


def test_task_paths_are_the_backticks_under_where():
    assert plans.task_paths(WHERE) == ["src/lib/server/wallet/x.ts"]
    assert plans.task_paths("no sections `a/b.py`") == []


def test_a_plan_touching_an_active_risk_without_an_entry_is_refused_naming_it(run_db, project, indexer):
    risk_id = _risk(run_db, indexer, project)

    async def go(conn):
        await plans.draft(conn, indexer, project, "wallet", [], _body())
    with pytest.raises(rules.Forbidden, match=f"#{risk_id} Double charge"):
        run_db(go)


def test_with_the_entry_the_plan_is_accepted_and_its_page_shows_the_section(client, run_db, project, indexer):  # noqa: F811
    risk_id = _risk(run_db, indexer, project)
    entry = PlanRisk(risk_id=risk_id, what_changes="rounding", protected_by="wallet tests", gap="no e2e")

    async def go(conn):
        async with conn.transaction():
            plan_id = await plans.draft(conn, indexer, project, "wallet", [], _body([entry]))
        await conn.commit()
        return plan_id
    plan_id = run_db(go)
    page = client.get(f"/ui/p/{project}/documents/{plan_id}").text
    assert "Risks this plan touches" in page and "Double charge" in page
    assert "wallet tests" in page and "no e2e" in page


def test_an_old_plan_with_text_risks_renders_as_text(client, run_db, project, indexer):  # noqa: F811
    async def go(conn):
        await add_feature(conn, project, "wallet")
        async with conn.transaction():
            plan_id = await plans.draft(conn, indexer, project, "wallet", [], _body(["rounding may drift"]))
        await conn.commit()
        return plan_id
    plan_id = run_db(go)
    page = client.get(f"/ui/p/{project}/documents/{plan_id}")
    assert page.status_code == 200 and "rounding may drift" in page.text


def test_the_briefing_the_reviewer_reads_carries_the_risks_section(run_db, project, indexer):
    risk_id = _risk(run_db, indexer, project)
    entry = PlanRisk(risk_id=risk_id, what_changes="rounding", protected_by="wallet tests", gap="no e2e")

    async def go(conn):
        async with conn.transaction():
            plan_id = await plans.draft(conn, indexer, project, "wallet", [], _body([entry]))
        [task] = await plans.approve(conn, indexer, plan_id)
        return await briefing.build(conn, project, task)
    text = run_db(go)
    section = text.split("## Risks this plan touches", 1)[1]
    assert "Double charge" in section and "wallet tests" in section and "Gap: no e2e" in section


def test_an_entry_with_an_unknown_risk_id_is_refused(run_db, project, indexer):
    _risk(run_db, indexer, project)

    async def go(conn):
        await plans.draft(conn, indexer, project, "wallet", [], _body([PlanRisk(
            risk_id=999999, what_changes="x", protected_by="y")]))
    with pytest.raises(rules.Forbidden, match="999999"):
        run_db(go)


def test_a_preflight_revision_that_drops_the_risk_entry_is_refused(run_db, project, indexer):
    from autonome_context.plans import Preflight, WaveBody, WaveFeature
    risk_id = _risk(run_db, indexer, project)
    entry = PlanRisk(risk_id=risk_id, what_changes="rounding", protected_by="wallet tests")

    async def go(conn):
        await add_feature(conn, project, "links")
        links = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="L", spec="do links")]))
        wallet = await plans.draft(conn, indexer, project, "wallet", [], _body([entry]))
        wave = await plans.draft_wave(conn, indexer, project, WaveBody(
            title="W", goal="g", features=[WaveFeature(plan_id=links), WaveFeature(plan_id=wallet, depends_on=[1])]))
        queued = await plans.approve_wave(conn, indexer, wave)
        await rules.transition(conn, queued[links][0], "running", "runner")
        await rules.transition(conn, queued[links][0], "done", "runner")
        await store.finish_plan_if_complete(conn, links)
        await plans.preflight(conn, indexer, wallet, Preflight(verdict="revise", notes="n", plan=_body()))
        await plans.resolve_preflight(conn, indexer, wallet, accept=True)
    with pytest.raises(rules.Forbidden, match="Double charge"):
        run_db(go)
