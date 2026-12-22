"""The closing line of every check: how many items, how many checked, the names of the rest."""
from jsc_common.coverage import closing_line


def test_everything_checked():
    assert closing_line(3, [], "component", "in this change") == "Coverage: 3 components in this change, all checked."
    assert closing_line(1, [], "component", "in this change") == "Coverage: 1 component in this change, checked."


def test_the_rest_is_named_by_reason_in_the_order_given():
    left = [("Report:Monthly", "no rules for this type"), ("CustomField:Account.Old__c", "deleted"),
            ("Report:Weekly", "no rules for this type")]
    assert closing_line(5, left, "component", "in this change") == (
        "Coverage: 5 components in this change, 2 checked. Not checked: Report:Monthly, Report:Weekly (no rules for "
        "this type); CustomField:Account.Old__c (deleted).")


def test_nothing_checked_and_nothing_there_are_said_plainly():
    assert closing_line(1, [("Load", "not available yet")], "check", "for this change", "run", past="ran") == (
        "Coverage: 1 check for this change, none ran. Not run: Load (not available yet).")
    assert closing_line(0, [], "component", "in this change") == "Coverage: 0 components in this change, so nothing was checked."


def test_a_long_rest_is_counted_after_the_first_names():
    left = [(f"Report:R{number}", "no rules for this type") for number in range(14)]
    line = closing_line(14, left, "component", "in this change")
    assert "Report:R9 and 4 more (no rules for this type)" in line and "Report:R10" not in line
