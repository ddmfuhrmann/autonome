"""The text catalog: same keys in both languages, a missing key is loud, the nav follows the project's language."""

import re
from pathlib import Path

import pytest
from jinja2 import DictLoader, Environment

from autonome_context import i18n, store, web
from autonome_context.gates import GateConfig

from test_web import client  # noqa: F401  (the client fixture)


def test_every_key_exists_in_both_languages():
    assert set(i18n.CATALOG["en"]) == set(i18n.CATALOG["pt-BR"])


def test_a_key_missing_everywhere_raises():
    with pytest.raises(KeyError):
        i18n.t("no.such.key", "pt-BR")
    with pytest.raises(KeyError):
        i18n.t("no.such.key", "en")


def test_t_formats_and_falls_back_to_english(monkeypatch):
    assert i18n.t("side.paused", "pt-BR", by="ana") == "Pausado por ana"
    monkeypatch.setitem(i18n.CATALOG["en"], "only.en", "hello {name}")
    assert i18n.t("only.en", "pt-BR", name="x") == "hello x"


@pytest.mark.parametrize("language, lang", [("pt-BR", "pt-BR"), ("pt", "pt-BR"), ("en", "en"), ("", "en"), ("fr", "en")])
def test_lang_of(language, lang):
    assert i18n.lang_of(GateConfig.from_yaml(f"language: {language!r}\n")) == lang


TEMPLATES = Path(web.__file__).parent / "templates"


def test_every_key_the_templates_use_is_in_the_catalog():
    used = {k for f in TEMPLATES.glob("*.html") for k in re.findall(r"""\bt\(\s*['"]([^'"]+)['"]""", f.read_text())}
    assert used and used <= set(i18n.CATALOG["en"]), sorted(used - set(i18n.CATALOG["en"]))


def test_base_has_no_fixed_nav_text_left():
    html = (TEMPLATES / "base.html").read_text()
    for text in ("Features", "Queue", "Approvals", "Waves", "Verdicts", "Search", "Documents", "Insights",
                 "Conventions", "Settings", "Lab", "Process", "Memory", "Tuning", "Nothing running"):
        assert not re.search(rf"[>'\"]{text}[<'\"]", html), text


def test_t_inside_an_imported_macro_sees_the_page_language():
    env = Environment(loader=DictLoader({
        "macro.html": "{% macro m() %}{{ t('nav.queue') }}{% endmacro %}",
        "page.html": '{% import "macro.html" as x with context %}{{ x.m() }}',
    }))
    env.globals["t"] = web.templates.env.globals["t"]
    page = env.get_template("page.html")
    assert page.render(lang="pt-BR") == "Fila"
    assert page.render() == "Queue"


def test_a_page_without_a_gate_config_is_english():
    assert i18n.lang_of(None) == "en"


def nav_page(client, run_db, indexer, project, yaml):
    async def go(conn):
        async with conn.transaction():
            await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": yaml})
    run_db(go)
    return client.get(f"/ui/p/{project}/features").text


def test_a_pt_br_project_renders_the_nav_in_portuguese(client, project, run_db, indexer):
    html = nav_page(client, run_db, indexer, project, "language: pt-BR\n")
    assert "Aprovações" in html and "Memória" in html and 'lang="pt-BR"' in html
    assert ">Approvals<" not in html


def test_a_project_without_language_renders_the_nav_in_english(client, project, run_db, indexer):
    html = nav_page(client, run_db, indexer, project, "checks: []\n")
    assert "Approvals" in html and "Memory" in html and 'lang="en"' in html


def _save_config(run_db, indexer, project, yaml):
    async def go(conn):
        async with conn.transaction():
            await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": yaml})
    run_db(go)


def _draft_plan(run_db, indexer, project):
    from autonome_context import plans
    from autonome_context.plans import PlanBody, TaskSpec
    from conftest import add_feature

    async def go(conn):
        await add_feature(conn, project, "wallet")
        await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit the wallet")]))
        await conn.commit()
    run_db(go)


def test_approvals_list_of_a_pt_br_project_has_portuguese_labels_and_the_same_actions(client, project, run_db, indexer):
    from autonome_context import server

    _draft_plan(run_db, indexer, project)
    _save_config(run_db, indexer, project, "language: en\n")
    [en] = [i for i in run_db(lambda c: server.approvals_list(project)) if i["type"] == "plan"]
    _save_config(run_db, indexer, project, "language: pt-BR\n")
    [pt] = [i for i in run_db(lambda c: server.approvals_list(project)) if i["type"] == "plan"]

    assert [a["action"] for a in pt["actions"]] == [a["action"] for a in en["actions"]] == ["approved", "abandoned"]
    assert [a["label"] for a in en["actions"]] == ["Approve", "Abandon"]
    assert [a["label"] for a in pt["actions"]] == ["Aprovar", "Abandonar"]
    assert "As tasks entram na fila" in pt["actions"][0]["effect"]
    assert pt["kind"] == en["kind"] and pt["status"] == en["status"]


def test_the_settings_page_of_a_pt_br_project_shows_the_help_in_portuguese(client, project, run_db, indexer):
    _save_config(run_db, indexer, project, "language: pt-BR\nretries: {max: 2}\n")
    html = client.get(f"/ui/p/{project}/settings").text
    assert "Máximo de tentativas" in html and "Tentativas depois da primeira falha" in html
    assert "Max retries" not in html and "Attempts after the first failure" not in html
    assert "Escreve o código de cada task." in html


def test_the_settings_review_of_a_pt_br_project_says_the_changes_in_portuguese(client, project, run_db, indexer):
    _save_config(run_db, indexer, project, "language: pt-BR\nretries: {max: 2}\n")
    page = client.post(f"/ui/p/{project}/settings", data={"action": "review", "yaml": "language: pt-BR\nretries: {max: 5}\n"})
    assert page.status_code == 200 and "retries.max: 2 → 5" in page.text
    page = client.post(f"/ui/p/{project}/settings", data={
        "action": "review", "yaml": "language: pt-BR\ngates: [{name: lint, run: ls}]\n"})
    assert "Gate lint adicionado" in page.text and "Gate lint added" not in page.text


def test_every_key_asked_in_the_code_and_templates_is_in_both_languages():
    src = Path(web.__file__).parent
    pattern = re.compile(r"""(?<![\w.])(?:i18n\.)?t\(\s*f?['"]([a-z][\w.]*)['"]""")
    asked = {}
    for f in [*src.glob("*.py"), *src.glob("templates/*.html")]:
        for key in pattern.findall(f.read_text()):
            asked.setdefault(key, f.name)
    assert len(asked) > 30
    missing = {k: f for k, f in asked.items() if k not in i18n.CATALOG["en"] or k not in i18n.CATALOG["pt-BR"]}
    assert missing == {}


def test_the_settings_texts_of_a_pt_br_project_are_in_portuguese(client, project, run_db, indexer):
    _save_config(run_db, indexer, project, "language: pt-BR\n")
    page = client.post(f"/ui/p/{project}/settings", data={"action": "validate", "yaml": "language: pt-BR\n"})
    assert "Válido. Nada foi salvo." in page.text and "Valid. Nothing" not in page.text
    page = client.post(f"/ui/p/{project}/settings", data={"action": "validate", "yaml": "a: [\n"})
    assert "YAML inválido" in page.text


def _follow_up_data(run_db, indexer, project):
    """One of each thing the follow-up pages show: a wave and its plan, tasks pending, blocked, merged with a
    review, a proposed decision and convention, a living doc."""
    from autonome_context import plans, rules
    from autonome_context.plans import PlanBody, TaskSpec, WaveBody, WaveFeature
    from conftest import add_feature

    async def go(conn):
        await add_feature(conn, project, "wallet")
        plan = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title=n, spec="s", acceptance=["a"]) for n in ("One", "Two", "Three")]))
        wave = await plans.draft_wave(conn, indexer, project, WaveBody(
            title="MVP", goal="g", features=[WaveFeature(plan_id=plan)]))
        one, two, three = (await plans.approve_wave(conn, indexer, wave))[plan]
        run = {"outcome": "merged", "tokens": 10, "cost_usd": 0.1, "merged_sha": "a3f9c1e0d4b5", "diff": "",
               "review": {"verdict": "pass", "findings": [{"severity": "low", "issue": "x"}]}}
        for task, to, extra in [(one, "done", run), (two, "pending", {"outcome": "interrupted", "review": run["review"]}),
                                (three, "blocked", {"outcome": "blocked", "reason": "stuck"})]:
            await rules.transition(conn, task, "running", "runner")
            await rules.transition(conn, task, to, "runner")
            doc = await store.get_document(conn, task)
            await store.add_version(conn, None, task, {**doc["body"], "runs": [extra]})
        async with conn.transaction():
            await store.create_document(conn, indexer, project=project, type="decision", status="proposed", feature="wallet",
                                        body={"title": "Dict", "rationale": "faster", "triage": {"verdict": "reject"}})
            await store.create_document(conn, indexer, project=project, type="convention", status="proposed",
                                        body={"title": "Rule", "rule": "do it", "layers": []})
            await store.save_feature_doc(conn, indexer, project, "wallet", {
                "product": {"problem": "p"}, "technical": {"how_it_works": "h", "development": "d"}})
        await conn.commit()
        return {"wave": wave, "plan": plan, "tasks": [one, two, three]}
    return run_db(go)


FOLLOW_UP_PAGES = ["/ui", "queue", "approvals", "approvals?kind=after_merge", "waves", "triage", "insights", "features/wallet"]


# a heading of each page in the page's own language, and the same one in the other
PAGE_HEADINGS = {
    "queue": ("Running now", "Rodando agora"),
    "approvals": ("Blocked tasks", "Tasks bloqueadas"), "waves": ("Backlog", "Backlog"),
    "triage": ("Preflight revisions", "Revisões de preflight"), "insights": ("Friction that repeats", "Atrito que se repete"),
    "features/wallet": ("Technical", "Técnico"),
}


@pytest.mark.parametrize("language, other", [("en", "pt-BR"), ("pt-BR", "en")])
def test_the_follow_up_pages_render_in_one_language_only(client, project, run_db, indexer, language, other, monkeypatch):
    real = store.list_projects

    async def mine(conn):  # the shared test database keeps every project of every run: list only this one
        return [p for p in await real(conn) if p == project]
    monkeypatch.setattr(store, "list_projects", mine)
    ids = _follow_up_data(run_db, indexer, project)
    _save_config(run_db, indexer, project, f"language: {language}\n")
    col = {"en": 0, "pt-BR": 1}
    for page, headings in PAGE_HEADINGS.items():
        if page == "waves":
            continue  # no backlog in this data; the table head below says it
        path = f"/ui/p/{project}/{page}" if not page.startswith("/") else page
        html = client.get(path).text
        assert headings[col[language]] in html, (language, page)
        if headings[0] != headings[1]:
            assert f">{headings[col[other]]}<" not in html and f"{headings[col[other]]} " not in html.split("<main", 1)[-1], (language, page)
    waves = client.get(f"/ui/p/{project}/waves").text
    assert (">Composed<" if language == "en" else ">Montada<") in waves
    english = ("Acceptance criteria", "Out of scope", "Depends on", "Tasks done", "Order of play", "Objective")
    for doc in (ids["wave"], ids["plan"], *ids["tasks"]):
        html = client.get(f"/ui/p/{project}/documents/{doc}").text
        for text in english:
            assert (f">{text}<" in html) <= (language == "en"), (language, doc, text)


def test_the_after_merge_item_of_a_pt_br_project_has_portuguese_buttons(client, project, run_db, indexer):
    from autonome_context import plans
    from autonome_context.plans import PlanBody, TaskSpec
    from conftest import add_feature, flag_after_merge

    async def go(conn):
        await add_feature(conn, project, "wallet")
        async with conn.transaction():
            await store.save_singleton(conn, indexer, project, "gate_config", {"yaml": "language: pt-BR\n"})
        plan_id = await plans.draft(conn, indexer, project, "wallet", ["domain"], PlanBody(
            title="Wallet", goal="g", tasks=[TaskSpec(title="Debit", spec="debit the wallet")]))
        [task] = await plans.approve(conn, indexer, plan_id)
        await flag_after_merge(conn, indexer, [task])
        await conn.commit()
        return task
    task = run_db(go)
    client.post(f"/api/tasks/{task}/transition", json={"to": "running"})
    r = client.post(f"/api/tasks/{task}/transition", json={"to": "done", "run": {"outcome": "merged", "merged_sha": "a3f9c1e0d4b5"}})
    assert r.status_code == 200
    page = client.get(f"/ui/p/{project}/approvals?kind=after_merge").text
    assert f'id="q{task}"' in page  # the item is there, so the checks below are not on an empty page
    assert "Está certo" in page and "Precisa de correção" in page and "Enfileirar a correção" in page
    for english in ("Looks right", "Needs a fix", "Queue the fix", "Left open at merge", "Review plans"):
        assert english not in page, english


def test_the_approvals_of_a_pt_br_project_have_no_english_labels(client, project, run_db, indexer):
    _follow_up_data(run_db, indexer, project)
    _save_config(run_db, indexer, project, "language: pt-BR\n")
    page = client.get(f"/ui/p/{project}/approvals").text
    assert "esperando por você" in page and "Tasks bloqueadas" in page
    for english in ("Waiting on you", "Looks right", "waiting on you", "Plans to approve", "Held before merge", "Blocked tasks", "Nothing waiting"):
        assert english not in page, english


CONFIG_PAGES = {  # path under the project -> (en text, pt-BR text) that only the page's own language shows
    "settings": ("<h2>Execution</h2>", "<h2>Execução</h2>"),
    "settings?view=yaml": ("Validated against the schema", "Validada contra o schema"),
    "settings/versions": ("Every save is a new version", "Cada salvamento é uma nova versão"),
    "settings/versions/1": ("Restore as draft", "Restaurar como rascunho"),
    "conventions": ("No conventions yet.", "Nenhuma convenção ainda."),
    "features": ("No system overview yet", "Ainda sem visão geral do sistema"),
    "features/wallet": ("Timeline", "Linha do tempo"),
    "documents": ("Everything in this project", "Tudo o que há na memória"),
    "search?q=ledger": ("Same search the agents get", "A mesma busca que os agentes usam"),
    "lab": ("Eval set", "Conjunto de avaliação"),
    "features/wallet/export": ("living doc v", "doc vivo v"),
}


@pytest.mark.parametrize("language, other", [("en", "pt-BR"), ("pt-BR", "en")])
def test_the_config_and_memory_pages_render_in_one_language_only(client, project, run_db, indexer, language, other, monkeypatch):
    real = store.list_projects

    async def mine(conn):
        return [p for p in await real(conn) if p == project]
    monkeypatch.setattr(store, "list_projects", mine)
    _follow_up_data(run_db, indexer, project)
    _save_config(run_db, indexer, project, f"language: {language}\nretries: {{max: 2}}\n")
    _save_config(run_db, indexer, project, f"language: {language}\nretries: {{max: 3}}\n")
    col = {"en": 0, "pt-BR": 1}
    for page, texts in CONFIG_PAGES.items():
        response = client.get(f"/ui/p/{project}/{page}")
        assert response.status_code == 200, (language, page)
        assert texts[col[language]] in response.text, (language, page)
        assert texts[col[other]] not in response.text, (language, page)
    review = client.post(f"/ui/p/{project}/settings", data={
        "action": "review", "yaml": f"language: {language}\nretries: {{max: 5}}\n"})
    assert review.status_code == 200
    assert ("Note (optional)" if language == "en" else "Nota (opcional)") in review.text
    assert ("Nota (opcional)" if language == "en" else "Note (optional)") not in review.text


def test_the_page_without_settings_and_the_document_drawer_render_in_both_languages(client, project, run_db, indexer):
    _draft_plan(run_db, indexer, project)
    assert "Start empty" in client.get(f"/ui/p/{project}/settings").text
    _save_config(run_db, indexer, project, "language: pt-BR\n")
    doc = run_db(lambda c: store.list_documents(c, project, type="plan"))[0]["id"]
    page = client.get(f"/ui/p/{project}/documents?doc={doc}").text
    assert ">Abrir<" in page and ">Open<" not in page


def test_the_conditional_branches_of_the_config_and_memory_pages_have_no_english_left_in_pt_br(client, project, run_db, indexer, monkeypatch):
    from autonome_context import plans, settings_proposal

    _save_config(run_db, indexer, project, "language: pt-BR\nretries: {max: 2}\n")

    from conftest import add_feature

    async def go(conn):
        await add_feature(conn, project, "wallet")
        await store.save_feature_doc(conn, indexer, project, "wallet", {
            "product": {"problem": "p"}, "technical": {"how_it_works": "h", "development": "d"}}, commit_sha="abc1234def")
        await plans.apply_gates(conn, indexer, project, [{"name": "e2e", "run": "make e2e"}], {"plan_id": 5, "task_id": 2})
        assert (await settings_proposal.propose(conn, project, "language: pt-BR\nretries: {max: 8}\n", "n")).get("ok")
        await conn.commit()
    run_db(go)

    async def nothing(*args, **kw):
        return []
    monkeypatch.setattr(store, "search", nothing)  # a strategy that finds nothing for the question
    lab = client.get(f"/ui/p/{project}/lab?q=zzz").text
    assert "Nothing found." not in lab and "Nada encontrado." in lab
    export = client.get(f"/ui/p/{project}/features/wallet/export").text
    assert "abc1234d" in export and " at <" not in export and " em <" in export
    assert " at <" not in client.get(f"/ui/p/{project}/features/wallet").text
    page = client.get(f"/ui/p/{project}/settings").text
    assert "o init propôs novas configurações" in page and "init proposed" not in page
    url = f"/ui/p/{project}/settings/versions/1/restore"
    review = client.post(url)
    assert "vai sair" in review.text and "will go" not in review.text
    kept = client.post(url, data={"keep": "e2e"})
    assert "mantido no rascunho" in kept.text and "kept in the draft" not in kept.text


@pytest.mark.parametrize("language, label", [("pt-BR", "Risco"), ("en", "Risk")])
def test_the_risk_type_has_a_label_in_the_document_and_search_filters(client, project, run_db, indexer, language, label):
    _save_config(run_db, indexer, project, f"language: {language}\n")

    async def go(conn):
        doc = await store.create_document(conn, indexer, project=project, type="risk", status="active",
                                          body={"title": "Money rounding"})
        await conn.commit()
        return doc
    doc = run_db(go)
    option = f'value="risk" >{label}</option>'
    assert option in client.get(f"/ui/p/{project}/search").text
    page = client.get(f"/ui/p/{project}/documents").text
    assert f">{label}" in page and "dg--risk" in page
    assert f'<span class="tag">{label}</span>' in client.get(f"/ui/p/{project}/documents?doc={doc}").text
