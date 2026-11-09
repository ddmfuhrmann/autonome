"""Text catalog for the UI and for texts built by code, in en and pt-BR (the project's `language`)."""

from . import i18n_config, i18n_pages, i18n_texts

DEFAULT = "en"

CATALOG: dict[str, dict[str, str]] = {
    "en": {
        "nav.primary": "Primary",
        "nav.switch_project": "Switch project",
        "nav.process": "Process",
        "nav.features": "Features",
        "nav.queue": "Queue",
        "nav.approvals": "Approvals",
        "nav.waves": "Waves",
        "nav.verdicts": "Verdicts",
        "nav.memory": "Memory",
        "nav.search": "Search",
        "nav.documents": "Documents",
        "nav.insights": "Insights",
        "nav.tuning": "Tuning",
        "nav.conventions": "Conventions",
        "nav.risks": "Risks",
        "nav.settings": "Settings",
        "nav.lab": "Lab",
        "nav.waiting": " waiting",
        "nav.to_review": " to review",
        "nav.to_review_title": "merged, review when you like",
        "side.paused": "Paused by {by}",
        "side.running": "Running",
        "side.counts": "{running} running · {on_hold} on hold · {waiting} waiting on you",
        "side.idle": "Nothing running · {pending} pending",
        "side.handoffs": "{n} handoff",
        "side.handoffs_plural": "{n} handoffs",
        "side.handoff_writer": "Handoff writer ran {ago}",
        "header.breadcrumb": "Breadcrumb",
    },
    "pt-BR": {
        "nav.primary": "Principal",
        "nav.switch_project": "Trocar de projeto",
        "nav.process": "Processo",
        "nav.features": "Features",
        "nav.queue": "Fila",
        "nav.approvals": "Aprovações",
        "nav.waves": "Ondas",
        "nav.verdicts": "Veredictos",
        "nav.memory": "Memória",
        "nav.search": "Busca",
        "nav.documents": "Documentos",
        "nav.insights": "Insights",
        "nav.tuning": "Ajustes",
        "nav.conventions": "Convenções",
        "nav.risks": "Riscos",
        "nav.settings": "Configurações",
        "nav.lab": "Laboratório",
        "nav.waiting": " esperando",
        "nav.to_review": " para revisar",
        "nav.to_review_title": "já mergeado, revise quando quiser",
        "side.paused": "Pausado por {by}",
        "side.running": "Rodando",
        "side.counts": "{running} rodando · {on_hold} em espera · {waiting} esperando por você",
        "side.idle": "Nada rodando · {pending} pendentes",
        "side.handoffs": "{n} handoff",
        "side.handoffs_plural": "{n} handoffs",
        "side.handoff_writer": "O escritor de handoff rodou {ago}",
        "header.breadcrumb": "Trilha de navegação",
    },
}


CATALOG["en"].update(i18n_texts.EN)
CATALOG["pt-BR"].update(i18n_texts.PT)
CATALOG["en"].update(i18n_pages.EN)
CATALOG["pt-BR"].update(i18n_pages.PT)
CATALOG["en"].update(i18n_config.EN)
CATALOG["pt-BR"].update(i18n_config.PT)


def has(key: str) -> bool:
    return key in CATALOG[DEFAULT]


def lang_of(gate_config) -> str:
    """pt-BR when the project's `language` starts with pt, else en (also with no gate config)."""
    language = (getattr(gate_config, "language", "") or "").strip().lower()
    return "pt-BR" if language.startswith("pt") else DEFAULT


def text(key: str, lang: str = DEFAULT) -> str:
    """The unformatted text for `key` in `lang`; falls back to en, raises KeyError if missing in both."""
    found = CATALOG.get(lang, {}).get(key)
    return CATALOG[DEFAULT][key] if found is None else found


def t(key: str, lang: str = DEFAULT, **kw) -> str:
    """The text for `key` in `lang`, formatted with kw; falls back to en, raises KeyError if missing in both."""
    return text(key, lang).format(**kw)
