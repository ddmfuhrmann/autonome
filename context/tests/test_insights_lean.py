import json
from datetime import UTC, datetime, timedelta

import pytest

from autonome_context import api, insights, store

from conftest import add_feature, make_handoff
from test_web import client  # noqa: F401  (the client fixture)

SUBJECTS = ["docker startup flaky timeout", "money rounding convention missing", "migration lock contention postgres"]


def test_three_different_friction_subjects_become_three_clusters(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        for n in range(2):
            await store.put_handoff(conn, indexer, make_handoff(project, session_id=f"s-{n}", friction=SUBJECTS), None)
        return await insights.build(conn, project, indexer.embedder)

    clusters = run_db(go)["friction_clusters"]
    assert sorted(c["example"] for c in clusters) == sorted(SUBJECTS)
    assert all(c["size"] == 2 for c in clusters)


def test_cluster_compares_with_its_seed_and_stops_at_fifty(run_db):
    class Chain:
        """Item n is close to n-1 but far from the first: a drifting centroid would chain them all."""

        async def embed(self, texts, purpose):
            return [[1.0, int(t) * 0.25] for t in texts]

    items = [{"text": str(n), "feature": "f", "handoff_id": n} for n in range(8)]
    sizes = [c["size"] for c in run_db(lambda _: insights._friction_clusters(items, Chain()))]
    assert max(sizes) < 8

    class Same:
        async def embed(self, texts, purpose):
            return [[1.0, 0.0] for _ in texts]

    items = [{"text": "x", "feature": "f", "handoff_id": n} for n in range(120)]
    sizes = [c["size"] for c in run_db(lambda _: insights._friction_clusters(items, Same()))]
    assert sizes == [50, 50, 20]


def test_payload_of_500_handoffs_stays_under_20k_chars(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        for n in range(500):
            friction = [" ".join(f"s{n % 60}w{i}" for i in range(80))]
            await store.put_handoff(conn, indexer, make_handoff(project, session_id=f"s-{n}", friction=friction), None)
        return await insights.build(conn, project, indexer.embedder, limit=500)

    data = run_db(go)
    assert data["handoffs"] == 500  # build read all of them, not its default 200
    assert len(json.dumps(api.jsonable(data))) < 20000
    for c in data["friction_clusters"]:
        assert len(c["example"]) <= 100 and len(c["handoffs"]) <= 3


def test_every_list_is_cut_to_20_with_the_full_count_in_totals(run_db, project, indexer):
    long = "detail " * 100  # 700 chars: each text is cut, not carried whole

    async def go(conn):
        await add_feature(conn, project, "wallet")
        for n in range(500):
            friction = [" ".join(f"s{n % 60}w{i}" for i in range(80))]  # 60 subjects, each far from the others
            await store.put_handoff(conn, indexer, make_handoff(project, session_id=f"s-{n}", friction=friction), None)
        for n in range(60):
            findings = [{"kind": "missing", "severity": sev, "file": "a.py", "issue": f"{sev} {n} {long}"}
                        for sev in ("medium", "low")]
            async with conn.transaction():
                await store.create_document(
                    conn, indexer, project=project, type="task", status="done", feature="wallet",
                    body={"title": f"merged {n}", "spec": "s", "runs": [{"reviews": [{"findings": findings}]}],
                          "after_merge_review": {"status": "pending", "loose_ends": [f"{n} {long}"] * 6}})
                await store.create_document(
                    conn, indexer, project=project, type="task", status="blocked", feature="wallet",
                    body={"title": f"blocked {n}", "spec": "s", "runs": [{"reason": long}]})
        return await insights.build(conn, project, indexer.embedder)

    data = run_db(go)
    for key in ("open_debt", "review_findings", "blocked", "loose_ends", "friction_clusters"):
        assert len(data[key]) == 20, key
        assert data["totals"][key] > 20, key


def test_malformed_since_is_refused_not_read_as_the_whole_history(run_db, project, indexer):
    async def go(conn):
        with pytest.raises(ValueError, match="since"):
            await insights.build(conn, project, indexer.embedder, since="ontem")

    run_db(go)


def test_default_since_is_the_start_of_the_last_finished_wave(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        await store.put_handoff(conn, indexer, make_handoff(project, session_id="old", friction=["before"]), None)
        await conn.commit()  # created_at is the transaction's start: each step needs its own
        async with conn.transaction():
            wave = await store.create_document(conn, indexer, project=project, type="wave", status="done",
                                               body={"title": "w", "goal": "g"})
        await conn.commit()
        await store.put_handoff(conn, indexer, make_handoff(project, session_id="new", friction=["after"]), None)
        started = (await store.get_document(conn, wave))["created_at"]
        return started, await insights.build(conn, project, indexer.embedder)

    started, data = run_db(go)
    assert data["handoffs"] == 1 and data["since"] == started.isoformat()


def test_since_excludes_what_came_before(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        await store.put_handoff(conn, indexer, make_handoff(project, friction=["old"]), None)
        now = datetime.now(UTC)
        return (await insights.build(conn, project, indexer.embedder, since=now + timedelta(hours=1)),
                await insights.build(conn, project, indexer.embedder, since=(now - timedelta(hours=1)).isoformat()),
                await insights.build(conn, project, indexer.embedder))

    later, earlier, default = run_db(go)
    assert later["handoffs"] == 0 and earlier["handoffs"] == 1 and default["handoffs"] == 1
    assert later["since"] and default["since"] is None


def test_insights_endpoint_refuses_a_malformed_since_and_takes_a_date(client, project):
    bad = client.get(f"/api/projects/{project}/insights", params={"since": "ontem"})
    assert bad.status_code == 400 and "since" in bad.json()["error"]
    ok = client.get(f"/api/projects/{project}/insights", params={"since": "2026-11-01"})
    assert ok.status_code == 200 and ok.json()["since"].startswith("2026-11-01")
