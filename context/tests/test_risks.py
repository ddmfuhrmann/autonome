import dataclasses
import asyncio
import json

import psycopg_pool
import pytest

from autonome_context import risks, rules, server, services, store

from conftest import FakeEmbedder

EMBEDDER = FakeEmbedder()


@pytest.fixture
def call(db_url, indexer, monkeypatch):
    """Calls an MCP tool through the server, so the argument schema is checked."""
    def run(tool, **args):
        async def go():
            pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
            await pool.open()

            async def get():
                return pool, indexer

            monkeypatch.setattr(services, "get", get)
            try:
                result = await server.mcp.call_tool(tool, args)
                items = [json.loads(c.text) for c in result.content]
                return items if tool.endswith("_get") else items[0]
            finally:
                await pool.close()

        return asyncio.run(go())

    return run


def _args(project, **over):
    return {"project": project, "title": "Money moves twice", "where": "checkout",
            "what_can_go_wrong": "a customer is charged twice", "features": ["wallet"], "paths": ["src/wallet/**"],
            "level": "shows", **over}


async def _wallet(conn, project):
    await store.resolve_feature(conn, EMBEDDER, project, "wallet", "balance of the wallet ledger")


async def _risks(conn, project):
    return await store.list_documents(conn, project, type="risk")


def test_risk_propose_creates_a_proposed_risk_and_only_the_human_activates_it(call, run_db, project):
    run_db(lambda conn: _wallet(conn, project))

    r = call("risk_propose", **_args(project))

    assert r["status"] == "proposed"
    [doc] = run_db(lambda conn: _risks(conn, project))
    assert doc["status"] == "proposed" and doc["body"]["level"] == "shows" and doc["body"]["protection"] == ""

    async def go(conn, actor):
        return await rules.transition(conn, r["risk_id"], "active", actor)

    for actor in ("agent", "runner"):
        with pytest.raises(rules.Forbidden):
            run_db(lambda conn: go(conn, actor))
    assert run_db(lambda conn: go(conn, "human"))["status"] == "active"
    assert rules.allowed("risk", "active", "archived", "human")
    assert not rules.allowed("risk", "active", "archived", "agent")


@pytest.mark.parametrize("over, message", [
    ({"title": "  "}, "title is required"),
    ({"title": "bad\x00title"}, "control characters"),
    ({"where": "x" * 501}, "at most 500"),
    ({"what_can_go_wrong": ""}, "what_can_go_wrong is required"),
    ({"features": ["ghost"]}, "not in the catalog: ghost"),
    ({"paths": [""]}, "path is required"),
    ({"paths": [f"src/{i}/**" for i in range(31)]}, "at most 30"),
])
def test_a_bad_risk_is_refused_with_a_message_and_nothing_is_created(call, run_db, project, over, message):
    run_db(lambda conn: _wallet(conn, project))

    r = call("risk_propose", **_args(project, **over))

    assert message in r["error"]
    assert run_db(lambda conn: _risks(conn, project)) == []


def test_a_risk_with_an_unknown_level_is_refused_by_the_rule_and_the_tool_schema_and_nothing_is_created(
        call, run_db, project, indexer):
    run_db(lambda conn: _wallet(conn, project))
    args = _args(project, level="x")

    async def propose(conn):
        return await risks.propose(conn, indexer, project, **{k: v for k, v in args.items() if k != "project"})

    with pytest.raises(rules.Forbidden, match="level must be one of"):
        run_db(propose)
    with pytest.raises(Exception, match="decides"):
        call("risk_propose", **args)
    assert run_db(lambda conn: _risks(conn, project)) == []


async def _active(conn, indexer, project, **body):
    base = {"title": "t", "where": "w", "what_can_go_wrong": "x", "features": [], "paths": [], "level": "decides",
            "protection": ""}
    doc_id = await store.create_document(conn, indexer, project=project, type="risk", status="active",
                                         body={**base, **body})
    return doc_id


def test_risks_for_matches_by_glob_and_feature_and_skips_other_projects_and_archived(run_db, project, indexer):
    async def go(conn):
        await _wallet(conn, project)
        by_path = await _active(conn, indexer, project, title="path", paths=["src/wallet/**"])
        by_feature = await _active(conn, indexer, project, title="feature", features=["wallet"])
        await _active(conn, indexer, project, title="unrelated", paths=["docs/*"])
        archived = await _active(conn, indexer, project, title="old", paths=["src/wallet/**"])
        await store.set_status(conn, archived, "archived")
        await _active(conn, indexer, project + "-other", title="other", paths=["src/wallet/**"])
        proposed = await store.create_document(
            conn, indexer, project=project, type="risk", status="proposed",
            body={"title": "p", "where": "w", "what_can_go_wrong": "x", "features": [], "paths": ["src/wallet/**"]})
        assert proposed
        got_path = await risks.risks_for(conn, project, paths=["src/wallet/ledger.py"])
        got_feature = await risks.risks_for(conn, project, features=["wallet"])
        none = await risks.risks_for(conn, project, paths=["README.md"], features=["other"])
        return by_path, by_feature, got_path, got_feature, none

    by_path, by_feature, got_path, got_feature, none = run_db(go)
    assert [d["id"] for d in got_path] == [by_path]
    assert [d["id"] for d in got_feature] == [by_feature]
    assert none == []


def test_risks_get_returns_only_the_active_risks_of_the_project(call, run_db, project, indexer):
    async def go(conn):
        mine = await _active(conn, indexer, project, title="mine")
        await _active(conn, indexer, project + "-other", title="other")
        return mine

    mine = run_db(go)

    got = call("risks_get", project=project)

    assert [(r["id"], r["title"]) for r in got] == [(mine, "mine")]


def test_migrate_legacy_proposes_one_risk_per_feature_once_and_drops_the_keys(run_db, project, indexer, monkeypatch):
    from conftest import add_feature

    async def only_this(conn):
        return [project]

    monkeypatch.setattr(store, "list_projects", only_this)
    legacy = ("gates:\n  - {name: test, run: 'true'}\nhold_before_merge: {features: [billing]}\n"
              "review_after_merge: {features: [wallet*, ghost]}\n")

    async def go(conn):
        await add_feature(conn, project, "wallet", "money in and out of an account")
        await add_feature(conn, project, "wallet-ui", "the wallet screens")
        await add_feature(conn, project, "links", "short links")
        await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": legacy})
        await conn.commit()
        first = await risks.migrate_legacy(conn)
        second = await risks.migrate_legacy(conn)
        docs = await store.list_documents(conn, project, type="risk", limit=None)
        cfg = await store.latest_of_type(conn, project, "gate_config")
        return first, second, docs, cfg

    first, second, docs, cfg = run_db(go)
    assert (first, second) == (2, 0)
    assert sorted(d["body"]["title"] for d in docs) == ["wallet", "wallet-ui"]
    wallet = next(d for d in docs if d["body"]["title"] == "wallet")
    assert wallet["status"] == "proposed" and wallet["body"]["level"] == "shows"
    assert wallet["body"]["where"] == "money in and out of an account" and wallet["body"]["features"] == ["wallet"]
    assert wallet["body"]["what_can_go_wrong"] == "A definir pelo humano"
    assert "hold_before_merge" not in cfg["body"]["yaml"] and "review_after_merge" not in cfg["body"]["yaml"]
    assert "name: test" in cfg["body"]["yaml"] and cfg["version"] == 2


def test_migrate_legacy_logs_what_it_drops_and_still_clears_the_keys_when_no_pattern_matches(
        run_db, project, indexer, monkeypatch, caplog):
    import logging

    from conftest import add_feature

    async def only_this(conn):
        return [project]

    monkeypatch.setattr(store, "list_projects", only_this)
    legacy = ("gates:\n  - {name: test, run: 'true'}\nhold_before_merge: {features: [billing]}\n"
              "review_after_merge: {features: [ghost*, phantom]}\n")

    async def go(conn):
        await add_feature(conn, project, "links", "short links")
        await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": legacy})
        await conn.commit()
        n = await risks.migrate_legacy(conn)
        docs = await store.list_documents(conn, project, type="risk", limit=None)
        cfg = await store.latest_of_type(conn, project, "gate_config")
        return n, docs, cfg

    with caplog.at_level(logging.WARNING, logger=risks.log.name):
        n, docs, cfg = run_db(go)

    assert n == 0 and docs == []
    assert "hold_before_merge" not in cfg["body"]["yaml"] and "review_after_merge" not in cfg["body"]["yaml"]
    assert "name: test" in cfg["body"]["yaml"] and cfg["version"] == 2
    text = caplog.text
    assert "ghost*" in text and "phantom" in text and "billing" in text


def test_migrate_legacy_with_only_hold_before_merge_saves_a_clean_config_and_logs_the_hold(
        run_db, project, indexer, monkeypatch, caplog):
    import logging

    from conftest import add_feature

    async def only_this(conn):
        return [project]

    monkeypatch.setattr(store, "list_projects", only_this)
    legacy = "gates:\n  - {name: test, run: 'true'}\nhold_before_merge: {features: [links]}\n"

    async def go(conn):
        await add_feature(conn, project, "links", "short links")
        await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": legacy})
        await conn.commit()
        n = await risks.migrate_legacy(conn)
        docs = await store.list_documents(conn, project, type="risk", limit=None)
        cfg = await store.latest_of_type(conn, project, "gate_config")
        return n, docs, cfg

    with caplog.at_level(logging.WARNING, logger=risks.log.name):
        n, docs, cfg = run_db(go)

    assert n == 0 and docs == []
    assert "hold_before_merge" not in cfg["body"]["yaml"] and "name: test" in cfg["body"]["yaml"]
    assert cfg["version"] == 2
    assert "hold_before_merge features dropped" in caplog.text and "links" in caplog.text


def test_migrate_legacy_logs_and_leaves_an_invalid_yaml_config_alone(run_db, project, indexer, monkeypatch, caplog):
    import logging

    async def only_this(conn):
        return [project]

    monkeypatch.setattr(store, "list_projects", only_this)
    broken = "gates: [\nhold_before_merge: {features: [links]}\n"

    async def go(conn):
        await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": broken})
        await conn.commit()
        n = await risks.migrate_legacy(conn)
        return n, await store.latest_of_type(conn, project, "gate_config")

    with caplog.at_level(logging.WARNING, logger=risks.log.name):
        n, cfg = run_db(go)

    assert n == 0 and cfg["version"] == 1 and cfg["body"]["yaml"] == broken
    assert "not valid YAML" in caplog.text


def test_enqueue_task_and_the_api_never_read_review_flags(db_url, indexer, monkeypatch, run_db, project):
    from starlette.testclient import TestClient

    from conftest import add_feature

    async def get():
        pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
        await pool.open()
        return pool, indexer

    legacy = "hold_before_merge: {features: [wallet]}\nreview_after_merge: {features: [wallet]}\n"

    async def setup(conn):
        await add_feature(conn, project, "wallet", "money in and out of an account")
        await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": legacy})
        await conn.commit()
        return await store.enqueue_task(conn, indexer, project, title="Fix wallet", spec="red", feature="wallet",
                                        source="schedule:a")

    direct = run_db(setup)
    monkeypatch.setattr(services, "get", get)
    with TestClient(server.build_app(), base_url="http://127.0.0.1:8765") as c:
        via_api = c.post(f"/api/projects/{project}/tasks",
                         json={"title": "Fix wallet again", "spec": "red", "feature": "wallet", "source": "schedule:b"}).json()

    assert not hasattr(store, "review_flags")
    for queued in (direct, via_api):
        task = run_db(lambda conn, i=queued["task_id"]: store.get_document(conn, i))
        assert task["body"]["after_merge"] is False and "hold_before_merge" not in task["body"]


def test_start_migration_failure_is_logged_and_does_not_stop_the_context(db_url, monkeypatch, caplog):
    async def boom(conn):
        raise RuntimeError("legacy exploded")

    monkeypatch.setattr(services, "settings", dataclasses.replace(services.settings, database_url=db_url))
    monkeypatch.setattr(risks, "migrate_legacy", boom)
    asyncio.run(server._migrate_legacy())
    assert "migrate_legacy failed" in caplog.text


def test_migrate_legacy_moves_on_hold_tasks_back_to_pending_with_a_note(run_db, project, indexer, monkeypatch):
    async def only_this(conn):
        return [project]

    monkeypatch.setattr(store, "list_projects", only_this)

    async def go(conn):
        tid = await store.create_document(conn, indexer, project=project, type="task", status="on_hold",
                                          body={"title": "t", "spec": "s", "hold_before_merge": True})
        await conn.commit()
        await risks.migrate_legacy(conn)
        return await store.get_document(conn, tid)

    task = run_db(go)
    assert task["status"] == "pending" and task["version"] == 2
    assert "on_hold" in task["body"]["migration_note"] and "hold_before_merge" not in task["body"]


def test_migrate_legacy_twice_leaves_the_task_pending_at_version_2(run_db, project, indexer, monkeypatch):
    async def only_this(conn):
        return [project]

    monkeypatch.setattr(store, "list_projects", only_this)

    async def go(conn):
        tid = await store.create_document(conn, indexer, project=project, type="task", status="on_hold",
                                          body={"title": "t", "spec": "s"})
        await conn.commit()
        await risks.migrate_legacy(conn)
        await risks.migrate_legacy(conn)
        return await store.get_document(conn, tid)

    task = run_db(go)
    assert task["status"] == "pending" and task["version"] == 2


def test_the_queue_and_approvals_show_no_hold_before_merge_after_the_migration(
        db_url, indexer, monkeypatch, run_db, project):
    from starlette.testclient import TestClient

    async def get():
        pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
        await pool.open()
        return pool, indexer

    async def only_this(conn):
        return [project]

    async def setup(conn):
        tid = await store.create_document(conn, indexer, project=project, type="task", status="on_hold",
                                          body={"title": "Waiting task", "spec": "s"})
        await conn.commit()
        return tid

    tid = run_db(setup)
    monkeypatch.setattr(services, "get", get)
    monkeypatch.setattr(store, "list_projects", only_this)
    from autonome_context import web

    assert "hold_before_merge" not in web.QUEUE_KINDS and "hold_before_merge" not in web.BLOCKING
    with TestClient(server.build_app(), base_url="http://127.0.0.1:8765") as c:
        before = c.get(f"/ui/p/{project}/approvals").text
        assert "g-hold-before-merge" not in before and "Waiting task" not in before
        run_db(risks.migrate_legacy)
        for page in ("approvals", "queue", f"approvals?kind=hold_before_merge"):
            text = c.get(f"/ui/p/{project}/{page}").text
            assert "g-hold-before-merge" not in text and "Espera antes do merge" not in text
            assert "Hold before merge" not in text and "held</span>" not in text
        assert "Waiting task" in c.get(f"/ui/p/{project}/queue").text
    assert run_db(lambda conn: store.get_document(conn, tid))["status"] == "pending"
