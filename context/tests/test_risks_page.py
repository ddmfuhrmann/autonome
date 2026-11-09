import re

import pytest

from autonome_context import risks, store

from conftest import add_feature
from test_web import client  # noqa: F401  (the fixture)

CONFIG = """gates:
  - {name: wallet-tests, run: "true", when: ["src/wallet/**"]}
  - {name: lint, run: "true"}
"""


def _seed(run_db, indexer, project, yaml=CONFIG, language="en"):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        async with conn.transaction():
            await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": f"language: {language}\n{yaml}"})
            await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                        body={"title": "Money and rounding", "rule": "use cents"}, layers=["domain"])
            covered = await store.create_document(
                conn, indexer, project=project, type="risk", status="active", layers=["domain"],
                body={"title": "Double charge", "where": "checkout", "what_can_go_wrong": "charged twice",
                      "features": ["wallet"], "paths": ["src/wallet/**"], "level": "shows", "protection": "Tests run."})
            bare = await store.create_document(
                conn, indexer, project=project, type="risk", status="active",
                body={"title": "Leaked data", "where": "export", "what_can_go_wrong": "pii leaves",
                      "features": [], "paths": ["src/export/**"], "level": "decides", "protection": ""})
            await risks.record_escape(conn, indexer, project, "Charged twice in prod", "reported", ["src/wallet/a.py"], "1")
            await risks.record_escape(conn, indexer, project, "Export leaked an email", "reported", ["src/export/a.py"], "2")
        await conn.commit()
        return covered, bare
    return run_db(go)


def test_a_risk_shows_its_gate_and_its_convention_each_with_its_mark(client, project, run_db, indexer):  # noqa: F811
    _seed(run_db, indexer, project)
    page = client.get(f"/ui/p/{project}/risks").text
    items = dict(re.findall(r"<li>([^<·]+?) · <span[^>]*>([^<]+)</span></li>", page))
    assert items["wallet-tests"] == "deterministic"
    assert items["Money and rounding"] == "only the reviewer checks"


def test_a_convention_matched_only_by_the_risks_feature_is_a_reviewer_control(client, project, run_db, indexer):  # noqa: F811
    covered, bare = _seed(run_db, indexer, project)

    async def go(conn):
        async with conn.transaction():
            await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                        feature="wallet", body={"title": "Ledger entries", "rule": "append only"})
        return [await risks.coverage(conn, project, await store.get_document(conn, i)) for i in (covered, bare)]
    with_feature, without = run_db(go)
    assert {"kind": "convention", "name": "Ledger entries", "mark": "reviewer"} in [
        {k: c[k] for k in ("kind", "name", "mark")} for c in with_feature["controls"]]
    assert "Ledger entries" not in [c["name"] for c in without["controls"]]


def test_a_gate_that_starts_with_a_wildcard_does_not_cover_a_risk_by_prefix(client, project, run_db, indexer):  # noqa: F811
    # decision: `**/*.py` is not specific to the risk's paths, so it does not close the gap
    covered, bare = _seed(run_db, indexer, project, yaml='gates:\n  - {name: py, run: "true", when: ["**/*.py"]}\n')

    async def go(conn):
        return await risks.coverage(conn, project, await store.get_document(conn, bare))
    result = run_db(go)
    assert result["gap"] and result["controls"] == []
    assert not risks._globs_meet("**/*.py", "src/export/**")
    assert risks._globs_meet("src/export/*.py", "src/export/**")


def test_a_risk_with_no_matching_gate_shows_the_gap(client, project, run_db, indexer):  # noqa: F811
    covered, bare = _seed(run_db, indexer, project)

    async def go(conn):
        return [await risks.coverage(conn, project, await store.get_document(conn, i)) for i in (covered, bare)]
    with_gate, without = run_db(go)
    assert not with_gate["gap"] and without["gap"]
    # "lint" has no `when`: it covers the bare risk as a control, but it is not a matching gate
    assert [c["name"] for c in without["controls"]] == ["lint"]
    assert client.get(f"/ui/p/{project}/risks").text.count("Gap: no gate") == 1


def test_the_escapes_of_a_risk_show_and_those_of_another_do_not(client, project, run_db, indexer):  # noqa: F811
    covered, bare = _seed(run_db, indexer, project)
    page = client.get(f"/ui/p/{project}/risks").text
    marks = sorted((page.index('id="risk-%d"' % i), i) for i in (covered, bare)) + [(len(page), None)]
    blocks = {i: page[start:end] for (start, i), (end, _) in zip(marks, marks[1:])}
    block_a, block_b = blocks[covered], blocks[bare]
    assert "Charged twice in prod" in block_a and "Export leaked an email" not in block_a
    assert "Export leaked an email" in block_b and "Charged twice in prod" not in block_b


def test_editing_and_archiving_a_risk_work_with_plain_forms(client, project, run_db, indexer):  # noqa: F811
    covered, _ = _seed(run_db, indexer, project)
    res = client.post(f"/ui/p/{project}/risks/{covered}", data={
        "title": "Charged twice", "where": "pay", "what_can_go_wrong": "double debit", "level": "decides",
        "paths": "src/wallet/**\nsrc/pay/**"}, follow_redirects=False)
    assert res.status_code == 303
    doc = run_db(lambda c: store.get_document(c, covered))
    assert doc["version"] == 2 and doc["body"]["title"] == "Charged twice" and doc["body"]["level"] == "decides"
    assert doc["body"]["paths"] == ["src/wallet/**", "src/pay/**"] and doc["body"]["features"] == ["wallet"]
    assert client.post(f"/ui/p/{project}/risks/{covered}", data={"archive": "1"}, follow_redirects=False).status_code == 303
    assert run_db(lambda c: store.get_document(c, covered))["status"] == "archived"
    assert client.post(f"/ui/p/{project}/risks/{covered}", data={"title": "", "where": "x", "what_can_go_wrong": "y",
                                                                  "level": "shows", "paths": ""}).status_code == 400


@pytest.mark.parametrize("language, mine, other", [("en", "Already got past", "Já passou batido"),
                                                    ("pt-BR", "Já passou batido", "Already got past")])
def test_the_page_renders_in_one_language_only(client, project, run_db, indexer, language, mine, other):  # noqa: F811
    _seed(run_db, indexer, project, language=language)
    res = client.get(f"/ui/p/{project}/risks")
    assert res.status_code == 200 and mine in res.text and other not in res.text
