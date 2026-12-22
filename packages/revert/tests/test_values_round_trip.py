"""An undo writes the old values back through `sf data update record --values`: what the CLI reads must be what was
captured. Expected readings were taken from the parser of Salesforce CLI 2.161.16 (plugin-data, dataUtils.js)."""
import json

import pytest

from jsc_revert import revert_planner as rp
from jsc_revert.update_fields import read_as_sf


def planned(before):
    manifest = {"operation_type": "data_record_update", "snapshot_id": "snapAbc", "org": {"alias": "sf-x"},
                "payload": {"object_api_name": "Product2", "record_id": "01t000000000001AAA",
                            "before_row": {"Id": "01t000000000001AAA", **before}, "fields_updated": list(before)}}
    command = rp.build_revert_command(manifest, None)
    return None if command is None else command[command.index("--values") + 1]


@pytest.mark.parametrize("before", [
    {"Width__c": '6"', "Height__c": '4"'},
    {"Size__c": '6"x4"'},
    {"Name": '"Acme"'},
    {"Note__c": 'He said "hi"', "Phone": "123"},
    {"Name": "a\u00a0b", "Phone": "1"},                  # JavaScript splits at a no-break space too
    {"Name": "a\ufeffb", "Phone": "1"},
    {"Note__c": "one\r\ntwo", "Phone": "1"},
    {"Name": "", "Phone": "1"},
    {"Note__c": "{not json}", "Phone": "1"},
    {"Flag__c": True, "Other__c": False, "Count__c": 5.0},
])
def test_the_cli_reads_back_every_value_that_was_captured(before):
    written = read_as_sf(planned(before))
    assert written == {k: v if isinstance(v, (str, bool)) else str(v) for k, v in before.items()}


@pytest.mark.parametrize("value", ['{"a": 1}', "[{}]", "true", " False ", "O'Brien"])
def test_a_text_value_the_cli_would_change_is_left_for_a_manual_restore(value):
    """The CLI turns JSON text into an object and the word true into a checkbox value."""
    assert planned({"Note__c": value, "Phone": "1"}) is None


@pytest.mark.parametrize("values,expected", [
    ("""Width__c=6" Height__c=4\"""", {"Width__c": "6 Height__c=4"}),
    ("Name=O'Brien Phone=1", {"Name": "O'Brien", "Phone": "1"}),
    ('J__c={"a":1}', {"J__c": '{a:1}'}),
    ("""J__c='{"a":1}'""", {"J__c": {"a": 1}}),
    ("B__c=TRUE", {"B__c": True}),
    ("Name", None),
])
def test_the_reading_matches_the_cli(values, expected):
    assert read_as_sf(values) == expected, json.dumps(expected)


def undo(tmp_path, monkeypatch, values, after, operation="revert"):
    from argparse import Namespace
    from jsc_revert.wrappers import data_update as update

    class Context:
        def __init__(self, **kwargs):
            self.org, self.snap_dir = Namespace(is_production=False), tmp_path
            self.manifest = {"operation_type": kwargs["operation_type"], "payload": {}}
        def __getattr__(self, name):
            return lambda *a, **k: 0
    rows = iter([{"Id": "001000000000001AAA"}, after])
    monkeypatch.setattr(update.c, "WrapperContext", Context)
    monkeypatch.setattr(update, "_query_record", lambda *a: next(rows))
    monkeypatch.setattr(update.c, "run_sf_subprocess", lambda *a, **k: (0, '{"result": {"success": true}}', ""))
    return update.run(Namespace(target_org="x", sobject="Account", record_id="001000000000001AAA", values=values,
                                operation_type=operation, parent_snapshot_id="snapAbc", invoking_intent=None))


@pytest.mark.parametrize("values,after", [
    ("Name='Old Name' Count__c=5.0 Flag__c=False", {"Name": "Old Name", "Count__c": 5, "Flag__c": False}),
    ("name='6\" pipe' Note__c=''", {"Name": '6" pipe', "Note__c": None}),
])
def test_an_undo_that_reads_back_as_written_succeeds(tmp_path, monkeypatch, capsys, values, after):
    assert undo(tmp_path, monkeypatch, values, after) == 0
    assert "does not hold" not in capsys.readouterr().err


def test_an_undo_the_org_did_not_keep_is_not_reported_as_done(tmp_path, monkeypatch, capsys):
    """A flow, trigger or validation in the org can change a field again right after the write."""
    after = {"Name": "Old Name", "Stage__c": "private value"}
    assert undo(tmp_path, monkeypatch, "Name='Old Name' Stage__c=Draft Gone__c=1", after) == 21
    err = capsys.readouterr().err
    assert "does not hold the old value of Gone__c, Stage__c" in err and "private value" not in err


def test_an_ordinary_update_is_not_judged_by_its_read_back(tmp_path, monkeypatch):
    assert undo(tmp_path, monkeypatch, "Stage__c=Draft", {"Stage__c": "Open"}, "data_record_update") == 0
