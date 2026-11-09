"""Fixed text in templates is a bug (it goes in the catalog), and so is a catalog key nothing uses."""

import re
from pathlib import Path

from autonome_context import i18n, web

SRC = Path(web.__file__).parent
TEMPLATES = SRC / "templates"
ALLOWED = {"autonome", "id", "ok", "px", "ms", "kb", "mb", "gb", "tokens", "url", "yaml", "json", "md", "pdf", "html",
           "css", "js", "mcp", "api", "ui", "cpf", "cnpj", "pgvector", "postgres", "git", "pr", "ci", "cli", "uv",
           "pnpm", "jev", "haiku", "sonnet", "opus", "x", "n", "ndcg", "mrr", "srow"}

_BLOCKS = re.compile(r"<(script|style)\b.*?</\1\s*>", re.S | re.I)
_JINJA = re.compile(r"\{#.*?#\}|\{\{.*?\}\}|\{%.*?%\}", re.S)
_TAGS = re.compile(r"<[^>]*>", re.S)
_ENTITY = re.compile(r"&#?\w+;")
# `<code>` and mono spans hold identifiers and commands (`main`, `autonome run --project x`): up to
# four tokens are skipped, longer content is prose and gets scanned
_CODE = re.compile(r"<(code|span class=\"mono\")[^>]*>([^<]*)</(?:code|span)\s*>", re.I)
# text a reader sees in attributes
_ATTRS = re.compile(r"""\b(?:title|placeholder|alt|aria-label|label)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
# a run of letters, not part of an identifier or class name (`has-error`, `a_b`, `/x:y`, `main--wide`)
_WORD = re.compile(r"(?<![\w\-/.:~@])[^\W\d_]{2,}(?![\w\-/:~@])")


def fixed_words(html: str) -> list[str]:
    """Words of letters left in a template once blocks, Jinja and tags are gone, minus the allowlist."""
    for pattern in (_BLOCKS, _JINJA):
        html = pattern.sub(" ", html)
    html = _CODE.sub(lambda m: " " if len(m.group(2).split()) <= 4 else m.group(2), html)
    html = _TAGS.sub(lambda tag: " " + " ".join(a or b for a, b in _ATTRS.findall(tag.group())) + " ", html)
    html = _ENTITY.sub(" ", html)
    return [w for w in _WORD.findall(html) if w.lower() not in ALLOWED]


def test_no_template_has_fixed_text_outside_the_catalog():
    found = {f.name: words for f in sorted(TEMPLATES.glob("*.html")) if (words := fixed_words(f.read_text()))}
    assert found == {}


def test_a_fixed_word_in_a_template_is_caught():
    assert fixed_words("<p>Hello</p>") == ["Hello"]
    clean = '<p class="x">{{ t("nav.queue") }}</p><script>var a = "hi"</script>{# note #}{% if a %}<b>&nbsp;</b>{% endif %}'
    assert fixed_words(clean) == []
    assert fixed_words('<a title="x">autonome</a> 12 ms <code>git status</code>') == []
    assert fixed_words('<input placeholder="Hello">') == ["Hello"]
    assert fixed_words('<a title="Open it" aria-label=\'Go\'>{{ x }}</a>') == ["Open", "it", "Go"]
    assert fixed_words('<span class="mono">This is a whole sentence of prose</span>') == ["This", "is", "whole", "sentence", "of", "prose"]
    assert fixed_words('<div class="a{% if b %} has-error{% endif %}">x</div>') == []


def test_a_template_with_added_text_fails_the_scan(tmp_path):
    (tmp_path / "ok.html").write_text("<p>{{ t('nav.queue') }}</p>")
    (tmp_path / "bad.html").write_text("<div>{{ t('nav.queue') }}<p>Hello</p></div>")
    found = {f.name: fixed_words(f.read_text()) for f in tmp_path.glob("*.html")}
    assert {k: v for k, v in found.items() if v} == {"bad.html": ["Hello"]}


def test_every_catalog_key_is_used_by_a_template_or_by_python():
    sources = [f.read_text() for f in [*SRC.glob("*.py"), *TEMPLATES.glob("*.html")]
               if not f.name.startswith("i18n_") and f.name != "i18n.py"]
    blob = "\n".join(sources)
    # families built at run time: `f"status.{s}"` makes every `status.*` key reachable
    families = tuple(re.findall(r"""f['"]([a-z_][a-z_.]*\.)\{""", blob))
    unused = [k for k in i18n.CATALOG["en"]
              if not k.startswith(families) and not re.search(rf"""['"]{re.escape(k)}['"]""", blob)]
    assert unused == []
