"""The optional masking part, with stand-in models. Every value here is made up."""
import json
import re
import unicodedata

import pytest

from torque.masking import finder, patterns, tokens
from torque.masking.finder import FinderProblem, find, unreadable_parts
from torque.masking.spans import Span, complete, merge_spans


def hit(text, part, kind="PERSON", score=.8, start=0):
    i = text.index(part, start)
    return Span(i, i + len(part), kind, score, "gliner2")


def stand_in(*wanted, name="stand-in"):
    """A model that finds exactly these (value, type) pairs."""
    def detect(text):
        return [Span(m.start(), m.end(), kind, .9, name)
                for value, kind in wanted for m in re.finditer(re.escape(value), text)]
    return name, detect


def values(text, spans):
    return [(s.type, text[s.start:s.end]) for s in spans]


# ---------------------------------------------------------------- whole values

@pytest.mark.parametrize("value,fragment,kind", [
    ("François", "anç", "PERSON"),
    ("Zoe\u0301", "oe", "PERSON"),
    ("O’Reed-Sato", "Reed", "PERSON"),
    ("شیرین\u200cنیا", "نیا", "PERSON"),
    ("مُحَمَّد", "ح", "PERSON"),
    ("👩🏽‍💻", "🏽", "PERSON"),
    ("🇮🇷", "🇷", "PERSON"),
    ("XK/258/29281", "258", "ID_NUMBER"),
    ("first.last+tag@example.test", "last", "EMAIL"),
    ("https://portal.test/a/name/123", "portal", "URL"),
    ("23B Mock Road", "Mock Road", "ADDRESS"),
    ("Test Lane #47", "Test Lane", "ADDRESS"),
    ("(212) 555-0123 ext. 23", "(212) 555-0123", "PHONE"),
])
def test_a_partly_found_value_is_masked_whole(value, fragment, kind):
    text = f"start🌼{value}👨‍👦 next"
    assert complete(text, [hit(text, fragment, kind)]) == [hit(text, value, kind)]


@pytest.mark.parametrize("value,parts,kind", [
    ("A. Test", [("A", "PERSON"), ("Test", "PERSON")], "PERSON"),
    ("XK 789", [("XK", "ACCOUNT_NUMBER"), ("789", "ID_NUMBER")], "ACCOUNT_NUMBER"),
    ("11 Pine Ln\nTestville, NY 00010", [("Pine Ln", "ADDRESS"), ("Testville", "LOCATION"),
                                        ("NY", "LOCATION"), ("00010", "ZIP")], "ADDRESS"),
])
def test_neighbouring_parts_of_one_value_are_joined(value, parts, kind):
    assert complete(value, [hit(value, *p) for p in parts]) == [hit(value, value, kind)]


def test_crossing_hits_keep_every_character_that_one_of_them_covers():
    text = "Anna Noon LLC"
    merged = merge_spans([hit(text, "Anna Noon"), hit(text, "Noon LLC", "ORG", .7)])
    assert "".join(text[s.start:s.end] for s in merged) == text


# ---------------------------------------------------------------- patterns beside the models

@pytest.mark.parametrize("kind,context,value", [
    ("EMAIL", "Email <{}>", "test+tag@sub.example.test"),
    ("PHONE", "Phone {}.", "+1 (202) 555-0102 ext. 123"),
    ("PHONE", "Tel {}", "+44 20 7946 0102"),
    ("SSN", "{}", "000-01-1234"),
    ("SSN", "SSN = {}", "123456789"),
    ("CREDIT_CARD", "Card: {}", "4111 1111 1111 1111"),
    ("ROUTING_NUMBER", "routing no: {}", "000000013"),
    ("ACCOUNT_NUMBER", "Bank Account #: {}", "000111121212"),
    ("SALESFORCE_ID", "https://crm.example.test/records/{}/view", "001D000000IRFma"),
    ("SALESFORCE_ID", '{{"sf":"{}"}}', "001D000000IRFmaIAH"),
    ("CASE_NUMBER", "Case No. {}", "AC-1079"),
    ("ID_NUMBER", '{{"member_id":"{}"}}', "AA-12345"),
    ("IP_ADDRESS", "src={}:443", "192.0.2.1"),
    ("URL", "see {}.", "https://{}@example.test/private?q=5".format("demo:p%40ss")),
])
def test_a_number_with_a_known_shape_is_found_without_a_model(kind, context, value):
    text = context.format(value)
    assert (kind, value) in values(text, patterns.shapes(text))


@pytest.mark.parametrize("kind,value", [
    ("EMAIL", "name@"),
    ("IP_ADDRESS", "256.99.1.0"),
    ("CREDIT_CARD", "4111-1111-1111-1112"),
    ("SALESFORCE_ID", "001D000000IRFmaIAX"),
])
def test_a_wrong_checksum_or_shape_is_not_taken_for_a_value(kind, value):
    assert kind not in [s.type for s in patterns.shapes(value)]


@pytest.mark.parametrize("text,address", [
    ("on 14 March 2026 at\n12 Mock Road, Unit 4", "12 Mock Road, Unit 4"),
    ("42 W. 3rd\nSt.\nSuite 7", "42 W. 3rd\nSt.\nSuite 7"),
    ("1234 Mock Hill Road, Apt 8C", "1234 Mock Hill Road, Apt 8C"),
    ("ref 86722\nThe fax from Dr. Sample", None),
])
def test_an_address_starts_at_its_own_house_number(text, address):
    assert [v for k, v in values(text, patterns.shapes(text)) if k == "ADDRESS"] == ([address] if address else [])


def test_own_words_are_found_whole_and_in_any_case():
    text = "🕊 Straße, STRASSE, Straßen, [A+B] A+Buzz"
    assert [text[s.start:s.end] for s in patterns.own_words(text, ["STRASSE", "A+B"])] == [
        "Straße", "STRASSE", "A+B"]


# ---------------------------------------------------------------- the finder

def test_a_name_found_once_is_masked_everywhere():
    text = "Ari Sample called.\nARI SAMPLE will call back. Sampler is a job."
    found = find(text, [("one", lambda t: [hit(t, "Ari Sample")])])
    assert values(text, found) == [("PERSON", "Ari Sample"), ("PERSON", "ARI SAMPLE")]


def test_a_first_name_alone_is_masked_when_the_full_name_was_found():
    text = "Mai Sample called. Mai will write; may need help. MAI, Mail and Sample too. The samples are in."
    found = find(text, [("one", lambda t: [hit(t, "Mai Sample")])])
    assert [text[s.start:s.end] for s in found] == ["Mai Sample", "Mai", "MAI", "Sample"]


@pytest.mark.parametrize("source", ["NFC", "NFD"])
@pytest.mark.parametrize("repeat", ["NFC", "NFD"])
@pytest.mark.parametrize("name", ["José Muñoz", "Noë\u0301l Díaz-León", "André-Marie D'Ávila", "Zoë O’Néill"])
def test_repeated_name_parts_keep_their_accents_and_original_offsets(source, repeat, name):
    full = unicodedata.normalize(source, name)
    first, last = unicodedata.normalize(repeat, name).split()
    texts = [f"🌼 {last}!", f"Ask {full}.", f"({first}) Jose, Munoz, Joséphine."]
    spans = finder.find_many(texts, [stand_in((full, "PERSON"))])
    for text, found, part in zip(texts, spans, (last, full, first)):
        assert values(text, found) == [("PERSON", part)]
        assert (found[0].start, found[0].end) == (text.index(part), text.index(part) + len(part))
    copies, replacements, _ = tokens.mask(texts, spans)
    assert copies == ["🌼 PERSON_001!", "Ask PERSON_002.", "(PERSON_003) Jose, Munoz, Joséphine."]
    assert [tokens.restore(copy, replacements) for copy in copies] == [(text, 0) for text in texts]


def test_small_words_and_initials_of_a_name_are_not_masked_alone():
    text = "A. de Sample came. A plan. De facto. Dr. Sample"
    found = find(text, [("one", lambda t: [hit(t, "A. de Sample")])])
    assert [text[s.start:s.end] for s in found] == ["A. de Sample", "Sample"]


def test_a_name_written_surname_first_is_one_value():
    text = "SAMPLE DEMO, ARI v. county. Bo Demo, Cy Test"
    found = find(text, [("one", lambda t: [hit(t, "SAMPLE DEMO"), hit(t, "ARI"), hit(t, "Bo Demo"), hit(t, "Cy Test")])])
    assert [text[s.start:s.end] for s in found] == ["SAMPLE DEMO, ARI", "Bo Demo", "Cy Test"]


@pytest.mark.parametrize("plain", [
    "full_name", "case_no", "record_id", "ssnLast4", "SSN", "Owner", "Telephone", "CaseNumber", "member_no",
    "Donor_Email__c", "npsp__Primary_Contact__r", "08:14:55", "1:18 pm", "v3.7.2", "P2",
])
def test_field_names_times_and_versions_stay_readable(plain):
    text = f"log: {plain} = Ari Sample"
    found = find(text, [("one", lambda t: [hit(t, plain, "ID_NUMBER"), hit(t, "Ari Sample")])])
    assert values(text, found) == [("PERSON", "Ari Sample")]


@pytest.mark.parametrize("value,kind", [
    ("ari_sample", "USERNAME"), ("Hope", "PERSON"), ("12.03.24", "DATE"), ("4417", "SSN"), ("P20417", "ID_NUMBER"),
    ("Mark", "PERSON"), ("192.0.2.1", "IP_ADDRESS"),
])
def test_a_value_that_only_resembles_a_field_name_is_still_masked(value, kind):
    text = f"log: {value} ok"
    assert values(text, find(text, [("one", lambda t: [hit(t, value, kind)])])) == [(kind, value)]


def test_initials_from_the_own_words_are_masked_wherever_they_stand_alone():
    text = "truck 2|noor example|4|KS\nKSA export"
    assert values(text, find(text, [stand_in(("noor example", "PERSON"))], ["KS"])) == [
        ("PERSON", "noor example"), ("WORD", "KS")]


def test_an_own_word_is_masked_even_when_it_is_a_field_name():
    assert values("the Owner", find("the Owner", [stand_in(("x", "PERSON"))], ["owner"])) == [("WORD", "Owner")]


def test_the_hits_of_all_models_patterns_and_own_words_are_combined():
    text = "Ari Sample, Project Bluebird, x@example.test"
    found = find(text, [stand_in(("Ari", "PERSON"), name="one"), stand_in(("Sample", "PERSON"), name="two")],
                 ["project bluebird"])
    assert values(text, found) == [("PERSON", "Ari Sample"), ("WORD", "Project Bluebird"),
                                   ("EMAIL", "x@example.test")]


def test_a_failing_model_stops_everything_and_its_message_holds_no_text():
    def broken(text):
        raise ValueError(f"cannot read {text}")
    with pytest.raises(FinderProblem) as error:
        find("Ari Sample", [stand_in(("Ari", "PERSON")), ("second", broken)])
    assert "second" in str(error.value) and "Ari" not in str(error.value)
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_a_model_that_answers_with_a_wrong_place_counts_as_failed():
    with pytest.raises(FinderProblem):
        find("short", [("one", lambda t: [Span(2, 99, "PERSON", .9, "one")])])


def test_without_a_model_nothing_is_looked_for():
    with pytest.raises(FinderProblem):
        find("Ari Sample", [])


@pytest.mark.parametrize("text,line", [
    ("From: a\nContent-Transfer-Encoding: base64\n\nQXJpIFNhbXBsZQ==", 2),
    ("ok\n" + "QXJpIFNhbXBsZSBjYWxsZWQgdG9kYXkg" * 4, 2),
    ('{"name": "\\u0041\\u0072\\u0069"}', 1),
    ("a\nb\n&#65;&#114;&#105;", 3),
    ("Subject: =?utf-8?B?QXJp?=", 1),
    ("name=%41%72%69%20%53", 1),
])
def test_encoded_parts_are_named_by_line_because_no_model_can_read_them(text, line):
    assert [part[0] for part in unreadable_parts(text)] == [line]


def test_ordinary_text_has_no_encoded_part():
    text = "A plain note, 100% done & sent.\nSee https://example.test/a%20b and 001D000000IRFmaIAH."
    assert unreadable_parts(text) == []


# ---------------------------------------------------------------- replacing and putting back

def test_one_person_gets_one_name_across_several_documents():
    texts = ["Ari Sample wrote.", "To ARI  SAMPLE and Bo Demo"]
    spans = [[hit(texts[0], "Ari Sample")], [hit(texts[1], "ARI  SAMPLE"), hit(texts[1], "Bo Demo")]]
    masked, replacements, counts = tokens.mask(texts, spans)
    assert masked == ["PERSON_001 wrote.", "To PERSON_001 and PERSON_002"]
    assert replacements == {"PERSON_001": "Ari Sample", "PERSON_002": "Bo Demo"}
    assert counts == [{"PERSON": 1}, {"PERSON": 2}]


def test_a_placeholder_that_is_already_in_a_text_is_not_used_again():
    texts = ["EMAIL_001 is a label", "x@example.test"]
    masked, replacements, _ = tokens.mask(texts, [[], [hit(texts[1], "x@example.test", "EMAIL")]])
    assert masked[1] == "EMAIL_002" and list(replacements) == ["EMAIL_002"]


def test_putting_back_is_exact_and_never_replaces_twice():
    assert tokens.restore("WORD_001WORD_002", {"WORD_001": "WORD_002", "WORD_002": "end"}) == ("WORD_002end", 0)


def test_putting_back_counts_placeholders_it_does_not_know():
    assert tokens.restore("PERSON_001 met PERSON_007", {"PERSON_001": "Ari"}) == ("Ari met PERSON_007", 1)


def test_more_than_999_values_keep_different_placeholders():
    names = [f"synthetic-{i:04d}" for i in range(1005)]
    text = "".join(names) + "25"
    size = len(names[0])
    spans = [Span(i * size, (i + 1) * size, "ID_NUMBER", .9, "one") for i in range(len(names))]
    masked, replacements, _ = tokens.mask([text], [spans])
    assert len(replacements) == len(names)
    assert tokens.restore(masked[0], replacements) == (text, 0)


def test_the_measured_result_is_stated_with_its_misses():
    from torque import masking
    assert re.search(r"\b\d+ of [\d,]+ details stayed readable", masking.MEASURED)
    assert "person" in masking.MEASURED and "read" in masking.MEASURED
    assert not re.search(r"\b(safe|anonymous|secure)\b", masking.MEASURED, re.I)
    json.dumps(masking.MEASURED)
