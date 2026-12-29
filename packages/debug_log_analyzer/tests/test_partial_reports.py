"""Partial reports, interrupted log reads and nested statements."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jsc_loganalyzer import cli, code_analyzer, parsers


def test_relative_report_belongs_to_analyzer_directory(tmp_path, monkeypatch):
    cwd = tmp_path / "project"
    cwd.mkdir()
    monkeypatch.chdir(tmp_path)
    original = tmp_path / "report.json"
    original.write_bytes(b"local notes")

    def fake(cmd, **kwargs):
        report = Path(kwargs["cwd"]) / cmd[cmd.index("--output-file") + 1]
        report.write_bytes(b'{"violations":[]}')
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(code_analyzer, "run_tool", fake)
    try:
        assert code_analyzer.run_code_analyzer(None, "report.json", cwd=str(cwd)) == {"violations": []}
    finally:
        assert original.read_bytes() == b"local notes"


@pytest.mark.parametrize("report", [[], {"violationCounts": {"total": 1, "sev1": 1}},
                                    {"violationCounts": {"total": 1}, "violations": []}])
def test_incomplete_report_is_not_a_clean_result(tmp_path, report):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert code_analyzer.main(["--json-input", str(path)]) == 2


def test_one_response_cannot_cover_two_requests():
    lines = ["|CALLOUT_REQUEST|GET /a", "|CALLOUT_REQUEST|GET /b", "|CALLOUT_RESPONSE|200 OK"]
    assert len(parsers.parse_missing_callout_response("\n".join(lines), lines)) == 1


def test_debug_continuation_is_not_a_fatal_event():
    lines = ["09:00:00.0 (1)|USER_DEBUG|[1]|DEBUG|Example", "|FATAL_ERROR|example"]
    assert not parsers.parse_unhandled_exception("\n".join(lines), lines)
    assert parsers.parse_unhandled_exception(lines[1], lines[1:])


def test_unreadable_listing_is_not_an_empty_org(monkeypatch):
    response = json.dumps({"result": {"records": [{}], "totalSize": 1}})
    monkeypatch.setattr(cli, "run_tool", lambda *args, **kw: SimpleNamespace(returncode=0, stdout=response))
    with pytest.raises(cli.LogFetchError):
        cli.fetch_recent_logs("acme", None, 5)


@pytest.mark.parametrize("inner", ["LIMIT 1", "WHERE Name = 'Acme'"])
def test_child_query_does_not_restrict_parent(inner):
    query = f"|SOQL_EXECUTE_BEGIN|[1]|Aggregations:1|SELECT Id, (SELECT Id FROM Contacts {inner}) FROM Account"
    assert parsers.parse_unbounded_soql(query, [query])
    assert not parsers.parse_unbounded_soql(query, [query + " LIMIT 5"])


def test_unread_and_eventless_logs_both_count(monkeypatch, capsys):
    bodies = iter([{"result": {"records": [{"Id": "a"}, {"Id": "b"}]}}, "64.0 APEX_CODE,NONE", ""])

    def fake(*args, **kw):
        body = next(bodies)
        return SimpleNamespace(returncode=0 if body else 1, stdout=json.dumps(body) if isinstance(body, dict) else body)

    monkeypatch.setattr(cli, "run_tool", fake)
    assert cli.main(["--target-org", "acme", "--since", "2026-12-01T00:00:00Z", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["logs_unread"] == 1 and report["logs_without_events"] == 1
    assert {entry["name"] for entry in report["coverage"]["not_checked"]} == {"a", "b"}
