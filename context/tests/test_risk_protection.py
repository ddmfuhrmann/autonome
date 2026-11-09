import asyncio

import psycopg_pool
import pytest
from starlette.testclient import TestClient

from autonome_context import risks, services, store
from autonome_context.server import build_app

from test_escapes import _risk


@pytest.fixture
def client(db_url, indexer, monkeypatch):
    async def get():
        pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
        await pool.open()
        return pool, indexer

    monkeypatch.setattr(services, "get", get)
    with TestClient(build_app(), base_url="http://127.0.0.1:8765") as c:
        yield c


def test_a_risk_without_protection_is_stale_until_its_text_is_put(client, run_db, indexer, project):
    risk_id = run_db(lambda conn: _risk(conn, indexer, project))

    [stale] = client.get(f"/api/projects/{project}/risks/stale").json()
    assert stale["id"] == risk_id and stale["escapes"] == []
    assert {"title", "where", "what_can_go_wrong", "controls", "gap", "basis"} <= set(stale)

    put = client.put(f"/api/risks/{risk_id}/protection", json={"protection": "Checked by tests.", "basis": stale["basis"]})
    assert put.status_code == 200
    assert client.get(f"/api/projects/{project}/risks/stale").json() == []
    doc = run_db(lambda conn: store.get_document(conn, risk_id))
    assert doc["body"]["protection"] == "Checked by tests." and doc["version"] == 2


def test_a_new_escape_makes_the_risk_stale_again(client, run_db, indexer, project):
    risk_id = run_db(lambda conn: _risk(conn, indexer, project))
    [stale] = client.get(f"/api/projects/{project}/risks/stale").json()
    client.put(f"/api/risks/{risk_id}/protection", json={"protection": "ok", "basis": stale["basis"]})

    run_db(lambda conn: risks.record_escape(conn, indexer, project, "Got past", "reported", ["src/wallet/a.py"], "1"))

    [again] = client.get(f"/api/projects/{project}/risks/stale").json()
    assert again["escapes"] == [{"title": "Got past", "source": "reported"}]


def test_the_protection_endpoint_refuses_bad_bodies_and_unknown_risks(client, run_db, indexer, project):
    risk_id = run_db(lambda conn: _risk(conn, indexer, project))
    url = f"/api/risks/{risk_id}/protection"

    assert client.put(url, json={"protection": "x"}).status_code == 400
    assert client.put(url, json={"protection": "x" * 501, "basis": "b"}).status_code == 400
    assert client.put("/api/risks/999999999/protection", json={"protection": "x", "basis": "b"}).status_code == 404


def test_a_new_gate_over_the_risk_makes_it_stale_again_and_the_old_basis_no_longer_matches(client, run_db, indexer, project):
    risk_id = run_db(lambda conn: _risk(conn, indexer, project))
    [before] = client.get(f"/api/projects/{project}/risks/stale").json()
    assert before["gap"] is True
    client.put(f"/api/risks/{risk_id}/protection", json={"protection": "ok", "basis": before["basis"]})
    assert client.get(f"/api/projects/{project}/risks/stale").json() == []

    async def add_gate(conn):
        async with conn.transaction():
            await store.create_document(conn, indexer, project=project, type="gate_config", status="active",
                                        body={"yaml": 'gates:\n  - {name: wallet-tests, run: "true", when: ["src/wallet/**"]}\n'})
    run_db(add_gate)

    [after] = client.get(f"/api/projects/{project}/risks/stale").json()
    assert after["id"] == risk_id and after["gap"] is False and after["basis"] != before["basis"]
    assert [c["name"] for c in after["controls"]] == ["wallet-tests"]
