"""Reading cards: what a human who decides needs to read before any JSON, built from the document alone."""

import json

from . import i18n

DEFAULT_REJECT_AT = 0.7
# Triage questions whose high answer is a problem, in the order the card lists them. The per-rule answers
# (`contradicts_<kind>_<ref>`) are listed where `contradicts` is, each naming the item that weighed.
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


MAX_ITEM = 140


def _item(value) -> str:
    """An item as one line, cut so a long acceptance does not swell the card's reason."""
    text = " ".join((value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)).split())
    return text if len(text) <= MAX_ITEM else text[:MAX_ITEM - 1] + "…"


def _rule_text(question: str, state: dict) -> str | None:
    """The item a per-rule question `contradicts_<kind>_<ref>` asked about, from the state the triage was shown."""
    _, _, rest = question.partition("contradicts_")
    for kind, items in (("acceptance", (state.get("task") or {}).get("acceptance")),
                        ("out_of_scope", (state.get("plan") or {}).get("out_of_scope"))):
        prefix = kind + "_"
        if rest.startswith(prefix) and rest[len(prefix):].isdigit():
            i = int(rest[len(prefix):]) - 1
            return _item(items[i]) if isinstance(items, list) and 0 <= i < len(items) else None
    if rest.startswith("convention_"):
        ref = rest[len("convention_"):]
        found = next((c for c in state.get("conventions") or [] if isinstance(c, dict) and str(c.get("id")) == ref), None)
        return _item(found.get("title") or f"#{ref}") if found else None
    return None


def _reasons(answers: dict, reject_at: float, lang: str, state: dict | None = None) -> list[str]:
    scores = {k: s for k, v in answers.items() if (s := _score(v)) is not None}
    per_rule = [q for q in scores if q.startswith("contradicts_") and scores[q] >= reject_at
                and _rule_text(q, state or {}) is not None]
    flagged = [q for q in FLAGS if q in scores and scores[q] >= reject_at]
    out = []
    for q in flagged:
        if q == "contradicts" and per_rule:
            out += [i18n.t("card.q.contradicts_item", lang, item=_rule_text(r, state or {}), score=_fmt(scores[r], lang))
                    for r in per_rule]
            continue
        key = "card.q.contradicts_alone" if flagged == ["contradicts"] and q == "contradicts" else f"card.q.{q}"
        out.append(i18n.t(key, lang, score=_fmt(scores[q], lang)))
    if not any(q == "contradicts" for q in flagged):
        out += [i18n.t("card.q.contradicts_item", lang, item=_rule_text(r, state or {}), score=_fmt(scores[r], lang))
                for r in per_rule]
    if REQUIRED in scores and scores[REQUIRED] < reject_at:
        out.append(i18n.t(f"card.q.{REQUIRED}", lang, score=_fmt(scores[REQUIRED], lang)))
    return out


def _precedent(entry: dict, state: dict, reject_at: float) -> dict | None:
    """The earlier human choice the decision repeats, only when the triage found it a real repeat
    (`repeats_human_choice` at or above `reject_at`); below that it stays in the collapsed JSON."""
    score = _score((entry.get("answers") or {}).get("repeats_human_choice"))
    if score is None:
        score = _score(entry.get("repeats_human_choice"))
    if score is None or score < reject_at:
        return None
    choice_id = entry.get("human_choice_of")
    found = next((c for c in state.get("human_choices") or [] if isinstance(c, dict) and c.get("id") == choice_id), None)
    if not found:
        return None
    return {"id": found["id"], "title": found.get("title") or "", "status": found.get("status") or ""}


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


def review_card(task: dict, lang: str = i18n.DEFAULT) -> dict:
    """The card of a review after merge: what the merged task did, what it asked and what each button does."""
    body = task.get("body") or {}
    summary = " ".join(str(body.get("summary") or body.get("spec") or "").split())
    return {
        "fez": body.get("title") or "",
        "resumo": summary if len(summary) <= 400 else summary[:399] + "…",
        "pedia": [str(a) for a in body.get("acceptance") or []],
        "efeitos": [{"label": i18n.t("mcp.review.reviewed", lang), "text": i18n.t("mcp.review.reviewed_effect", lang)},
                    {"label": i18n.t("mcp.review.fix", lang), "text": i18n.t("card.effect_fix", lang)}],
    }


def fix_options(task: dict, extra: list[dict] | tuple = ()) -> list[dict]:
    """What the fix task could prove, to ask for a fix with: each acceptance item of the merged task, then the
    extra sources (dicts with text and source, e.g. risks), then "other" (free text). Ids are 1, 2, ... then "other"."""
    items = [(str(a), "acceptance") for a in (task.get("body") or {}).get("acceptance") or []]
    items += [(str(r["what_can_go_wrong"]), f"risk:{r['id']}")
              for r in ((task.get("body") or {}).get("after_merge_review") or {}).get("risks") or []
              if r.get("what_can_go_wrong")]
    items += [(str(e["text"]), str(e.get("source") or "extra")) for e in extra]
    out = [{"id": str(i), "text": text, "source": source} for i, (text, source) in enumerate(items, start=1)]
    return out + [{"id": OTHER, "text": "", "source": OTHER}]


def fix_risk_ids(task: dict, option: str | None) -> list[int]:
    """The risk a chosen fix option came from (empty for any other option), to tie the escape to it."""
    match = next((o for o in fix_options(task) if o["id"] == (option or "").strip()), None)
    source = (match or {}).get("source", "")
    return [int(source.split(":", 1)[1])] if source.startswith("risk:") else []


def fix_request(task: dict, option: str | None, note: str = "", extra: list[dict] | tuple = (),
                lang: str = i18n.DEFAULT) -> tuple[str, list[str]] | None:
    """The reason and the acceptance of the fix task for the chosen option; None when no option was chosen (the
    free-text reason alone is the instruction). A note written next to a listed option is kept in the reason.
    Raises BadOption for an id that is not an option and for "other" without text."""
    option = (option or "").strip()
    if not option:
        return None
    match = next((o for o in fix_options(task, extra) if o["id"] == option), None)
    if not match:
        raise BadOption(i18n.t("card.fix_bad_option", lang, option=option, id=task.get("id")))
    note = note.strip()
    text = note if match["id"] == OTHER else match["text"]
    if not text:
        raise BadOption(i18n.t("card.fix_other_empty", lang))
    reason = text if match["id"] == OTHER or not note else f"{text}\n\n{note}"
    return reason, [f"a test proves: {text}", "the feature's gate passes"]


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
        "precedente": _precedent(entry, state, reject_at),
        "fez": deviation.get("title") or body.get("title") or "",
        "por_que": deviation.get("decision") or body.get("decision") or "",
        "pedia": {"acceptance": [str(a) for a in task.get("acceptance") or []],
                  "out_of_scope": [str(a) for a in plan.get("out_of_scope") or []]},
        "motivo_triage": _reasons(entry.get("answers") or {}, reject_at, lang, state),
        "efeitos": [{"label": i18n.t("verb.accepted", lang), "text": i18n.t("card.effect_accept", lang)},
                    {"label": i18n.t("verb.rejected", lang), "text": i18n.t("card.effect_reject", lang)}],
        "veredito": i18n.t(f"card.verdict.{verdict}", lang) if verdict in ("accept", "reject", "escalate") else "",
    }
