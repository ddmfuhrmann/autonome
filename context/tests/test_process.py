import json
from pathlib import Path

import pytest

from autonome_context import briefing, plans, rules, store
from autonome_context.plans import PlanBody, TaskSpec

from conftest import add_feature, make_handoff


def plan_body(**kw) -> PlanBody:
    base = dict(title="Signup", goal="Self-service signup", out_of_scope=["billing"],
                tasks=[TaskSpec(title="Form", spec="Build the form", layers=["ui"], acceptance=["form renders"]),
                       TaskSpec(title="API", spec="POST /accounts", layers=["api"], depends_on=[1])])
    base.update(kw)
    return PlanBody(**base)


def test_agents_cannot_pass_human_gates():
    assert not rules.allowed("plan", "draft", "approved", "agent")
    assert rules.allowed("plan", "draft", "approved", "human")
    assert not rules.allowed("task", "on_hold", "released", "runner")
    assert not rules.allowed("plan", "done", "draft", "human")  # undefined transitions are refused


def test_in_pr_task_cannot_be_abandoned_by_anyone():
    # Decided: a pull request is open on GitHub, so the way out is the PR itself (merged or closed), or the
    # human sending the task back to pending; abandoning from in_pr is refused on purpose.
    for actor in ("human", "runner", "agent"):
        assert not rules.allowed("task", "in_pr", "abandoned", actor)
    assert rules.allowed("task", "in_pr", "pending", "human")


def test_draft_revise_approve_queues_tasks_that_never_wait_before_merge(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "signup")
        plan_id = await plans.draft(conn, indexer, project, "signup", ["ui", "api"], plan_body())
        await plans.draft(conn, indexer, project, "signup", ["ui", "api"], plan_body(goal="Signup v2"), plan_id)
        with pytest.raises(rules.Forbidden):
            await rules.transition(conn, plan_id, "approved", "agent")
        task_ids = await plans.approve(conn, indexer, plan_id)
        with pytest.raises(rules.Forbidden):
            await plans.draft(conn, indexer, project, "signup", [], plan_body(), plan_id)
        tasks = [await store.get_document(conn, t) for t in task_ids]
        plan = await store.get_document(conn, plan_id)
        return plan, tasks

    plan, tasks = run_db(go)
    assert plan["status"] == "approved" and plan["version"] == 2 and plan["body"]["goal"] == "Signup v2"
    assert [t["status"] for t in tasks] == ["pending", "pending"]
    assert tasks[0]["layers"] == ["ui"] and tasks[1]["body"]["depends_on"] == [tasks[0]["id"]]
    contract = json.loads((Path(__file__).resolve().parents[2] / "contracts" / "runner-context.json").read_text())["task_body"]
    for t in tasks:
        assert set(t["body"]) == set(contract["fields"])
        assert not set(contract["absent"]) & set(t["body"]) and t["body"]["after_merge"] is False


def test_task_briefing_has_spec_out_of_scope_and_layer_conventions(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "signup")
        async with conn.transaction():
            for title, layers in [("UI rules", ["ui"]), ("API rules", ["api"]), ("Everywhere", [])]:
                await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                            body={"title": title, "rule": f"{title} body"}, layers=layers)
        plan_id = await plans.draft(conn, indexer, project, "signup", [], plan_body())
        [ui_task, _] = await plans.approve(conn, indexer, plan_id)
        return await briefing.build(conn, project, ui_task), await briefing.build(conn, project)

    task_text, interactive = run_db(go)
    assert "Build the form" in task_text and "billing" in task_text
    assert "UI rules body" in task_text and "Everywhere body" in task_text and "API rules" not in task_text
    assert "Conventions:" in interactive


def test_task_briefing_carries_the_plans_context_capped(run_db, project, indexer):
    api = "**Jev**\n- `POST https://api.typesafe.ai/v1/systemone` with `{model, state, questions}`"
    async def go(conn):
        await add_feature(conn, project, "triage")
        await add_feature(conn, project, "other")
        short = await plans.draft(conn, indexer, project, "triage", [], plan_body(context=api))
        [task, _] = await plans.approve(conn, indexer, short)
        long = await plans.draft(conn, indexer, project, "other", [], plan_body(context="line\n" * 2000))
        [other, _] = await plans.approve(conn, indexer, long)
        return await briefing.build(conn, project, task), await briefing.build(conn, project, other)

    with_api, with_long = run_db(go)
    assert "## The plan's context" in with_api and "/v1/systemone" in with_api
    section = with_long.split("## The plan's context\n", 1)[1].split("\n## ", 1)[0]
    assert len(section) <= briefing.CONTEXT_CHARS + 2 and section.endswith("…")


def test_tasks_are_claimed_in_order_respecting_dependencies(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "signup")
        plan_id = await plans.draft(conn, indexer, project, "signup", [], plan_body())
        first, second = await plans.approve(conn, indexer, plan_id)
        seen = []
        task = await store.next_task(conn, project)
        seen.append(task["id"])
        await rules.transition(conn, first, "running", "runner")
        seen.append(await store.next_task(conn, project))  # second waits for first
        await rules.transition(conn, first, "done", "runner")
        seen.append((await store.next_task(conn, project))["id"])
        await rules.transition(conn, second, "running", "runner")
        await rules.transition(conn, second, "done", "runner")
        finished = await store.finish_plan_if_complete(conn, plan_id)
        return first, second, seen, finished, (await store.get_document(conn, plan_id))["status"]

    first, second, seen, finished, plan_status = run_db(go)
    assert seen == [first, None, second]
    assert finished and plan_status == "done"


def test_living_docs_are_one_per_feature_plus_overview(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        await store.put_handoff(conn, indexer, make_handoff(project), None)
        a =await store.save_feature_doc(conn, indexer, project, "wallet", {"overview": "v1"})
        b = await store.save_feature_doc(conn, indexer, project, "wallet", {"overview": "v2"})
        o = await store.save_feature_doc(conn, indexer, project, None, {"overview": "system"})
        doc = await store.feature_doc(conn, project, "wallet")
        overview = await store.feature_doc(conn, project, None)
        return a, b, o, doc, overview, await store.features(conn, project)

    a, b, o, doc, overview, feats = run_db(go)
    assert a == b != o
    assert doc["version"] == 2 and doc["body"]["overview"] == "v2" and overview["body"]["overview"] == "system"
    assert feats[0]["slug"] == "wallet" and feats[0]["documented"] and feats[0]["handoffs"] == 1


def test_insights_cluster_repeated_friction_and_count_gate_failures(run_db, project, indexer):
    from autonome_context import insights

    async def go(conn):
        await add_feature(conn, project, "wallet")
        for _ in range(2):
            await store.put_handoff(conn, indexer, make_handoff(project, friction=["no convention for money rounding"]), None)
        await store.put_handoff(conn, indexer, make_handoff(project, friction=["flaky docker startup"]), None)
        await store.record_gate_runs(conn, project, "s1", [{"gate": "test", "passed": False, "duration_ms": 5, "signature": "x"}])
        await store.record_gate_runs(conn, project, "s2", [{"gate": "test", "passed": False, "duration_ms": 7, "signature": "x"},
                                                           {"gate": "lint", "passed": True, "duration_ms": 1}])
        return await insights.build(conn, project, indexer.embedder)

    i = run_db(go)
    assert [c["example"] for c in i["friction_clusters"]] == ["no convention for money rounding"]
    assert i["friction_clusters"][0]["size"] == 2
    assert {g["gate"]: g["failures"] for g in i["gates"]} == {"test": 2, "lint": 0}
    assert i["repeated_failures"][0]["sessions"] == 2


def test_schedules_queue_into_one_maintenance_plan_that_a_human_approves_once(run_db, project, indexer):
    async def go(conn):
        a = await store.enqueue_task(conn, indexer, project, title="Fix main", spec="test is red", source="schedule:main-red")
        dup = await store.enqueue_task(conn, indexer, project, title="Fix main", spec="still red", source="schedule:main-red")
        claim_before = await store.next_task(conn, project)
        await plans.approve(conn, indexer, a["plan_id"])
        task = await store.next_task(conn, project)
        await rules.transition(conn, task["id"], "running", "runner")
        await rules.transition(conn, task["id"], "done", "runner")
        finished = await store.finish_plan_if_complete(conn, a["plan_id"])
        return a, dup, claim_before, task, finished

    a, dup, claim_before, task, finished = run_db(go)
    assert a["plan_status"] == "draft" and dup["duplicate"] and dup["task_id"] == a["task_id"]
    assert claim_before is None and task["id"] == a["task_id"]
    assert not finished  # the maintenance plan stays open for the next schedule


def test_insights_keep_the_reviewers_advisory_findings_for_the_retro_loop(run_db, project, indexer):
    from autonome_context import insights

    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links")
            await store.create_document(conn, indexer, project=project, type="task", status="done", feature="links",
                                        body={"title": "t", "spec": "s", "runs": [{"review": {"verdict": "pass", "findings": [
                                            {"kind": "missing", "severity": "medium", "issue": "control characters accepted"},
                                            {"kind": "diverges", "severity": "high", "issue": "blocked one"}]}}]})
        return await insights.build(conn, project, indexer.embedder)

    i = run_db(go)
    assert [(f["feature"], f["kind"], f["issue"]) for f in i["review_findings"]] == [
        ("links", "missing", "control characters accepted")]


def test_open_debt_keeps_what_merged_tasks_left_low_or_medium(run_db, project, indexer):
    from autonome_context import insights

    def task(status, *findings, **run):
        return {"title": "t", "spec": "s", "plan_id": 7, "wave_id": 3,
                "runs": [{"reviews": [{"findings": [{"kind": "missing", "severity": "low", "issue": "earlier round"}]},
                                      {"findings": list(findings)}], **run}]}

    low = {"kind": "missing", "severity": "low", "file": "a.py", "issue": "still no test of the 500 log"}
    medium = {"kind": "diverges", "severity": "medium", "issue": "duplicated helper"}
    high = {"kind": "diverges", "severity": "high", "issue": "blocked one"}

    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links")
            done = await store.create_document(conn, indexer, project=project, type="task", status="done",
                                               feature="links", body=task("done", low, medium, high))
            for status, run in [("blocked", {}), ("done", {"satisfied_by": "abc123"})]:
                await store.create_document(conn, indexer, project=project, type="task", status=status,
                                            feature="links", body=task(status, low, **run))
        return done, await insights.build(conn, project, indexer.embedder)

    done, i = run_db(go)
    assert [(d["task_id"], d["plan_id"], d["wave_id"], d["severity"], d["file"], d["issue"]) for d in i["open_debt"]] == [
        (done, 7, 3, "low", "a.py", "still no test of the 500 log"),
        (done, 7, 3, "medium", None, "duplicated helper")]


def _run(at: str, *issues: str, old_shape: bool = False) -> dict:
    review = {"verdict": "pass", "findings": [{"kind": "missing", "severity": "medium", "issue": i} for i in issues]}
    return {"at": at, **({"review": review} if old_shape else {"reviews": [{"findings": []}, review]})}


def test_convention_effects_tell_holding_from_not_holding(run_db, project, indexer):
    from autonome_context import insights

    before, after = "2000-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"

    async def go(conn):
        async with conn.transaction():
            for title in ["Tests assert behaviour", "Money is integer cents", "Validate input"]:
                await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                            body={"title": title, "rule": f"{title} rule"})
            runs = [[_run(before, "violates Tests assert behaviour: weak test"),
                     _run(after, "weak test, see tests assert behaviour"),
                     _run(after, "again", old_shape=True)],
                    [_run(after, "money is integer cents is broken", old_shape=True)],
                    [_run(after)], [_run(after)], [_run(after)]]
            runs[0][2]["review"]["findings"][0]["convention"] = "Tests assert behaviour"
            for r in runs:
                await store.create_document(conn, indexer, project=project, type="task", status="done",
                                            body={"title": "t", "spec": "s", "runs": r})
        return {e["title"]: e for e in (await insights.build(conn, project, indexer.embedder))["convention_effects"]}

    e = run_db(go)
    behaviour = e["Tests assert behaviour"]
    assert (behaviour["findings_before"], behaviour["findings_after"]) == (1, 2)  # the old-shape run counts too
    assert behaviour["holding"] is False
    assert e["Money is integer cents"]["findings_after"] == 1 and e["Money is integer cents"]["holding"] is None
    assert e["Validate input"]["tasks_after"] == 5 and e["Validate input"]["holding"] is True


def test_convention_with_one_later_task_is_too_early_to_tell(run_db, project, indexer):
    from autonome_context import insights

    async def go(conn):
        async with conn.transaction():
            await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                        body={"title": "Validate input", "rule": "Validate input"})
            await store.create_document(conn, indexer, project=project, type="task", status="done",
                                        body={"title": "t", "spec": "s", "runs": [_run("2999-01-01T00:00:00+00:00")]})
        return (await insights.build(conn, project, indexer.embedder))["convention_effects"]

    [effect] = run_db(go)
    assert effect["tasks_after"] == 1 and effect["holding"] is None


def test_convention_effects_split_friction_close_to_the_rule_by_adoption(run_db, project, indexer):
    from autonome_context import insights

    async def go(conn):
        await add_feature(conn, project, "wallet")
        await conn.commit()  # now() is the transaction's start: the convention must not share it with the handoffs
        async with conn.transaction():
            await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                        body={"title": "Validate input", "rule": "Validate input rule"})
        old = await store.put_handoff(conn, indexer, make_handoff(project, session_id="s-old",
                                                                  friction=["validate input rule"]), None)
        await store.put_handoff(conn, indexer, make_handoff(project, session_id="s-new",
                                                            friction=["validate input rule"]), None)
        await store.put_handoff(conn, indexer, make_handoff(project, session_id="s-other",
                                                            friction=["flaky docker startup"]), None)
        async with conn.transaction():
            await conn.execute("update document set created_at = now() - interval '1 day' where id = %s", (old,))
        return (await insights.build(conn, project, indexer.embedder))["convention_effects"]

    [effect] = run_db(go)
    assert (effect["friction_before"], effect["friction_after"]) == (1, 1)
    assert effect["holding"] is None  # one recurrence after: too early to say


def test_deleting_a_project_removes_everything_in_it_and_nothing_else(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        await add_feature(conn, project + "-other", "wallet")
        await store.put_handoff(conn, indexer, make_handoff(project), "raw transcript")
        await store.put_handoff(conn, indexer, make_handoff(project + "-other"), None)
        async with conn.transaction():
            task = await store.create_document(conn, indexer, project=project, type="task", status="done",
                                               body={"title": "t", "spec": "s"})
        await store.record_gate_runs(conn, project, "s", [{"gate": "t", "passed": True, "duration_ms": 1}], task_id=task)
        counts = await store.delete_project(conn, project)
        gone = await store.list_documents(conn, project)
        kept = await store.list_documents(conn, project + "-other")
        return counts, gone, kept, await store.list_projects(conn)

    counts, gone, kept, projects = run_db(go)
    assert counts["project"] == 1 and counts["document"] >= 2 and counts["chunk"] > 0 and counts["raw_transcript"] == 1
    assert gone == [] and len(kept) >= 1 and project not in projects and project + "-other" in projects
