import json

from autonome_context import cards

from test_triage import ON, deviation, enable, verdict  # noqa: F401  (the deviation fixture)
from test_web import client  # noqa: F401  (the client fixture)

STATE = json.dumps({"deviation": {"title": "Dict instead of a response model", "decision": "faster to write"},
                    "task": {"acceptance": ["returns a typed response"]},
                    "plan": {"out_of_scope": ["new endpoints"]}})


def judged(answers, **kw):
    return {**verdict("reject"), "state": STATE, "answers": answers, **kw}


def test_card_names_the_question_with_its_score_from_reject_at():
    doc = {"body": {"triage_history": [judged({"drops_coverage": "0.81", "narrower": "0.2", "required_by_plan": "0.1"})]}}
    card = cards.decision_card(doc, 0.7, "en")
    assert card["fez"] == "Dict instead of a response model" and card["por_que"] == "faster to write"
    assert card["pedia"] == {"acceptance": ["returns a typed response"], "out_of_scope": ["new endpoints"]}
    assert card["motivo_triage"] == ["weakens or removes a test, check or gate (0.81)",
                                     "the plan did not ask for this (0.10)"]
    assert [e["label"] for e in card["efeitos"]] == ["Accept", "Reject"] and card["veredito"] == "reject"
    pt = cards.decision_card(doc, 0.7, "pt-BR")
    assert pt["motivo_triage"][0] == "enfraquece ou remove um teste, check ou gate (0,81)"


def test_contradicts_alone_says_it_does_not_point_which():
    doc = {"body": {"triage_history": [judged({"contradicts": "0.8", "workaround": "0.1"})]}}
    [reason] = cards.decision_card(doc, 0.7, "pt-BR")["motivo_triage"]
    assert reason.startswith("contradiz a task ou alguma convenção, sem apontar qual")


def test_per_rule_answer_names_the_item_that_weighed():
    state = json.dumps({"task": {"acceptance": ["a one", "a two"]}, "plan": {"out_of_scope": ["new endpoints"]},
                        "conventions": [{"id": 12, "title": "Handlers stay thin", "rule": "r"}]})
    answers = {"contradicts_acceptance_1": "0.1", "contradicts_convention_12": "0.85",
               "contradicts_out_of_scope_1": "0.3", "contradicts": "0.85"}
    doc = {"body": {"triage_history": [judged(answers, state=state)]}}
    assert cards.decision_card(doc, 0.7, "en")["motivo_triage"] == ["contradicts Handlers stay thin (0.85)"]
    assert cards.decision_card(doc, 0.7, "pt-BR")["motivo_triage"] == ["contradiz Handlers stay thin (0,85)"]


def test_generic_contradicts_keeps_the_generic_phrase_with_a_state_that_has_conventions():
    state = json.dumps({"conventions": [{"id": 12, "title": "Handlers stay thin"}]})
    doc = {"body": {"triage_history": [judged({"contradicts": "0.85"}, state=state)]}}
    assert cards.decision_card(doc, 0.7, "en")["motivo_triage"] == [
        "contradicts the task or some convention, without pointing which (0.85)"]


def reasons(answers, state, lang="en"):
    doc = {"body": {"triage_history": [judged(answers, state=json.dumps(state))]}}
    return cards.decision_card(doc, 0.7, lang)["motivo_triage"]


RULES = {"task": {"acceptance": ["a one", "a two"]}, "plan": {"out_of_scope": ["new endpoints"]},
         "conventions": [{"id": 12, "title": "Handlers stay thin"}]}
GENERIC = "contradicts the task or some convention, without pointing which"


def test_per_rule_acceptance_and_out_of_scope_are_one_based():
    assert reasons({"contradicts_acceptance_2": "0.85", "contradicts": "0.85"}, RULES) == ["contradicts a two (0.85)"]
    assert reasons({"contradicts_out_of_scope_1": "0.8", "contradicts": "0.8"}, RULES) == [
        "contradicts new endpoints (0.80)"]


def test_per_rule_that_the_state_does_not_resolve_falls_back_to_the_generic_phrase():
    for q in ("contradicts_acceptance_9", "contradicts_acceptance_x", "contradicts_convention_99"):
        [reason] = reasons({q: "0.9", "contradicts": "0.9"}, RULES)
        assert reason.startswith(GENERIC)
    [reason] = reasons({"contradicts_convention_12": "0.9", "contradicts": "0.9"}, {})
    assert reason.startswith(GENERIC)


def test_per_rule_without_the_contradicts_key_still_names_the_item():
    assert reasons({"contradicts_convention_12": "0.9"}, RULES) == ["contradicts Handlers stay thin (0.90)"]


def test_long_and_non_string_items_are_cut_to_one_line():
    long = {"task": {"acceptance": ["x " * 300, {"k": "v"}]}}
    [reason] = reasons({"contradicts_acceptance_1": "0.9"}, long)
    assert len(reason) < 200 and "…" in reason
    assert reasons({"contradicts_acceptance_2": "0.9"}, long) == ['contradicts {"k": "v"} (0.90)']


def test_state_that_is_not_valid_json_gives_a_card_without_pedia_and_without_error():
    doc = {"body": {"triage_history": [judged({"drops_coverage": "0.9"}, state="{not json")]}}
    card = cards.decision_card(doc, 0.7, "en")
    assert card["pedia"] == {"acceptance": [], "out_of_scope": []}
    assert card["fez"] == "" and card["motivo_triage"] == ["weakens or removes a test, check or gate (0.90)"]


def test_a_non_numeric_note_in_answers_is_ignored():
    assert reasons({"drops_coverage": "high", "narrower": None, "required_by_plan": "0.9"}, RULES) == []


def test_contradicts_with_another_question_uses_the_contradicts_phrase():
    assert reasons({"contradicts": "0.85", "drops_coverage": "0.9"}, {}) == [
        "weakens or removes a test, check or gate (0.90)", "contradicts the task or a convention (0.85)"]


def precedent_doc(score):
    state = json.dumps({"deviation": {"title": "T"},
                        "human_choices": [{"id": 634, "title": "Sonnet for the reviewer", "status": "accepted"}]})
    return {"body": {"triage_history": [judged({"repeats_human_choice": score}, state=state, human_choice_of=634)]}}


def test_a_precedent_that_barely_repeats_stays_out_of_the_card():
    assert cards.decision_card(precedent_doc("0.04"), 0.7, "en")["precedente"] is None


def test_a_precedent_that_repeats_shows_with_the_title_of_the_choice():
    card = cards.decision_card(precedent_doc("0.9"), 0.7, "en")
    assert card["precedente"] == {"id": 634, "title": "Sonnet for the reviewer", "status": "accepted"}


def test_a_score_equal_to_reject_at_shows_the_precedent():
    assert cards.decision_card(precedent_doc("0.7"), 0.7, "en")["precedente"]["id"] == 634


def test_a_choice_missing_from_the_human_choices_shows_no_precedent():
    doc = precedent_doc("0.9")
    doc["body"]["triage_history"][0]["human_choice_of"] = 999
    assert cards.decision_card(doc, 0.7, "en")["precedente"] is None
    del doc["body"]["triage_history"][0]["human_choice_of"]
    assert cards.decision_card(doc, 0.7, "en")["precedente"] is None


def precedent_page(client, run_db, indexer, project, deviation, score):
    enable(run_db, indexer, project, ON)
    doc_id = deviation()
    entry = precedent_doc(score)["body"]["triage_history"][0]
    entry = {**verdict("escalate"), **{k: entry[k] for k in ("state", "answers", "human_choice_of")}}
    assert client.post(f"/api/decisions/{doc_id}/triage", json=entry).status_code == 200
    return client.get(f"/ui/p/{project}/documents/{doc_id}").text


def test_page_shows_the_precedent_when_it_repeats(client, project, run_db, indexer, deviation):
    shown = precedent_page(client, run_db, indexer, project, deviation, "0.9")
    assert "Repeats your earlier choice" in shown and "Sonnet for the reviewer" in shown


def test_page_hides_the_precedent_when_it_barely_repeats(client, project, run_db, indexer, deviation):
    hidden = precedent_page(client, run_db, indexer, project, deviation, "0.04")
    assert "Repeats your earlier choice" not in hidden
    assert 'id="decision-card"' in hidden


def test_without_triage_history_the_card_has_what_the_body_says():
    doc = {"body": {"title": "T", "decision": "D"}}
    card = cards.decision_card(doc, None, "en")
    assert (card["fez"], card["por_que"], card["motivo_triage"], card["veredito"]) == ("T", "D", [], "")
    assert len(card["efeitos"]) == 2


def judge(client, run_db, indexer, project, deviation, answers, yaml=ON):
    enable(run_db, indexer, project, yaml)
    doc_id = deviation()
    assert client.post(f"/api/decisions/{doc_id}/triage", json=judged(answers, verdict="escalate")).status_code == 200
    return client.get(f"/ui/p/{project}/documents/{doc_id}").text


def test_page_shows_the_card_before_the_state_json_and_without_js(client, project, run_db, indexer, deviation):
    page = judge(client, run_db, indexer, project, deviation, {"drops_coverage": "0.81"})
    assert "weakens or removes a test, check or gate (0.81)" in page
    assert "returns a typed response" in page and "new endpoints" in page
    assert page.index('id="decision-card"') < page.index("<details>")
    card = page[page.index('id="decision-card"'):page.index("<details>")]
    assert "<script" not in card and "Accept" in card and "Reject" in card


def test_page_renders_in_pt_br(client, project, run_db, indexer, deviation):
    page = judge(client, run_db, indexer, project, deviation, {"drops_coverage": "0.81"},
                 yaml=ON + "language: pt-BR\n")
    assert "enfraquece ou remove um teste, check ou gate (0,81)" in page
    assert "O que cada botão faz" in page and "O que foi feito" in page


def test_page_of_a_decision_without_triage_has_the_card(client, project, run_db, deviation):
    doc_id = deviation()
    page = client.get(f"/ui/p/{project}/documents/{doc_id}").text
    assert "Dict instead of a response model" in page and "What each button does" in page
    assert "Why it reached you" not in page
