from autonome_context import store, summary

from conftest import FakeEmbedder
from test_web import client  # noqa: F401  (fixture)

EMBEDDER = FakeEmbedder()


async def _risk(conn, project, title, level, feature):
    return await store.create_document(
        conn, None, project=project, type="risk", status="active", feature=feature,
        body={"title": title, "where": "x", "what_can_go_wrong": "y", "features": [feature], "paths": [],
              "level": level, "protection": ""})


async def _decision(conn, project, feature, title):
    return await store.create_document(
        conn, None, project=project, type="decision", status="accepted", feature=feature,
        body={"title": title, "decision": "d", "triage_history": [{"verdict": "accept", "backend": "jev"}]})


async def _task(conn, project, title, spec, wave_id=None, status="done", **extra):
    return await store.create_document(
        conn, None, project=project, type="task", status=status, feature="wallet",
        body={"title": title, "spec": spec, "acceptance": [], **({"wave_id": wave_id} if wave_id else {}), **extra})


async def _seed(conn, project):
    for f in ("wallet", "ledger"):
        await store.resolve_feature(conn, EMBEDDER, project, f, f"the {f}")
    wave = await store.create_document(conn, None, project=project, type="wave", status="approved",
                                       body={"title": "w", "features": []})
    await _task(conn, project, "First", "\n\nThe wallet shows the balance.\nMore detail.", wave)
    await _task(conn, project, "Second", "The ledger keeps entries.", wave)
    await _task(conn, project, "Outside", "Not in the wave.")
    await _risk(conn, project, "Money moves", "shows", "wallet")
    await _risk(conn, project, "Internal", "decides", "ledger")
    await _decision(conn, project, "wallet", "listed")
    for n in range(3):
        await _decision(conn, project, "ledger", f"counted {n}")
    return wave


def test_a_wave_lists_ready_tasks_shows_decisions_and_counts_decides(run_db, project):
    async def go(conn):
        wave = await _seed(conn, project)
        return await summary.build(conn, project, wave_id=wave)

    s = run_db(go)

    assert [(r["title"], r["what"]) for r in s["ready"]] == [
        ("Second", "The ledger keeps entries."), ("First", "The wallet shows the balance.")]
    assert [d["title"] for r in s["decided"]["shows"] for d in r["decisions"]] == ["listed"]
    assert s["decided"]["decides"] == 3
    assert s["undone"] == [] and s["escaped"] == [] and s["needs_you"] == []


def test_nothing_of_another_project_enters(run_db, project):
    async def go(conn):
        wave = await _seed(conn, project)
        await _seed(conn, project + "-other")
        mine = await summary.build(conn, project, wave_id=wave)
        return mine, await summary.build(conn, project + "-empty")

    mine, empty = run_db(go)

    assert len(mine["ready"]) == 2 and mine["decided"]["decides"] == 3
    assert empty == {"ready": [], "decided": {"shows": [], "decides": 0, "no_risk": 0}, "undone": [], "escaped": [],
                     "needs_you": []}


def test_undo_and_fix_tasks_and_escapes_by_risk_show_up(run_db, project):
    async def go(conn):
        await _seed(conn, project)
        risk = (await store.list_documents(conn, project, type="risk"))[-1]["id"]
        await _task(conn, project, "Undo: x", "s", status="pending", source="decision:1")
        await _task(conn, project, "Fix: y", "s", status="pending", source="after_merge:2")
        await store.create_document(conn, None, project=project, type="escape", status="active",
                                    body={"title": "boom", "source": "reported", "source_id": "1", "paths": [],
                                          "risks": [risk]})
        return await summary.build(conn, project, since="2000-01-01")

    s = run_db(go)

    assert sorted(u["title"] for u in s["undone"]) == ["Fix: y", "Undo: x"]
    assert [(e["risk_id"] is not None, [x["title"] for x in e["escapes"]]) for e in s["escaped"]] == [(True, ["boom"])]


def test_since_with_nothing_in_the_period_gives_empty_parts(run_db, project):
    async def go(conn):
        await _seed(conn, project)
        return await summary.build(conn, project, since="2999-01-01")

    s = run_db(go)

    assert s["ready"] == [] and s["undone"] == [] and s["escaped"] == []
    assert s["decided"] == {"shows": [], "decides": 0, "no_risk": 0}


def test_a_wave_of_another_project_or_not_a_wave_raises(run_db, project):
    async def go(conn):
        other = await _seed(conn, project + "-other")
        await _seed(conn, project)
        task = (await store.list_documents(conn, project, type="task"))[0]["id"]
        errors = []
        for wave_id in (other, task, 999999999):
            try:
                await summary.build(conn, project, wave_id=wave_id)
            except ValueError as e:
                errors.append(str(e))
        return errors

    assert len(run_db(go)) == 3


def test_only_decisions_settled_by_the_triage_are_decided(run_db, project):
    async def go(conn):
        await _seed(conn, project)
        base = {"decision": "d", "title": "x"}
        mk = lambda status, body: store.create_document(conn, None, project=project, type="decision", status=status,
                                                        feature="wallet", body={**base, **body})
        await mk("proposed", {"triage_history": [{"verdict": "escalate", "backend": "jev"}]})
        await mk("accepted", {})
        await mk("rejected", {"title": "refused", "triage_history": [{"verdict": "reject", "backend": "jev"}]})
        return await summary.build(conn, project, since="2000-01-01")

    s = run_db(go)

    decisions = [d for r in s["decided"]["shows"] for d in r["decisions"]]
    assert sorted((d["title"], d["status"]) for d in decisions) == [("listed", "accepted"), ("refused", "rejected")]
    assert s["decided"]["decides"] == 3 and s["decided"]["no_risk"] == 0


def test_summary_get_gives_the_five_parts_and_the_text_of_the_project_asked(client, run_db, project):
    from autonome_context import server

    async def go(conn):
        wave = await _seed(conn, project)
        await _seed(conn, project + "-other")
        await store.add_version(conn, None, wave, {"title": "w", "features": [], "summary_text": "All ready."})
        return wave

    wave = run_db(go)
    s = run_db(lambda c: server.summary_get(project, wave_id=wave))

    assert {"ready", "decided", "undone", "escaped", "needs_you"} <= set(s)
    assert len(s["ready"]) == 2 and s["decided"]["decides"] == 3 and s["text"] == "All ready."
    assert "error" in run_db(lambda c: server.summary_get(project + "-other", wave_id=wave))
    assert "text" not in run_db(lambda c: server.summary_get(project, since="2000-01-01"))


def test_summary_get_of_a_wave_without_text_has_no_text_key(client, run_db, project):
    from autonome_context import server

    wave = run_db(lambda c: _seed(c, project))
    s = run_db(lambda c: server.summary_get(project, wave_id=wave))

    assert "error" not in s and "text" not in s and len(s["ready"]) == 2


def test_the_wave_summary_contract_has_the_keys_build_returns(run_db, project):
    import json
    from pathlib import Path

    contract = json.loads((Path(__file__).resolve().parents[2] / "contracts" / "runner-context.json").read_text())["wave_summary"]["body"]

    async def go(conn):
        return await summary.build(conn, project, wave_id=await _seed(conn, project))

    built = run_db(go)
    assert set(contract) == set(built)
    assert set(contract["decided"]) == set(built["decided"])
    assert set(contract["ready"][0]) == set(built["ready"][0])
    assert set(contract["needs_you"][0]) <= {"kind", "id", "title"}
