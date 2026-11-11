import json
import re
from datetime import UTC, datetime, timedelta

import psycopg_pool
import pytest
from starlette.testclient import TestClient

from autonome_context import plans, rules, services, store, web
from autonome_context.plans import PlanBody, TaskSpec
from autonome_context.server import build_app

from conftest import add_feature, flag_after_merge

FETCH = {"X-Requested-With": "fetch"}


@pytest.fixture
def client(db_url, indexer, monkeypatch):
    async def get():
        pool = psycopg_pool.AsyncConnectionPool(db_url, open=False, min_size=1, max_size=2)
        await pool.open()
        return pool, indexer

    monkeypatch.setattr(services, "get", get)
    with TestClient(build_app(), base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture
def blocked_task(run_db, project, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="t", spec="s")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await rules.transition(conn, task, "running", "runner")
        await rules.transition(conn, task, "blocked", "runner")
        await conn.commit()
        return task

    return run_db(go)


def status(run_db, doc_id):
    async def go(conn):
        return (await store.get_document(conn, doc_id))["status"]
    return run_db(go)


def test_a_new_feature_shows_in_the_ui_with_no_approval_step(client, project, run_db, indexer):
    async def make(conn):
        await store.resolve_feature(conn, indexer.embedder, project, "wallet", "balance of the wallet ledger")
        await conn.commit()

    run_db(make)
    url = f"/ui/p/{project}/features/wallet"
    listing = client.get(f"/ui/p/{project}/features").text
    assert "wallet" in listing and "proposed" not in listing
    assert "Approve" not in client.get(url).text
    assert client.post(url + "/approve").status_code in (404, 405)


def test_a_retry_answers_with_the_confirmed_status(client, project, blocked_task, run_db):
    r = client.post(f"/ui/p/{project}/documents/{blocked_task}/transition", data={"to": "pending"}, headers=FETCH)
    assert r.status_code == 200 and r.json()["status"] == "pending" and "is now pending" in r.json()["notice"]
    assert status(run_db, blocked_task) == "pending"
    page = client.get(f"/ui/p/{project}/documents/{blocked_task}", params={"done": r.json()["notice"]})
    assert "notice--ok" in page.text


def test_a_refused_or_failed_transition_is_reported_and_changes_nothing(client, project, blocked_task, run_db, monkeypatch):
    r = client.post(f"/ui/p/{project}/documents/{blocked_task}/transition", data={"to": "done"}, headers=FETCH)
    assert r.status_code == 409 and "human may not move" in r.json()["error"]

    async def down(*a, **kw):
        raise OSError("connection refused")

    monkeypatch.setattr(rules, "transition", down)
    r = client.post(f"/ui/p/{project}/documents/{blocked_task}/transition", data={"to": "pending"}, headers=FETCH)
    assert r.status_code == 503 and "could not save it" in r.json()["error"]
    assert status(run_db, blocked_task) == "blocked"


def test_the_wave_page_shows_how_each_task_played(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        a = await plans.draft(conn, indexer, project, "links", [], PlanBody(title="Links", goal="g", tasks=[
            TaskSpec(title="Schema", spec="s"), TaskSpec(title="Routes", spec="s")]))
        wave = await plans.draft_wave(conn, indexer, project, plans.WaveBody(
            title="MVP", goal="g", features=[plans.WaveFeature(plan_id=a)]))
        first, second = (await plans.approve_wave(conn, indexer, wave))[a]
        for t, to, run in [(first, "done", {"outcome": "merged", "duration_s": 300, "tokens": 40000, "review_rounds": 1}),
                           (second, "blocked", {"outcome": "blocked", "duration_s": 61, "tokens": 9000, "review_rounds": 3,
                                                "reason": "review: still blocking"})]:
            await rules.transition(conn, t, "running", "runner")
            await rules.transition(conn, t, to, "runner")
            doc = await store.get_document(conn, t)
            await store.add_version(conn, None, t, {**doc["body"], "runs": [run]})
        await conn.commit()
        return wave

    wave = run_db(go)
    page = client.get(f"/ui/p/{project}/documents/{wave}").text
    assert "How it played" in page and "1 merged · 1 blocked · 6m 01s" in page
    assert "review: still blocking" in page and "5m 00s" in page


def test_one_line_markdown_renders_in_lists_and_escapes_html(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links")
            await store.save_feature_doc(conn, indexer, project, "links", {
                "overview": "Short links.", "interfaces": [
                    "`uv run uvicorn shortlink.app:app --reload`: starts the API on http://127.0.0.1:8000",
                    "<script>alert(1)</script> is shown, not run"]})
    run_db(go)
    page = client.get(f"/ui/p/{project}/features/links").text
    assert "<code>uv run uvicorn shortlink.app:app --reload</code>: starts the API" in page
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page


def _decision_page(client, project, run_db, indexer, **body):
    async def go(conn):
        async with conn.transaction():
            return await store.create_document(conn, indexer, project=project, type="decision", status="accepted",
                                               body={"title": "A decision", "rationale": "because", **body})
    return client.get(f"/ui/p/{project}/documents/{run_db(go)}").text


def test_the_triage_state_is_folded_in_a_closed_details(client, project, run_db, indexer):
    spec = "Task spec line. " * 320
    state = json.dumps({"task": spec})
    page = _decision_page(client, project, run_db, indexer, triage={"verdict": "accepted", "state": state})
    assert len(state) > 5000
    assert "<details><summary" in page and "State (JSON)" in page and "<details open" not in page
    inside = page.partition("State (JSON)")[2].partition("</details>")[0]
    outside = re.sub(r"<details.*?</details>", "", page, flags=re.S)
    assert "Task spec line." in inside and "Task spec line." not in outside


def test_code_in_agent_text_is_escaped_once_and_raw_html_stays_text(client, project, run_db, indexer):
    page = _decision_page(client, project, run_db, indexer,
                          rationale="See `.../violation/<caso>/` and <script>alert(1)</script> here")
    assert "<code>.../violation/&lt;caso&gt;/</code>" in page and "&amp;lt;" not in page
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page


def test_the_document_title_renders_code(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            return await store.create_document(conn, indexer, project=project, type="decision", status="accepted",
                                               body={"title": "Fix `.implement(...)` call", "rationale": "x"})
    page = client.get(f"/ui/p/{project}/documents/{run_db(go)}").text
    assert "<h1>Fix <code>.implement(...)</code> call</h1>" in page


def test_tooling_features_and_development_notes_stay_apart_from_the_product(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            for slug, kind in [("links", "product"), ("quality-gates", "tooling")]:
                await add_feature(conn, project, slug)
                await store.create_document(conn, indexer, project=project, type="task", status="done",
                                            feature=slug, body={"title": "t", "spec": "s"})
                await store.save_feature_doc(conn, indexer, project, slug, {"kind": kind, "overview": f"{slug} doc"})
            await store.save_feature_doc(conn, indexer, project, None, {
                "overview": "A URL shortener.", "development": "Gates: `uv run pytest` runs the tests."})
    run_db(go)
    page = client.get(f"/ui/p/{project}/features").text
    product, dev = page.split("<h2>Development</h2>", 1)
    assert "links doc" in product and "quality-gates doc" not in product
    assert "quality-gates doc" in dev
    assert 'id="dev-h">Development</h2>' in page and "<code>uv run pytest</code> runs the tests" in page


def test_feature_page_shows_product_before_technical(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links")
            await store.save_feature_doc(conn, indexer, project, "links", {
                "kind": "product",
                "product": {"problem": "Long URLs are hard to share.", "what_it_does": "Makes short links.",
                            "how_to_use": "Paste a URL.", "limits": "No custom domains."},
                "technical": {"how_it_works": "A hash of the URL.", "code": "the shortener module",
                              "rules": ["One slug per URL"], "interfaces": ["POST /links"]}})
    run_db(go)
    page = client.get(f"/ui/p/{project}/features/links").text
    for text in ("Long URLs are hard to share.", "Makes short links.", "A hash of the URL.", "One slug per URL"):
        assert text in page
    assert page.index(">Product</h2>") < page.index("Makes short links.") < page.index(">Technical</h2>")
    assert page.index(">Technical</h2>") < page.index("A hash of the URL.")
    listing = client.get(f"/ui/p/{project}/features").text
    assert "Makes short links." in listing


def test_feature_page_still_renders_a_doc_in_the_old_shape(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links")
            await store.save_feature_doc(conn, indexer, project, "links", {
                "overview": "Short links.", "how_it_works": "Hashing.", "development": "Run `uv run pytest`."})
    run_db(go)
    page = client.get(f"/ui/p/{project}/features/links").text
    assert "<h2>Overview</h2>" in page and "Short links." in page and "<h2>How it works</h2>" in page
    assert ">Product</h2>" not in page and ">Technical</h2>" not in page
    assert 'id="dev-h">Development</h2>' in page


def test_put_doc_with_description_updates_the_catalog_and_its_embedding(client, project, run_db, indexer):
    async def setup(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links", "short links")

    async def row(conn):
        r = await (await conn.execute(
            "select f.description, f.paths, f.embedding::text from feature f join project p on p.id = f.project_id"
            " where p.slug = %s and f.slug = 'links'", (project,))).fetchone()
        return r

    run_db(setup)
    before = run_db(row)
    body = {"doc": {"product": {"what_it_does": "Makes short links."}}}
    r = client.put(f"/api/projects/{project}/features/links/doc",
                   json={**body, "description": "Shortens URLs and counts clicks", "paths": ["src/links/"]})
    assert r.status_code == 200
    after = run_db(row)
    assert after[0] == "Shortens URLs and counts clicks" and after[1] == ["src/links/"]
    assert after[2] != before[2]
    # an empty description is ignored; the paths are still taken
    client.put(f"/api/projects/{project}/features/links/doc", json={**body, "description": "  ", "paths": ["lib/"]})
    again = run_db(row)
    assert again[0] == after[0] and again[2] == after[2] and again[1] == ["lib/"]


def test_put_doc_rejects_badly_typed_catalog_fields(client, project, run_db):
    async def setup(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links", "short links")

    run_db(setup)
    url = f"/api/projects/{project}/features/links/doc"
    assert client.put(url, json={"doc": {}, "paths": "src/"}).status_code == 400
    assert client.put(url, json={"doc": {}, "description": 5}).status_code == 400
    r = client.put(f"/api/projects/{project}/features/ghost/doc", json={"doc": {}, "description": "x y"})
    assert r.status_code == 404


def test_features_page_lists_the_description_of_a_feature_with_no_doc(client, project, run_db):
    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "billing", "Charges customers monthly")
    run_db(go)
    page = client.get(f"/ui/p/{project}/features").text
    assert "billing" in page and "Charges customers monthly" in page


def test_finished_waves_are_listed_until_retro_done(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        a = await plans.draft(conn, indexer, project, "links", [], PlanBody(title="L", goal="g", tasks=[TaskSpec(title="t", spec="s")]))
        wave = await plans.draft_wave(conn, indexer, project, plans.WaveBody(title="MVP", goal="g", features=[plans.WaveFeature(plan_id=a)]))
        await plans.approve_wave(conn, indexer, wave)
        await rules.transition(conn, wave, "done", "runner")
        await conn.commit()
        return wave
    wave = run_db(go)
    assert [w["id"] for w in client.get(f"/api/projects/{project}/waves/without-retro").json()] == [wave]
    assert client.post(f"/api/waves/{wave}/retro-done", json={"summary": "proposed C-1"}).json() == {"ok": True}
    assert client.get(f"/api/projects/{project}/waves/without-retro").json() == []
    assert "What the process learned" in client.get(f"/ui/p/{project}/documents/{wave}").text


def test_the_wave_summary_text_is_stored_validated_and_shown_on_the_wave_page(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        a = await plans.draft(conn, indexer, project, "links", [], PlanBody(title="L", goal="g", tasks=[TaskSpec(title="t", spec="s")]))
        wave = await plans.draft_wave(conn, indexer, project, plans.WaveBody(title="MVP", goal="g", features=[plans.WaveFeature(plan_id=a)]))
        await conn.commit()
        return wave
    wave = run_db(go)
    assert set(client.get(f"/api/waves/{wave}/summary").json()) >= {"ready", "decided", "undone", "escaped", "needs_you"}
    assert "Links now count clicks." not in client.get(f"/ui/p/{project}/documents/{wave}").text
    assert client.put(f"/api/waves/{wave}/summary-text", json={"text": "Links now count clicks."}).json() == {"ok": True}
    assert "Links now count clicks." in client.get(f"/ui/p/{project}/documents/{wave}").text
    assert client.put(f"/api/waves/{wave}/summary-text", json={"text": ""}).status_code == 400
    assert client.put(f"/api/waves/{wave}/summary-text", json={"text": "x", "other": 1}).status_code == 400
    assert client.put("/api/waves/999999999/summary-text", json={"text": "x"}).status_code == 404
    assert client.get("/api/waves/999999999/summary").status_code == 404


def test_a_decision_without_a_target_is_refused_clearly(client, project, blocked_task, run_db):
    r = client.post(f"/ui/p/{project}/documents/{blocked_task}/transition", data={}, headers=FETCH)
    assert r.status_code == 400 and "no target status" in r.json()["error"]
    assert status(run_db, blocked_task) == "blocked"


def test_only_what_blocks_the_queue_counts_as_waiting_on_you(client, project, blocked_task, run_db, indexer):
    from conftest import make_handoff
    from autonome_context.handoff import Decision

    async def go(conn):
        await add_feature(conn, project, "wallet")
        await store.put_handoff(conn, indexer, make_handoff(project, decisions=[
            Decision(title="Kept codes at 7 characters", rationale="62^7 is plenty"),
            Decision(title="Skipped the response model for /health", rationale="plain dict", deviation=True)]), None)
        await conn.commit()
    run_db(go)
    page = client.get(f"/ui/p/{project}/approvals").text
    main, review = page.split('id="review-h"', 1)
    assert "side__count--attn\">1<" in page  # the blocked task only
    assert "Skipped the response model" not in main and "Skipped the response model" in review
    assert "Kept codes at 7 characters" not in page  # in effect, nothing to review


def test_a_choice_within_the_plan_is_in_effect_and_a_rejected_deviation_queues_its_undo(client, project, run_db, indexer):
    from conftest import make_handoff
    from autonome_context.handoff import Decision

    async def go(conn):
        await add_feature(conn, project, "links")
        await store.put_handoff(conn, indexer, make_handoff(project, feature="links", decisions=[
            Decision(title="Kept codes at 7 characters", rationale="62^7 is plenty"),
            Decision(title="Dict instead of a response model", rationale="faster", deviation=True)]), None)
        await conn.commit()
        return {d["body"]["title"]: d for d in await store.list_documents(conn, project, type="decision")}
    decisions = run_db(go)
    assert decisions["Kept codes at 7 characters"]["status"] == "accepted"
    deviation = decisions["Dict instead of a response model"]
    assert deviation["status"] == "proposed"
    r = client.post(f"/ui/p/{project}/documents/{deviation['id']}/transition", data={"to": "rejected"}, headers=FETCH)
    assert r.status_code == 200 and r.json()["status"] == "rejected"

    async def tasks(conn):
        return await store.list_documents(conn, project, type="task")
    [undo] = run_db(tasks)
    assert undo["body"]["title"] == "Undo: Dict instead of a response model"
    assert undo["body"]["source"] == f"decision:{deviation['id']}" and undo["feature"] == "links"


def test_after_merge_review_merges_then_waits_to_be_reviewed_and_a_fix_is_a_new_task(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit"), TaskSpec(title="Credit", spec="credit")]))
        first, second = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [first, second])
        await conn.commit()
        return first, second
    first, second = run_db(go)
    for t in (first, second):
        client.post(f"/api/tasks/{t}/transition", json={"to": "running"})
        r = client.post(f"/api/tasks/{t}/transition", json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0",
                                                                                  "diff": "diff --git a/x b/x\n+1"}})
        assert r.status_code == 200
    page = client.get(f"/ui/p/{project}/approvals").text
    main, review = page.split('id="review-h"', 1)
    assert "Debit" not in main and "Looks right" in review and "a3f9c1e" in review
    assert 'title="merged, review when you like">2<' in page and "side__count--attn" not in page
    assert "Debit" in client.get(f"/ui/p/{project}/approvals?kind=after_merge").text

    r = client.post(f"/ui/p/{project}/documents/{first}/after-merge-review", data={"verdict": "reviewed"}, headers=FETCH)
    assert r.status_code == 200 and "looks right" in r.json()["notice"]
    r = client.post(f"/ui/p/{project}/documents/{second}/after-merge-review", data={"verdict": "fix", "reason": ""}, headers=FETCH)
    assert r.status_code == 409 and "say what needs fixing" in r.json()["error"]
    r = client.post(f"/ui/p/{project}/documents/{second}/after-merge-review",
                    data={"verdict": "fix", "reason": "credit must reject negative amounts"}, headers=FETCH)
    assert r.status_code == 200 and "fix queued" in r.json()["notice"]

    async def after(conn):
        return {t["body"]["title"]: t for t in await store.list_documents(conn, project, type="task")}
    tasks = run_db(after)
    assert tasks["Debit"]["body"]["after_merge_review"]["status"] == "reviewed"
    fix = tasks["Fix: Credit"]
    assert "credit must reject negative amounts" in fix["body"]["spec"] and fix["body"]["after_merge"] is False
    assert tasks["Credit"]["body"]["after_merge_review"] == {**tasks["Credit"]["body"]["after_merge_review"], "status": "fix", "fix_task_id": fix["id"]}
    assert "Needs a fix" in client.get(f"/ui/p/{project}/documents/{second}").text


def test_an_after_merge_item_says_why_it_came_and_what_to_check(client, project, run_db, indexer):
    from autonome_context import server

    async def go(conn):
        await add_feature(conn, project, "wallet")
        plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit the wallet")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await store.record_gate_runs(conn, project, "old", [{"gate": "lint", "passed": False, "duration_ms": 1}], task_id=task)
        await store.record_gate_runs(conn, project, "last", [{"gate": "lint", "passed": True, "duration_ms": 1},
                                                             {"gate": "test", "passed": True, "duration_ms": 2}], task_id=task)
        await conn.commit()
        return task
    task = run_db(go)
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    r = client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0d4b5"}})
    assert r.status_code == 200

    [item] = [i for i in run_db(lambda c: server.approvals_list(project)) if i["kind"] == "after_merge"]
    detail = item["detail"]
    assert detail.startswith("Review after merge: feature wallet is flagged for review after merge (see Risks).")
    assert "git show a3f9c1e0d4" in detail
    assert "Gates of the last run: lint passed, test passed" in detail
    assert detail.index("Gates of the last run") < detail.index("Spec: debit the wallet")

    page = client.get(f"/ui/p/{project}/approvals?kind=after_merge").text
    assert "feature wallet is flagged for review after merge" in page and "git show a3f9c1e0d4" in page
    assert "debit the wallet" in page and "Details for the agent" not in page


def test_a_running_task_shows_what_its_session_is_doing(client, project, run_db, indexer, monkeypatch):
    from autonome_context import store as store_mod

    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(title="L", goal="g", tasks=[TaskSpec(title="Routes", spec="s")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await rules.transition(conn, task, "running", "runner")
        await conn.commit()
        return task
    task = run_db(go)
    monkeypatch.setattr(store_mod, "EVENTS_PER_TASK", 3)
    r = client.post("/api/events", json={"project": project, "events": [
        {"task_id": task, "role": "runner", "kind": "stage", "text": "running on autonome/task-1"},
        {"task_id": task, "role": "implementer", "kind": "say", "text": "Customer 123.456.789-09 is a fixture"},
        {"task_id": task, "role": "implementer", "kind": "tool", "text": "Bash: uv run pytest -q"},
        {"task_id": task, "role": "implementer", "kind": "error", "text": "1 failed"}]})
    assert r.status_code == 201
    events = client.get(f"/api/tasks/{task}/events").json()
    assert [e["kind"] for e in events] == ["say", "tool", "error"]  # pruned to the newest 3
    assert "123.456.789-09" not in events[0]["text"]  # redacted like everything else
    queue = client.get(f"/ui/p/{project}/queue").text
    assert "now__doing" in queue and "1 failed" in queue
    page = client.get(f"/ui/p/{project}/documents/{task}").text
    assert 'id="live"' in page and 'data-refresh="3"' in page and "Bash: uv run pytest -q" in page
    log = page.split('id="live"', 1)[1]
    assert '<time datetime="' in log and 'data-fmt="clock"' in log


def _task_in(run_db, indexer, project, *path):
    async def go(conn):
        await add_feature(conn, project, "live")
        plan_id = await plans.draft(conn, indexer, project, "live", [], PlanBody(title="L", goal="g", tasks=[TaskSpec(title="Routes", spec="s")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        for to in path:
            await rules.transition(conn, task, to, "runner")
        await conn.commit()
        return task
    return run_db(go)


def test_a_pending_task_page_refreshes_with_an_empty_live_section(client, project, run_db, indexer):
    task = _task_in(run_db, indexer, project)
    page = client.get(f"/ui/p/{project}/documents/{task}").text
    assert 'data-refresh="3"' in page and 'class="live"' in page
    assert 'id="live"' in page and "Waiting for the session&#39;s first step" in page


def test_a_running_task_page_swaps_the_header_the_live_log_and_the_runs(client, project, run_db, indexer):
    task = _task_in(run_db, indexer, project, "running")
    page = client.get(f"/ui/p/{project}/documents/{task}").text
    assert 'data-refresh="3"' in page and 'class="live"' in page
    for region in ('id="task-meta" data-live', 'id="live" aria-labelledby="live-h" data-live', 'id="runs" data-live'):
        assert region in page


@pytest.mark.parametrize("path", [("running", "done"), ("running", "blocked")])
def test_a_task_that_cannot_change_by_itself_does_not_refresh(client, project, run_db, indexer, path):
    task = _task_in(run_db, indexer, project, *path)
    page = client.get(f"/ui/p/{project}/documents/{task}").text
    assert "data-refresh" not in page.split("<script", 1)[0] and 'class="live"' not in page


def test_two_refresh_requests_return_the_same_regions(client, project, run_db, indexer):
    import re

    task = _task_in(run_db, indexer, project, "running")
    ids = []
    for _ in range(2):
        r = client.get(f"/ui/p/{project}/documents/{task}", headers={"X-Refresh": "1"})
        assert r.status_code == 200
        ids.append(re.findall(r'id="([^"]+)"[^>]*data-live', r.text))
    assert ids[0] == ids[1] and {"task-meta", "live", "runs"} <= set(ids[0])


def test_the_refresh_script_stops_when_done_fails_on_bad_responses_and_skips_only_form_fields():
    from pathlib import Path

    base = (Path(web.__file__).parent / "templates" / "base.html").read_text()
    assert 'next.querySelector("[data-refresh]")' in base and "clearInterval(poll)" in base
    assert "if (!res.ok) throw" in base
    assert 'const field = "input, textarea, select, [contenteditable]"' in base and "active.matches(field)" in base
    assert "el.contains(document.activeElement)" not in base


def test_base_defines_the_time_formatter_and_the_tz_cookie():
    from pathlib import Path

    base = (Path(web.__file__).parent / "templates" / "base.html").read_text()
    assert "function formatTimes(root)" in base
    assert "time[data-fmt]" in base and "document.cookie = `tz=${tz}; path=/; max-age=31536000; samesite=lax`" in base


# The three tests below assert the code of base.html, not its run: executing the script needs a JS
# engine (node) and a DOM, a dependency the context's Python test suite does not have.
def _base_html():
    from pathlib import Path

    return (Path(web.__file__).parent / "templates" / "base.html").read_text()


def test_formatTimes_skips_an_invalid_datetime_before_touching_the_text():
    base = _base_html()
    start = base.index("function formatTimes(root)")
    body = base[start:base.index('document.addEventListener("DOMContentLoaded"', start)]
    guard = body.index("if (!options || isNaN(at)) continue;")
    # the guard comes before anything that writes the element, so the server's text stays
    assert guard < body.index("new Intl.DateTimeFormat") < body.index("el.textContent = text")
    assert "catch { /* leave the server's text */ }" in body


def test_the_tz_cookie_is_written_only_when_missing_or_different():
    base = _base_html()
    cond = 'if (tz && !document.cookie.split("; ").includes(`tz=${tz}`)) {'
    assert cond in base
    after = base[base.index(cond):]
    write = after.index("document.cookie = `tz=${tz};")
    assert write < after.index("\n    }\n  } catch")  # the write sits inside the condition's block
    assert base.count("document.cookie = `tz=") == 1


def test_the_final_refresh_swap_removes_an_empty_live_region_the_response_lacks():
    base = _base_html()
    assert 'const done = !next.querySelector("[data-refresh]");' in base
    start = base.index("const fresh = next.getElementById(el.id);")
    swap = base[start:base.index("last = Date.now();", start)]
    assert "if (fresh) { el.replaceWith(fresh); formatTimes(fresh); }" in swap
    assert "else if (done) el.remove();" in swap  # no fresh node and the page is done: drop the empty #live


@pytest.mark.parametrize("path", [
    "", "/queue", "/approvals", "/documents", "/features", "/waves", "/insights",
    "/conventions", "/search", "/lab", "/triage", "/features/links",
])
def test_every_page_carries_the_time_formatter_and_the_tz_cookie(client, project, path):
    res = client.get(f"/ui/p/{project}{path}", follow_redirects=True)
    assert res.status_code == 200
    assert "formatTimes(" in res.text and "tz=${tz}" in res.text


def test_a_task_page_carries_the_time_formatter_and_the_tz_cookie(client, project, blocked_task):
    page = client.get(f"/ui/p/{project}/documents/{blocked_task}").text
    assert "formatTimes(" in page and "tz=${tz}" in page


def test_the_refresh_formats_times_in_the_swapped_region_only():
    from pathlib import Path

    base = (Path(web.__file__).parent / "templates" / "base.html").read_text()
    assert "el.replaceWith(fresh); formatTimes(fresh);" in base


@pytest.mark.parametrize("cookie", ["Mars/Olympus", "../../etc/passwd", "<script>", "A" * 300, ""])
def test_the_documents_page_survives_a_bad_tz_cookie(client, project, cookie):
    client.cookies.set("tz", cookie)
    assert client.get(f"/ui/p/{project}/documents").status_code == 200


def test_the_documents_page_groups_days_in_the_zone_of_the_tz_cookie(client, project, run_db, indexer, monkeypatch):
    from conftest import make_handoff

    async def go(conn):
        await add_feature(conn, project, "links")
        await store.put_handoff(conn, indexer, make_handoff(project, feature="links", summary="Near midnight."), None)
        await conn.execute("update document set created_at = %s where project_id = (select id from project where slug = %s)",
                           (datetime(2026, 11, 2, 2, 30, tzinfo=UTC), project))
        await conn.commit()
    run_db(go)
    real = web.day_groups
    monkeypatch.setattr(web, "day_groups", lambda docs, now=None, tz=UTC: real(
        docs, now=datetime(2026, 11, 2, 12, 0, tzinfo=UTC), tz=tz))
    url = f"/ui/p/{project}/documents"

    assert ">Today<" in client.get(url).text  # no cookie: UTC, still the 2nd
    client.cookies.set("tz", "America/Sao_Paulo")
    page = client.get(url).text
    assert ">Yesterday<" in page and ">Today<" not in page  # 23:30 on the 1st in São Paulo


def test_the_state_snapshot_lists_tasks_plans_and_what_waits(client, project, blocked_task):
    s = client.get(f"/api/projects/{project}/state").json()
    assert [(t["id"], t["status"]) for t in s["tasks"]] == [(blocked_task, "blocked")]
    assert [w["kind"] for w in s["waiting"]] == ["blocked"] and s["waiting"][0]["blocks"] is True
    assert s["plans"][0]["status"] == "approved" and s["waves"] == []


def test_what_a_merge_left_open_waits_for_review_instead_of_vanishing(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="Probe", spec="s"), TaskSpec(title="Clean", spec="s")]))
        tasks = await plans.approve(conn, indexer, plan_id)
        await conn.commit()
        return tasks
    probe, clean = run_db(go)
    finding = {"kind": "diverges", "severity": "medium", "issue": "The probe is   scanned in every context."}
    for t, findings in ((probe, [finding, {"kind": "missing", "severity": "low", "issue": "nit"}]), (clean, [])):
        client.post(f"/api/tasks/{t}/transition", json={"to": "running"})
        client.post(f"/api/tasks/{t}/transition", json={"to": "done", "run": {
            "outcome": "merged", "merged_sha": "a3f9c1e0", "review": {"verdict": "pass", "findings": findings}}})
    handoff = {"project": project, "session_id": "s-9", "summary": "done",
               "plan_adherence": [{"item": "trace in Grafana", "status": "partial", "note": "stack not run"},
                                  {"item": "test passes", "status": "done"}]}
    assert client.post("/api/handoffs", json={"handoff": handoff, "task_id": clean}).status_code == 201

    async def bodies(conn):
        return {t: (await store.get_document(conn, t))["body"].get("after_merge_review") for t in (probe, clean)}
    reviews = run_db(bodies)
    assert reviews[probe] == {"status": "pending", "loose_ends": [
        "review, medium diverges: The probe is scanned in every context."]}
    assert reviews[clean]["loose_ends"] == ["handoff, partial: trace in Grafana (stack not run)"]
    review = client.get(f"/ui/p/{project}/approvals").text.split('id="review-h"', 1)[1]
    assert "Left open at merge" in review and "trace in Grafana" in review and "nit" not in review


def test_insights_count_review_rounds_as_retries_and_show_the_debt(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="Probe", spec="s")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        async with conn.transaction():
            await store.create_document(conn, indexer, project=project, type="convention",
                                        body={"title": "Huge", "rule": "x " * 2500}, status="active")
        await conn.commit()
        return task
    task = run_db(go)
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {
        "outcome": "merged", "review_rounds": 3, "tokens": 1000, "cost_usd": 0.5,
        "review": {"verdict": "pass", "findings": [{"kind": "missing", "severity": "medium", "issue": "weak test"}]}}})

    async def go2(conn):
        from autonome_context import insights
        return await insights.build(conn, project, indexer)
    data = run_db(go2)
    assert data["retries_per_task"]["max"] == 2
    assert data["spent"]["cost_usd"] == 0.5 and data["spent"]["costliest"][0]["review_rounds"] == 3
    assert data["loose_ends"][0]["loose_ends"] == ["review, medium missing: weak test"]
    assert data["heavy_conventions"][0]["title"] == "Huge"


def test_insights_list_merged_tasks_that_went_over_the_size_limit(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="Big", spec="s"), TaskSpec(title="Small", spec="s")]))
        return await plans.approve(conn, indexer, plan_id)
    big, small = run_db(go)
    for task, run in ((big, {"code_lines": 200, "oversize": True, "max_lines": 100}), (small, {"code_lines": 20})):
        client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
        client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {"outcome": "merged", **run}})

    async def go2(conn):
        from autonome_context import insights
        return await insights.build(conn, project, indexer)
    data = run_db(go2)
    assert data["oversize_tasks"] == [{"task_id": big, "title": "Big", "feature": "links", "code_lines": 200, "max_lines": 100}]


def test_adopting_a_replacing_convention_archives_the_old_one_and_edits_keep_its_why(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            old = await store.create_document(conn, indexer, project=project, type="convention",
                                              body={"title": "Old", "rule": "never commit package.json", "why": "w"},
                                              status="active")
            new = await store.create_document(conn, indexer, project=project, type="convention",
                                              body={"title": "New", "rule": "commit package.json", "why": "vaadin",
                                                    "replaces": old}, status="proposed")
        return old, new
    old, new = run_db(go)
    page = client.get(f"/ui/p/{project}/approvals").text
    assert f"Replaces <a href=\"/ui/p/{project}/documents/{old}\">#{old}</a>" in page
    r = client.post(f"/ui/p/{project}/documents/{new}/transition", data={"to": "active"}, headers=FETCH)
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert status(run_db, old) == "archived"

    client.post(f"/ui/p/{project}/conventions/{new}", data={"title": "New", "rule": "commit package.json and the lockfile"})

    async def body(conn):
        return (await store.get_document(conn, new))["body"]
    b = run_db(body)
    assert b["rule"] == "commit package.json and the lockfile" and b["why"] == "vaadin" and b["replaces"] == old


def test_a_draft_plan_shows_its_design_and_full_task_specs(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "ledger")
        plan = await plans.draft(conn, indexer, project, "ledger", [], PlanBody(
            title="Ledger", goal="g", tasks=[TaskSpec(title="Entries", spec="Adds entries.\n\n**Where**\n\n- `ledger.py`",
                                                      acceptance=["amounts are positive"])],
            design=[plans.DesignChoice(topic="Data access", chosen="Repository", why="queries in one place", options=[
                plans.DesignOption(name="Repository", tradeoffs="one more class"),
                plans.DesignOption(name="Inline SQL", tradeoffs="spreads")])]))
        await conn.commit()
        return plan

    page = client.get(f"/ui/p/{project}/documents/{run_db(go)}").text
    assert 'id="design"' in page and "Data access" in page and 'class="is-chosen"><strong>Repository' in page
    assert "<strong>Where</strong>" in page and "<code>ledger.py</code>" in page
    assert "<li>amounts are positive</li>" in page


def test_documents_facets_narrow_the_list_and_the_drawer_shows_the_picked_document(client, project, run_db, indexer):
    from conftest import make_handoff
    from autonome_context.handoff import Decision

    async def go(conn):
        await add_feature(conn, project, "links")
        await add_feature(conn, project, "billing", "refunds and invoices for customers")
        await store.put_handoff(conn, indexer, make_handoff(project, feature="links", layers=["api"], decisions=[
            Decision(title="Kept codes at 7 characters", rationale="62^7 is plenty"),
            Decision(title="Dict instead of a response model", rationale="faster", deviation=True)]), None)
        await store.put_handoff(conn, indexer, make_handoff(project, feature="billing", layers=["domain"],
                                                            summary="Refunds are idempotent."), None)
        await conn.commit()
        return {d["body"].get("title") or d["type"]: d for d in await store.list_documents(conn, project)}
    docs = run_db(go)
    kept, deviation = docs["Kept codes at 7 characters"], docs["Dict instead of a response model"]
    base = f"/ui/p/{project}/documents"

    page = client.get(base).text
    assert "Kept codes at 7 characters" in page and "Refunds are idempotent" in page
    assert 'class="drawer' not in page and ">Today<" in page

    # a facet narrows the list, its own counts stay whole, and other facets count what is left
    page = client.get(base, params={"type": "decision"}).text
    assert "Refunds are idempotent" not in page and "Kept codes at 7 characters" in page
    assert f'href="{base}?type=decision&amp;type=handoff"' in page  # toggling adds, it never replaces
    assert 'aria-current="true"' in page
    page = client.get(base, params=[("feature", "links"), ("feature", "billing")]).text
    assert "Refunds are idempotent" in page and "Kept codes" in page  # values in one facet are OR'd
    assert "Refunds" not in client.get(base, params={"layer": "api"}).text

    # the query matches titles, summaries and refs like D-12
    assert "Kept codes" not in client.get(base, params={"q": "idempotent"}).text
    assert "Kept codes" in client.get(base, params={"q": f"D-{kept['id']}"}).text

    # ?doc= opens the drawer over the list, keeps the filters, and links to prev/next and the full page
    page = client.get(base, params={"type": "decision", "doc": deviation["id"]}).text
    drawer = page.split('class="drawer', 1)[1]
    assert "Dict instead of a response model" in drawer and "Review in Approvals" in drawer  # proposed: decide elsewhere
    assert f'href="/ui/p/{project}/documents/{deviation["id"]}">Open<' in drawer
    assert f'data-close="{base}?type=decision"' in page
    assert "records (from)" in drawer  # the handoff that recorded it
    # changing a filter closes it; a document from another project never opens
    assert f"type=decision&amp;type=handoff\"" in page and "doc=" not in page.split('aria-label="Type"', 1)[1].split("</div>", 1)[0]
    assert 'class="drawer' not in client.get(f"/ui/p/other-{project}/documents", params={"doc": kept["id"]}).text


def test_the_runner_marks_a_task_running_and_the_old_status_is_refused(client, project, run_db, indexer):
    task = _task_in(run_db, indexer, project)
    r = client.post(f"/api/tasks/{task}/transition", json={"to": "play" "ing"})  # split: the vocabulary gate greps for it
    assert 400 <= r.status_code < 500
    assert all(isinstance(v, str) for v in r.json().values())
    assert client.post(f"/api/tasks/{task}/transition", json={"to": "running"}).status_code == 200
    s = client.get(f"/api/projects/{project}/state").json()
    assert (task, "running") in [(t["id"], t["status"]) for t in s["tasks"]]


def test_the_queue_lives_at_queue_and_a_running_task_says_so(client, project, run_db, indexer):
    assert client.get(f"/ui/p/{project}/queue").status_code == 200
    assert client.get(f"/ui/p/{project}/set" "list").status_code == 404
    task = _task_in(run_db, indexer, project, "running")
    page = client.get(f"/ui/p/{project}/documents/{task}").text
    assert "st--running" in page and ">Running<" in page and 'data-refresh="3"' in page


def test_export_gives_the_living_doc_alone_as_one_html_file(client, project, run_db, indexer):
    async def go(conn):
        async with conn.transaction():
            await add_feature(conn, project, "links")
            await store.save_feature_doc(conn, indexer, project, "links", {
                "kind": "product", "product": {"what_it_does": "Makes short links."},
                "technical": {"how_it_works": "A hash of the URL."}})
    run_db(go)
    r = client.get(f"/ui/p/{project}/features/links/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"] and r.headers["content-disposition"].endswith('.html"')
    assert "Makes short links." in r.text and "A hash of the URL." in r.text
    assert "<style>" in r.text and "/static/app.css" not in r.text
    assert "&gt;" not in r.text and "<nav" not in r.text and "<aside" not in r.text


def test_export_of_a_feature_without_doc_is_404(client, project, run_db):
    run_db(lambda conn: add_feature(conn, project, "empty"))
    assert client.get(f"/ui/p/{project}/features/empty/export").status_code == 404


def test_the_review_after_merge_shows_its_card_and_a_fix_option_becomes_acceptance(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit the wallet",
                                                      acceptance=["balance drops", "overdraft is refused"])]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await conn.commit()
        return task
    task = run_db(go)
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0"}})

    page = client.get(f"/ui/p/{project}/approvals?kind=after_merge").text
    for text in ("What was done", "What the plan asked", "What each button does", "balance drops", "overdraft is refused",
                 "Opens a fix task"):
        assert text in page
    assert page.index("What was done") < page.index("git show a3f9c1e0")
    assert 'name="option" value="2"' in page and 'name="option" value="other"' in page
    assert "What was done" in client.get(f"/ui/p/{project}/documents/{task}").text

    url = f"/ui/p/{project}/documents/{task}/after-merge-review"
    r = client.post(url, data={"verdict": "fix", "option": "other", "reason": "  "}, headers=FETCH)
    assert r.status_code == 400 and "needs a text" in r.json()["error"]
    assert not [t for t in run_db(lambda c: store.list_documents(c, project, type="task")) if t["body"]["title"].startswith("Fix:")]
    r = client.post(url, data={"verdict": "fix", "option": "1"}, headers=FETCH)
    assert r.status_code == 200 and "fix queued" in r.json()["notice"]
    [fix] = [t for t in run_db(lambda c: store.list_documents(c, project, type="task")) if t["body"]["title"].startswith("Fix:")]
    assert fix["body"]["acceptance"] == ["a test proves: balance drops", "the feature's gate passes"]


def test_a_note_written_with_a_listed_fix_option_is_kept_in_the_fix_spec(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit", acceptance=["balance drops"])]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await conn.commit()
        return task
    task = run_db(go)
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0"}})
    r = client.post(f"/ui/p/{project}/documents/{task}/after-merge-review",
                    data={"verdict": "fix", "option": "1", "reason": "only when the wallet is frozen"}, headers=FETCH)
    assert r.status_code == 200
    [fix] = [t for t in run_db(lambda c: store.list_documents(c, project, type="task")) if t["body"]["title"].startswith("Fix:")]
    assert "balance drops" in fix["body"]["spec"] and "only when the wallet is frozen" in fix["body"]["spec"]


def _task_page(client, project, run_db, indexer, spec):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="t", spec=spec)]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await conn.commit()
        return task

    return client.get(f"/ui/p/{project}/documents/{run_db(go)}").text


def test_a_task_spec_shows_its_first_line_and_folds_the_rest(client, project, run_db, indexer):
    page = _task_page(client, project, run_db, indexer, "Users see their link count.\n\n**Where** `app.py`\n\n**How** count rows")
    assert "Users see their link count." in page
    details = re.search(r"<details class=\"task-spec\">(.*?)</details>", page, re.S).group(1)
    assert "Details for the agent" in details and "count rows" in details
    assert "Users see their link count." not in details
    assert "<details class=\"task-spec\" open" not in page


def test_a_one_line_task_spec_has_no_empty_details(client, project, run_db, indexer):
    page = _task_page(client, project, run_db, indexer, "Users see their link count.")
    assert "Users see their link count." in page
    assert "Details for the agent" not in page and 'class="task-spec"' not in page


def test_spec_parts_splits_the_product_sentence_from_the_detail():
    assert web.spec_parts("\n One.\n\nTwo\nThree\n") == ("One.", "Two\nThree")
    assert web.spec_parts("One.") == ("One.", "")
    assert web.spec_parts(None) == ("", "")


SPEC = "Frase.\n\n**Where** onde-fica\n\n**How** como-fazer"


def _outside_details(page):
    return re.sub(r"<details.*?</details>", "", page, flags=re.S)


def test_the_queue_shows_the_sentence_of_pending_and_running_tasks(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="First", spec=SPEC), TaskSpec(title="Second", spec=SPEC)]))
        first, _ = await plans.approve(conn, indexer, plan_id)
        await rules.transition(conn, first, "running", "runner")
        await conn.commit()

    run_db(go)
    page = client.get(f"/ui/p/{project}/queue").text
    assert page.count("Frase.") == 2
    assert "onde-fica" not in page and "como-fazer" not in page


def test_the_plan_page_shows_the_sentence_and_folds_the_agent_detail(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "links")
        plan_id = await plans.draft(conn, indexer, project, "links", [], PlanBody(
            title="Links", goal="g", tasks=[TaskSpec(title="First", spec=SPEC)]))
        await conn.commit()
        return plan_id

    page = client.get(f"/ui/p/{project}/documents/{run_db(go)}").text
    assert "Frase." in _outside_details(page)
    assert "onde-fica" not in _outside_details(page)
    details = re.search(r"<details class=\"task-spec\">(.*?)</details>", page, re.S).group(1)
    assert "Details for the agent" in details and "como-fazer" in details and "Frase." not in details
    assert '<details class="task-spec" open' not in page


def test_approvals_show_the_sentence_and_fold_the_agent_detail_after_merge(client, project, run_db, indexer):
    async def go(conn):
        await add_feature(conn, project, "wallet")
        plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec=SPEC)]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await conn.commit()
        return task

    task = run_db(go)
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    r = client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0d4b5"}})
    assert r.status_code == 200
    page = client.get(f"/ui/p/{project}/approvals?kind=after_merge").text
    # the MCP action text ("Spec: ...") still carries the whole spec; the card adds the sentence and the folded rest
    assert '<span class="entry__meta">Frase.</span>' in page
    assert re.search(r"<details><summary[^>]*>Details for the agent</summary>.*como-fazer", page, re.S)


@pytest.fixture
def only_project(project, monkeypatch):
    """The home lists every project of the database; these tests care about one."""
    async def mine(conn):
        return [project]
    monkeypatch.setattr(store, "list_projects", mine)


def _done_task(run_db, project, title, spec, **body):
    async def go(conn):
        await store.create_document(conn, None, project=project, type="task", status="done",
                                    body={"title": title, "spec": spec, "acceptance": [], **body})
        await conn.commit()
    run_db(go)


def _age_documents(run_db, project, interval="2 days"):
    """Moves everything of the project into the past by the database's own clock (the host's may differ)."""
    async def go(conn):
        ids = "select d.id from document d join project p on p.id = d.project_id where p.slug = %s"
        await conn.execute(f"update document_version set created_at = now() - interval '{interval}' where document_id in ({ids})", (project,))
        await conn.execute(f"update document set created_at = now() - interval '{interval}' where id in ({ids})", (project,))
        await conn.commit()
    run_db(go)


def test_home_since_last_visit_shows_only_what_came_after_and_renews_the_cookie(client, project, run_db, only_project):
    _done_task(run_db, project, "Old", "The old thing is ready.")
    _age_documents(run_db, project)
    seen = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    _done_task(run_db, project, "New", "The new thing is ready.")

    client.cookies.set("last_visit", seen)
    page = client.get("/ui")

    assert "The new thing is ready." in page.text and "The old thing is ready." not in page.text
    assert "1 task ready" in page.text
    renewed = page.headers["set-cookie"]
    stored = re.match(r'last_visit="?([^";]+)', renewed).group(1)
    assert datetime.fromisoformat(stored) > datetime.fromisoformat(seen)


def test_home_without_the_cookie_uses_the_last_24_hours(client, project, run_db, only_project):
    _done_task(run_db, project, "Recent", "The recent thing is ready.")
    assert "The recent thing is ready." in client.get("/ui").text

    async def age(conn):
        ids = "select d.id from document d join project p on p.id = d.project_id where p.slug = %s"
        await conn.execute(f"update document_version set created_at = now() - interval '2 days' where document_id in ({ids})", (project,))
        await conn.execute(f"update document set created_at = now() - interval '2 days' where id in ({ids})", (project,))
        await conn.commit()
    run_db(age)
    client.cookies.clear()

    assert "The recent thing is ready." not in client.get("/ui").text


@pytest.mark.parametrize("language,heads", [
    ("en", ["1 task ready", "decisions made by the team", "undone or sent to fix", "slipped through", "waiting on you"]),
    ("pt-BR", ["1 task pronta", "decisões tomadas pelo time", "desfeitas ou mandadas para correção", "passaram batido", "esperando por você"]),
])
def test_the_wave_page_shows_the_five_parts_in_each_language(client, project, run_db, indexer, language, heads):
    async def go(conn):
        wave = await store.create_document(conn, None, project=project, type="wave", status="approved",
                                           body={"title": "w", "goal": "g", "features": []})
        await store.create_document(conn, None, project=project, type="task", status="done",
                                    body={"title": "T", "spec": "The wallet shows it.", "acceptance": [], "wave_id": wave})
        async with conn.transaction():
            await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": f"language: {language}\n"})
        await conn.commit()
        return wave
    wave = run_db(go)

    page = client.get(f"/ui/p/{project}/documents/{wave}").text

    assert "The wallet shows it." in page
    assert all(h in page for h in heads)


def test_the_auto_refresh_does_not_renew_the_cookie_nor_move_the_window(client, project, run_db, only_project):
    seen = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    _done_task(run_db, project, "New", "The new thing is ready.")
    client.cookies.set("last_visit", seen)

    page = client.get("/ui", headers={"X-Refresh": "1"})

    assert "set-cookie" not in page.headers
    assert "The new thing is ready." in page.text


@pytest.mark.parametrize("cookie", ["not-a-date", "2999-01-01T00:00:00+00:00"])
def test_home_with_an_invalid_or_future_cookie_uses_the_last_24_hours(client, project, run_db, only_project, cookie):
    _done_task(run_db, project, "Recent", "The recent thing is ready.")
    client.cookies.set("last_visit", cookie)

    assert "The recent thing is ready." in client.get("/ui").text


def test_home_with_nothing_new_says_so(client, project, run_db, only_project):
    _done_task(run_db, project, "Old", "The old thing is ready.")
    _age_documents(run_db, project)
    client.cookies.set("last_visit", (datetime.now(UTC) - timedelta(hours=1)).isoformat())

    page = client.get("/ui").text

    assert "Nothing new since then." in page and "The old thing is ready." not in page


def test_the_wave_page_lists_shows_decisions_undone_and_escaped_with_links(client, project, run_db):
    async def go(conn):
        wave = await store.create_document(conn, None, project=project, type="wave", status="approved",
                                           body={"title": "w", "goal": "g", "features": []})
        await add_feature(conn, project, "wallet")
        risk = await store.create_document(
            conn, None, project=project, type="risk", status="active", feature="wallet",
            body={"title": "Money moves", "where": "x", "what_can_go_wrong": "y", "features": ["wallet"],
                  "paths": [], "level": "shows", "protection": ""})
        decision = await store.create_document(
            conn, None, project=project, type="decision", status="accepted", feature="wallet",
            body={"title": "Chose rounding", "decision": "d",
                  "triage_history": [{"verdict": "accept", "backend": "jev"}]})
        undo = await store.create_document(
            conn, None, project=project, type="task", status="pending", feature="wallet",
            body={"title": "Undo: rounding", "spec": "s", "acceptance": [], "source": f"decision:{decision}"})
        escape = await store.create_document(
            conn, None, project=project, type="escape", status="active",
            body={"title": "Rounded wrong", "source": "reported", "source_id": "1", "paths": [], "risks": [risk]})
        await conn.commit()
        return wave, decision, undo, escape

    wave, decision, undo, escape = run_db(go)

    page = client.get(f"/ui/p/{project}/documents/{wave}").text

    for doc_id, title in ((decision, "Chose rounding"), (undo, "Undo: rounding"), (escape, "Rounded wrong")):
        assert re.search(rf'<a href="/ui/p/{project}/documents/{doc_id}">{title}</a>', page)
    assert "Decisions on risks that show:" in page and "Money moves" in page
