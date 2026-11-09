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
