"""Partial reports, interrupted log reads and nested statements."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jsc_loganalyzer import cli, code_analyzer, parsers


def test_saved_report_with_utf8_signature(tmp_path):
    path = tmp_path / "report.json"
    path.write_bytes('{\r\n  "violations": []\r\n}\r\n'.encode("utf-8-sig"))
    assert code_analyzer.load_report(str(path)) == {"violations": []}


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


@pytest.mark.parametrize("counts", [None, {}, {"total": 1}, {"sev2": 0}])
def test_absent_counts_are_not_reported_as_zero(tmp_path, counts, capsys):
    report = {"violations": [{"severity": 1}]}
    if counts is not None:
        report["violationCounts"] = counts
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert code_analyzer.main(["--json-input", str(path)]) == 1
    out = capsys.readouterr().out
    assert "P0 (Critical): 1" in out
    assert "sev1=not reported" in out and "sev5=not reported" in out
    assert ("sev2=0" if counts and "sev2" in counts else "sev2=not reported") in out
    assert ("(total 1)" if counts and "total" in counts else "(total not reported)") in out


@pytest.mark.parametrize("count", [True, 1.0])
def test_count_with_the_wrong_type_is_not_proof(tmp_path, count):
    report = {"violations": [{"severity": 1}], "violationCounts": {"sev1": count}}
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="counts"):
        code_analyzer.load_report(str(path))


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


def test_damaged_file_gets_no_score(tmp_path, capsys):
    path = tmp_path / "acme.log"
    path.write_bytes(b"|FAT\xffL_ERROR|acme\n|EXECUTION_FINISHED")
    assert cli.main(["--log-file", str(path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["score"] is None


@pytest.mark.parametrize("status,result", [
    (1, {}), (False, {}), (0, {"done": False}), (0, {"done": 1}),
    (0, {"totalSize": 1}), (0, {"totalSize": False}),
    (0, {"records": [{"Id": "a"}, {"Id": "a"}]}),
])
def test_incomplete_log_query_is_not_a_result(monkeypatch, status, result):
    def fake(cmd, **kwargs):
        data = {"status": status, "result": {"records": [], **result}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))
    monkeypatch.setattr(cli, "run_tool", fake)
    with pytest.raises(cli.LogFetchError):
        cli.fetch_recent_logs("acme", None, 5)


def test_query_failure_has_no_score(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_tool", lambda *a, **k: SimpleNamespace(returncode=1))
    assert cli.main(["--target-org", "acme", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["score"] is None


@pytest.mark.parametrize("arg", [["--since", ""], ["--log-file", ""], ["--log-file", "acme"]])
def test_no_silent_source_switch(monkeypatch, arg, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "acme").write_text("|EXECUTION_FINISHED")
    monkeypatch.setattr(cli, "run_tool", lambda *a, **k: pytest.fail("unexpected lookup"))
    assert cli.main(["--target-org", "acme", *arg]) == 2


@pytest.mark.parametrize("failure", ["header", "encoding"])
def test_unusable_second_log_keeps_first_findings_with_error(monkeypatch, capsys, failure):
    def fake(cmd, **kwargs):
        if cmd[1] == "data":
            body = json.dumps({"result": {"records": [{"Id": "a"}, {"Id": "b"}]}})
        elif cmd[-1] == "a":
            body = "|FATAL_ERROR|System.DmlException: acme"
        elif failure == "encoding":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "acme")
        else:
            body = "APEX_CODE,NONE"
        return SimpleNamespace(returncode=0, stdout=body)
    monkeypatch.setattr(cli, "run_tool", fake)
    assert cli.main(["--target-org", "acme", "--since", "2026-01-01T00:00:00Z", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["logs_analyzed"] == 1 and data["summary"]["p0_count"] == 1
    assert data["coverage"]["not_checked"][0]["name"] == "b" and data["error"]


def test_a_broken_limit_must_not_hide_an_incomplete_check(tmp_path, capsys):
    path = tmp_path / "acme.log"
    path.write_text("Maximum CPU time: 98 out of 100\nNumber of SOQL queries: " + "9" * 5000 + " out of 100")
    assert cli.main(["--log-file", str(path), "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["score"] is None and data["error"]


@pytest.mark.parametrize("format_args", [[], ["--json"]])
def test_log_findings_leave_private_values_in_source(tmp_path, capsys, format_args):
    path = tmp_path / "acme.log"
    path.write_text("|CALLOUT_REQUEST|GET https://example.com/?q=private-acme\n"
                    "|FATAL_ERROR|System.DmlException: private-acme\n"
                    "|SOQL_EXECUTE_BEGIN|SELECT Id,(SELECT Id FROM Contacts WHERE Name='private-acme') FROM Account")
    assert cli.main(["--log-file", str(path), *format_args]) == 0
    out = capsys.readouterr().out
    assert "private-acme" not in out
    assert "System.DmlException" in out and "missing-callout-response" in out


def test_validation_does_not_reuse_a_passing_rule_or_another_execution():
    text = "\n".join(["|EXECUTION_STARTED", "|CODE_UNIT_STARTED|Acme on Account trigger event AfterUpdate",
                      "|VALIDATION_RULE|1|Beta", "|VALIDATION_PASS", "|VALIDATION_FAIL",
                      "|EXECUTION_STARTED", "|VALIDATION_FAIL", "|EXECUTION_FINISHED"])
    [failure] = parsers.parse_vr_inside_trigger(text, text.splitlines())
    assert "Beta" not in failure.message and "unnamed" in failure.message


def test_offline_analyzer_never_invokes_command_for_empty_input(monkeypatch):
    monkeypatch.setattr(code_analyzer, "run_tool", lambda *a, **k: pytest.fail("unexpected command"))
    assert code_analyzer.main(["--json-input", ""]) == 2


def test_analyzer_cannot_destroy_a_previous_report(monkeypatch, tmp_path):
    path = tmp_path / "acme.json"
    path.write_bytes(b"acme")
    monkeypatch.setattr(code_analyzer, "run_tool", lambda *a, **k: SimpleNamespace(returncode=1, stderr="", stdout=""))
    assert code_analyzer.main(["--output-file", str(path)]) == 2
    assert path.read_bytes() == b"acme"


@pytest.mark.parametrize("mode", ["failed", "damaged", "concurrent", "diagnostic", "denied"])
def test_analyzer_publishes_only_a_new_successful_report(monkeypatch, tmp_path, capsys, mode):
    path = tmp_path / "acme.json"

    def fake(cmd, **kwargs):
        if mode == "denied":
            raise PermissionError("private-acme")
        if mode == "concurrent":
            path.write_bytes(b"beta")
        if mode != "diagnostic":
            Path(cmd[cmd.index("--output-file") + 1]).write_text("{" if mode == "damaged" else '{"violations":[]}')
        return SimpleNamespace(returncode=int(mode == "failed"), stdout="", stderr="private-acme")

    monkeypatch.setattr(code_analyzer, "run_tool", fake)
    assert code_analyzer.main(["--output-file", str(path)]) == 2
    assert "private-acme" not in capsys.readouterr().err
    if mode == "concurrent":
        assert path.read_bytes() == b"beta"
    else:
        assert not path.exists()


@pytest.mark.parametrize("report", [
    {"versions": ["acme"], "violations": []},
    {"violations": [{"severity": 1, "locations": {"file": "acme"}}]},
    {"violations": [{"severity": 1, "locations": [1]}]},
    {"violations": [{"severity": 1, "locations": [{"file": "acme"}], "primaryLocationIndex": 2}]},
])
def test_malformed_report_details_are_not_evidence(tmp_path, report):
    path = tmp_path / "acme.json"
    path.write_text(json.dumps(report))
    assert code_analyzer.main(["--json-input", str(path)]) == 2


def test_each_execution_owns_its_errors_and_callouts():
    text = "\n".join(["|EXECUTION_STARTED", "|CALLOUT_REQUEST|GET /acme",
                      "|FATAL_ERROR|System.DmlException: acme", "|EXECUTION_FINISHED",
                      "|EXECUTION_STARTED", "|CALLOUT_RESPONSE|200 OK",
                      "|FATAL_ERROR|System.DmlException: acme", "|EXECUTION_FINISHED"])
    categories = [row.category for row in parsers.run_all_parsers(text)]
    assert categories.count("unhandled-exception") == 2
    assert categories.count("missing-callout-response") == 1


@pytest.mark.parametrize("severity", [0, -1, 6])
def test_unrecognized_saved_severity_is_not_a_clean_run(tmp_path, severity):
    path = tmp_path / "acme.json"
    path.write_text(json.dumps({"violations": [{"severity": severity}]}))
    assert code_analyzer.main(["--json-input", str(path)]) == 2


def test_trigger_context_keeps_record_lists_in_the_log():
    unit = "|CODE_UNIT_STARTED|Acme on Account trigger event AfterUpdate for [001000000000001AAA]"
    text = "\n".join([unit] * 8 + ["|VALIDATION_RULE|1|Beta", "|VALIDATION_FAIL|private-acme"])
    evidence = json.dumps([f.to_dict() for f in parsers.run_all_parsers(text)])
    assert "001000000000001AAA" not in evidence and "private-acme" not in evidence


def test_successful_report_can_be_read_from_final_path(monkeypatch, tmp_path):
    def fake(cmd, **kwargs):
        Path(cmd[cmd.index("--output-file") + 1]).write_text('{"violations":[]}')
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(code_analyzer, "run_tool", fake)
    path = tmp_path / "acme report.json"
    assert code_analyzer.main(["--output-file", str(path)]) == 0
    assert code_analyzer.load_report(str(path)) == {"violations": []}


def test_analyzer_on_a_volume_without_hard_links(tmp_path, monkeypatch):
    import errno
    import os

    def unsupported(*args, **kwargs):
        raise OSError(getattr(errno, "EOPNOTSUPP", errno.EPERM), "links unavailable")

    def run(cmd, **kwargs):
        Path(cmd[cmd.index("--output-file") + 1]).write_bytes(b'{"violations":[]}')
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(code_analyzer, "run_tool", run)
    path = tmp_path / "acme.json"
    assert code_analyzer.run_code_analyzer(None, str(path)) == {"violations": []}
    path.write_bytes(b"new")
    with pytest.raises(RuntimeError):
        code_analyzer.run_code_analyzer(None, str(path))
    assert path.read_bytes() == b"new"
