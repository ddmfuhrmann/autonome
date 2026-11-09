"""Reading cards: what a human who decides needs to read before any JSON, built from the document alone."""

import json

from . import i18n

DEFAULT_REJECT_AT = 0.7
# Triage questions whose high answer is a problem, in the order the card lists them.
FLAGS = ("narrower", "drops_coverage", "contradicts", "workaround", "rule_conflict")
REQUIRED = "required_by_plan"


def _state(entry: dict) -> dict:
    state = entry.get("state")
    if isinstance(state, str):
        try:
            state = json.loads(state)
        except ValueError:
            return {}
    return state if isinstance(state, dict) else {}


def _score(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(score: float, lang: str) -> str:
    text = f"{score:.2f}"
    return text.replace(".", ",") if lang == "pt-BR" else text


def _reasons(answers: dict, reject_at: float, lang: str) -> list[str]:
    scores = {k: s for k, v in answers.items() if (s := _score(v)) is not None}
    flagged = [q for q in FLAGS if q in scores and scores[q] >= reject_at]
    out = []
    for q in flagged:
        key = "card.q.contradicts_alone" if flagged == ["contradicts"] and q == "contradicts" else f"card.q.{q}"
        out.append(i18n.t(key, lang, score=_fmt(scores[q], lang)))
    if REQUIRED in scores and scores[REQUIRED] < reject_at:
        out.append(i18n.t(f"card.q.{REQUIRED}", lang, score=_fmt(scores[REQUIRED], lang)))
    return out


OTHER = "other"


class BadOption(ValueError):
    """The option sent to reject a decision is not one of its options."""


def reject_options(doc: dict) -> list[dict]:
    """What could have been meant to hold instead, to reject a decision with: each acceptance item of the task,
    each out-of-scope item of the plan and "other" (free text). Ids are 1, 2, ... then "other"."""
    asked = decision_card(doc)["pedia"]
    out = [{"id": str(i), "text": text, "source": source}
           for i, (text, source) in enumerate([(a, "acceptance") for a in asked["acceptance"]]
                                              + [(a, "out_of_scope") for a in asked["out_of_scope"]], start=1)]
    return out + [{"id": OTHER, "text": "", "source": OTHER}]


def chosen_acceptance(doc: dict, option: str | None, note: str = "") -> list[str] | None:
    """The acceptance an undo should carry for the chosen option; None keeps the original acceptance.
    Raises BadOption when the id is not one of the options."""
    option = (option or "").strip()
    if not option:
        return None
    match = next((o for o in reject_options(doc) if o["id"] == option), None)
    if not match:
        raise BadOption(f"option {option!r} is not one of the options of #{doc.get('id')}")
    if match["id"] == OTHER:
        return [note.strip()] if note.strip() else None
    return [match["text"]]


def decision_card(doc: dict, reject_at: float | None = None, lang: str = i18n.DEFAULT) -> dict:
    """The card of a decision: what was done and why, what the task and plan asked, why the triage sent it
    here, what each button does and the verdict. Without a triage history only the first and the effects."""
    body = doc.get("body") or {}
    entry = (body.get("triage_history") or [{}])[-1] or {}
    state = _state(entry)
    deviation = state.get("deviation") or {}
    task, plan = state.get("task") or {}, state.get("plan") or {}
    reject_at = DEFAULT_REJECT_AT if reject_at is None else reject_at
    verdict = entry.get("verdict")
    return {
        "fez": deviation.get("title") or body.get("title") or "",
        "por_que": deviation.get("decision") or body.get("decision") or "",
        "pedia": {"acceptance": [str(a) for a in task.get("acceptance") or []],
                  "out_of_scope": [str(a) for a in plan.get("out_of_scope") or []]},
        "motivo_triage": _reasons(entry.get("answers") or {}, reject_at, lang),
        "efeitos": [{"label": i18n.t("verb.accepted", lang), "text": i18n.t("card.effect_accept", lang)},
                    {"label": i18n.t("verb.rejected", lang), "text": i18n.t("card.effect_reject", lang)}],
        "veredito": i18n.t(f"card.verdict.{verdict}", lang) if verdict in ("accept", "reject", "escalate") else "",
    }
