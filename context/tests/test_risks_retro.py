from autonome_context import insights, risks, store

from conftest import make_handoff


async def _risk(conn, indexer, project, title="Wallet", paths=("src/wallet/**",)):
    return await store.create_document(
        conn, indexer, project=project, type="risk", status="active",
        body={"title": title, "where": "w", "what_can_go_wrong": "x", "features": [], "paths": list(paths),
              "level": "shows", "protection": ""})


def test_insights_bring_the_escapes_and_the_gap_per_risk_and_nothing_of_another_project(run_db, project, indexer):
    other = project + "-other"

    async def go(conn):
        mine = await _risk(conn, indexer, project)
        await _risk(conn, indexer, other, title="Not mine")
        await risks.record_escape(conn, indexer, project, "double charge", "reported", ["src/wallet/a.py"], "r1")
        await risks.record_escape(conn, indexer, other, "other escape", "reported", ["src/wallet/a.py"], "r1")
        return mine, await insights.build(conn, project, indexer.embedder)

    mine, i = run_db(go)

    [item] = i["risks"]["items"]
    assert item["risk_id"] == mine and item["gap"] is True
    assert [(e["title"], e["source"], e["source_id"]) for e in item["escapes"]] == [("double charge", "reported", "r1")]


def test_insights_mark_gap_false_with_a_gate_on_the_paths_and_leave_out_escapes_before_the_last_wave(
        run_db, project, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        async with conn.transaction():
            await store.save_singleton(conn, indexer, project, "gate_config", {
                "yaml": 'gates:\n  - {name: wallet-tests, run: "true", when: ["src/wallet/**"]}\n'})
        old = await risks.record_escape(conn, indexer, project, "old slip", "reported", ["src/wallet/a.py"], "old")
        # one transaction in the test gives every row the same now(): put the old escape before the wave
        await conn.execute("update document set created_at = created_at - interval '1 day' where id = %s", (old,))
        await store.create_document(conn, indexer, project=project, type="wave", status="approved", body={})
        await risks.record_escape(conn, indexer, project, "new slip", "reported", ["src/wallet/a.py"], "new")
        return risk, await insights.build(conn, project, indexer.embedder)

    risk, i = run_db(go)

    [item] = i["risks"]["items"]
    assert item["risk_id"] == risk and item["gap"] is False
    assert [e["title"] for e in item["escapes"]] == ["new slip"]


def test_a_handoff_decision_on_the_paths_of_a_risk_carries_its_id(run_db, project, indexer):
    async def go(conn):
        risk = await _risk(conn, indexer, project)
        await store.put_handoff(conn, indexer, make_handoff(project, paths=["src/wallet/ledger.py"]), None)
        await store.put_handoff(conn, indexer, make_handoff(project, session_id="s-2", paths=["docs/a.md"]), None)
        return risk, await store.list_documents(conn, project, type="decision", oldest_first=True)

    risk, decisions = run_db(go)

    assert [d["body"].get("risks") for d in decisions] == [[risk], None]
