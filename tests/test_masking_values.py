"""Details shared between documents, masked and then restored."""
from pathlib import Path
import re

import pytest

from test_masking_command import desk, run, shelf
from torque.masking import models, tokens
from torque.masking.finder import FinderProblem, find
from torque.masking.spans import Span

NO_HITS = [("one", lambda text: [])]


def test_listed_word_survives_discarded_label():
    text = "Name: Case Street"
    masked, _, _ = tokens.mask([text], [find(text, NO_HITS, ["Case"])])
    assert "Case" not in masked[0]


def test_case_sensitive_record_ids_round_trip():
    texts = ["001D000000IRFma", "001d000000IRFma"]
    masked, values, _ = tokens.mask(texts, [find(t, NO_HITS) for t in texts])
    assert masked == ["SALESFORCE_ID_001", "SALESFORCE_ID_002"]
    assert [tokens.restore(m, values)[0] for m in masked] == texts


@pytest.mark.parametrize("kinds", [("USERNAME", "USERNAME"), ("PHONE", "SALESFORCE_ID"), ("ID_NUMBER", "USERNAME")])
def test_record_ids_a_model_calls_something_else_stay_apart(kinds):
    """Two IDs that differ only in case are two records, whatever a model takes them for."""
    first, second = "003Hp00001AbCdEIAZ", "003Hp00001abcdeIAZ"
    text = f"The record is {first}; another one is {second}. Again {first}."

    def model(text):
        return [Span(m.start(), m.start() + 18, kinds[m[0] == second], 0.4, "one") for m in re.finditer("003Hp.{13}", text)]
    masked, values, _ = tokens.mask([text], [find(text, [("one", model)])])
    assert first not in masked[0] and second not in masked[0]
    assert tokens.restore(masked[0], values) == (text, 0)


def test_names_keep_one_placeholder_whatever_their_case():
    texts = ["Name: Ari Sample", "Name: ARI SAMPLE"]
    masked, _, _ = tokens.mask(texts, [find(t, NO_HITS) for t in texts])
    assert masked == ["Name: PERSON_001", "Name: PERSON_001"]


@pytest.mark.parametrize("word", ["the", "she"])
def test_a_small_word_a_model_takes_for_a_name_stays_readable(word):
    text = f"We met Ari Sample, {word} intake manager. Then {word} office wrote back."

    def model(text):
        at = text.index(word)
        return [Span(at + 1, at + len(word), "PERSON", 0.025, "one"), Span(7, 17, "PERSON", 0.9, "one")]
    masked, _, _ = tokens.mask([text], [find(text, [("one", model)])])
    assert masked == [f"We met PERSON_001, {word} intake manager. Then {word} office wrote back."]


def test_one_the_taken_for_a_name_does_not_hide_every_the():
    text = "The client in the example wrote. The office answered the client."

    def model(text):
        return [Span(1, 3, "PERSON", 0.025, "one")]
    masked, _, _ = tokens.mask([text], [find(text, [("one", model)])])
    assert masked == ["PERSON_001 client in the example wrote. The office answered the client."]


def test_a_small_word_with_a_capital_is_still_hidden():
    """A name can look like one: He, An, The."""
    text = "Ask The about it."
    masked, _, _ = tokens.mask([text], [find(text, [("one", lambda t: [Span(4, 7, "PERSON", 0.5, "one")])])])
    assert masked == ["Ask PERSON_001 about it."]
def test_listed_phrase_preserves_case_of_each_embedded_id():
    texts = ["Acme 001D000000IRFma", "Acme 001d000000IRFma", "ACME 001D000000IRFma"]
    masked, values, _ = tokens.mask(texts, [find(t, NO_HITS, texts[:1]) for t in texts])
    assert masked == ["WORD_001", "WORD_002", "WORD_001"]
    assert [tokens.restore(m, values) for m in masked] == [(texts[i], 0) for i in (0, 1, 0)]


@pytest.mark.parametrize("other", [
    "ADDRESS_0012", "ADDRESS_001123456789", "ADDRESS_002", "PERSON_001", "IP_ADDRESS_001",
])
def test_whole_unknown_placeholder_survives_between_known_neighbours(other):
    values = {"ADDRESS_001": "Acme"}
    text = "ADDRESS_001" + other + "ADDRESS_001"
    assert tokens.restore(text, values) == ("Acme" + other + "Acme", 1)


def test_only_what_looks_like_a_placeholder_of_torque_is_counted():
    text = "PERSON_002 ISO_27001 INV_2024 PHONE_003"
    assert tokens.restore(text, {}) == (text, 2)


@pytest.mark.parametrize("text", [
    "Ari_2024.csv", "Ari_001", "Ari_001_002", "ACME_Ari", "VIPAri", "BILLING_Ari_20241201", "Ari_Bea", "Ari_Bea_Ari",
    "AriBea", "2024_Ari_", "Ari7 Ari_7 Ari_7777", "X_001_Ari_001_X", "PERSON_Ari", "PERSON_001_Ari",
])
def test_what_was_masked_comes_back_whatever_it_touches(text):
    spans = sorted((Span(m.start(), m.end(), "PERSON", 1.0, "one") for m in re.finditer("Ari|Bea", text)),
                   key=lambda s: s.start)
    masked, values, _ = tokens.mask([text], [spans])
    assert "Ari" not in masked[0] and tokens.restore(masked[0], values)[0] == text


def test_every_type_a_finder_writes_is_known_to_restore():
    patterns = (Path(tokens.__file__).parent / "patterns.py").read_text(encoding="utf-8")
    written = {*models._GLINER.values(), *models._GLINER2, *re.findall(r'"([A-Z]{3,}(?:_[A-Z]+)*)"', patterns)}
    assert not written - tokens._TYPES - {"NFC"}


def test_saved_type_with_a_numbered_part_is_restored_as_a_whole():
    values = {"ACME_2026_ADDRESS_001": "Acme", "ADDRESS_001": "Beta"}
    assert tokens.restore("ACME_2026_ADDRESS_001", values, legacy_numbers=True) == ("Acme", 0)
    assert tokens.restore("ADDRESS_001_tag", values) == ("Beta_tag", 0)


def test_recognized_name_repeats_across_the_run(desk, monkeypatch):
    monkeypatch.setattr(models, "detectors", lambda: NO_HITS)
    result = desk.copy(desk.file("first.txt", "Ari Sample"), desk.file("second.txt", "Name: Ari Sample"))
    texts = [Path(d["copy"]).read_text(encoding="utf-8") for d in result["documents"]]
    assert texts == ["PERSON_001", "Name: PERSON_001"]


@pytest.mark.parametrize("other", ["İbeta Acme", "İbeta"])
def test_name_repeats_when_casefold_introduces_a_combining_mark(desk, monkeypatch, other):
    monkeypatch.setattr(models, "detectors", lambda: NO_HITS)
    result = desk.copy(desk.file("a.txt", "Name: İbeta Acme"), desk.file("b.txt", other))
    label, repeat = [Path(d["copy"]).read_text(encoding="utf-8") for d in result["documents"]]
    assert label == "Name: PERSON_001"
    assert repeat == ("PERSON_001" if " " in other else "PERSON_002")


def test_sample_card_before_expiry():
    text = "4111 1111 1111 1111 12/30"
    spans = find(text, NO_HITS)
    assert any(s.type == "CREDIT_CARD" and text[s.start:s.end] == text[:19] for s in spans)


def test_unlisted_ip_placeholder_is_not_a_street_address():
    values = {"IP_ADDRESS_001": "192.0.2.1", "ADDRESS_002": "12 Mock Road"}
    assert tokens.restore("IP_ADDRESS_002", values) == ("IP_ADDRESS_002", 1)
    assert tokens.restore("IP_ADDRESS_001ADDRESS_002", values) == ("192.0.2.112 Mock Road", 0)


@pytest.mark.parametrize("prefix,kind,short,long", [
    ("IP_", "ADDRESS", "12 Mock Road", "192.0.2.1"),
    ("PASS", "WORD", "Blue", "Sample"),
])
@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2)])
def test_prefix_cannot_turn_a_repeated_value_into_a_different_placeholder(prefix, kind, short, long, order):
    examples = [(long, prefix + kind, 0), (short, kind, 0), (prefix + short, kind, len(prefix))]
    texts = [examples[i][0] for i in order]
    spans = [[Span(start, len(text), name, 1.0, "one")] for text, name, start in (examples[i] for i in order)]
    copies, values, _ = tokens.mask(texts, spans)
    longer, bare, prefixed = (copies[order.index(i)] for i in range(3))
    assert prefixed == prefix + bare and prefixed != longer
    assert [tokens.restore(copy, values) for copy in copies] == [(text, 0) for text in texts]


def test_longer_placeholder_can_be_unlisted_or_already_literal():
    text = "IP_ADDRESS_001 IP_12 Mock Road"
    start = text.index("12 Mock Road")
    copies, values, counts = tokens.mask([text], [[Span(start, len(text), "ADDRESS", 1.0, "one")]])
    assert copies == ["IP_ADDRESS_001 IP_ADDRESS_002"] and counts == [{"ADDRESS": 1}]
    assert tokens.restore(copies[0], values) == (text, 1)
    old = {"IP_ADDRESS_001": "192.0.2.1", "ADDRESS_001": "12 Mock Road"}
    for legacy in (False, True):
        assert tokens.restore("IP_ADDRESS_001", old, legacy_numbers=legacy) == ("192.0.2.1", 0)


def test_same_length_model_damage_is_reported(shelf, capsys):
    assert run(capsys, "setup", "--yes")[0] == 0
    (shelf[2] / "tiny/deep/model.onnx").write_bytes(b"Weights")
    assert run(capsys, "status")[0] == 1
    with pytest.raises(FinderProblem):
        models.detectors()


def test_restored_limit_includes_tail(monkeypatch):
    monkeypatch.setattr(tokens, "_LONGEST", 20)
    with pytest.raises(ValueError, match="too long"):
        tokens.restore("PERSON_001 called.", {"PERSON_001": "Ari Sample from Acme"})


@pytest.mark.parametrize(("term", "name"), [("Acmé", "ACME\u0301"), ("Acme\u0301", "ACMÉ")])
def test_listed_accents_survive_a_change_of_unicode_spelling(term, name):
    text = "Beta " + name + "."
    masked, values, _ = tokens.mask([text], [find(text, NO_HITS, [term])])
    assert masked == ["Beta WORD_001."]
    assert tokens.restore(masked[0], values) == (text, 0)


def test_repeated_name_with_decomposed_accent_is_masked(desk, monkeypatch):
    monkeypatch.setattr(models, "detectors", lambda: NO_HITS)
    result = desk.copy(desk.file("a.txt", "Name: Acmé Beta"), desk.file("b.txt", "Acme\u0301 Beta"))
    texts = [Path(d["copy"]).read_text(encoding="utf-8") for d in result["documents"]]
    assert texts == ["Name: PERSON_001", "PERSON_001"]
