"""Synthetic transport tests: no Salesforce/auth interactions are permitted."""
import json
import subprocess
import unittest
from unittest import mock

import pytest

from jsc_qa import dispatcher

JOB = "0AfVs000001ojZFKAY"
OTHER_JOB = "0Af0x000017yLUFCA2"
TARGET = "synthetic-client-a"


def deploy_result(**overrides):
    result = {
        "id": JOB, "status": "Succeeded", "done": True, "success": True,
        "checkOnly": False, "numberComponentErrors": 0, "numberTestErrors": 0,
        "details": {"componentSuccesses": [{
            "componentType": "Flow", "fullName": "Expected", "success": True,
        }]},
    }
    result.update(overrides)
    return result


def transport(body=None, *, code=200, status=0, headers=None, exit_code=0):
    return subprocess.CompletedProcess([], exit_code, json.dumps({
        "status": status,
        "result": {"statusCode": code, "headers": headers or {},
                   "body": body if body is not None else {"deployResult": deploy_result()}},
    }), "")


def dispatch():
    return dispatcher.dispatch_meta_api(TARGET, "synthetic metadata change",
                                       deploy_job_id=JOB, deploy_components=["Flow:Expected"])


class MetaApiTransportTests(unittest.TestCase):
    @pytest.mark.usefixtures("windows_sf_cmd")
    def test_foreign_cached_job_cannot_certify_selected_client(self):
        def fake_cli(command, **kwargs):
            # Reproduce the old report command's cache override: the request ID
            # and component match, and the foreign report emits no org identity.
            if command[1:4] == ["project", "deploy", "report"]:
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    "status": 0, "result": deploy_result(),
                }), "")
            self.assertEqual(command[1:4], ["api", "request", "rest"])
            self.assertEqual(command[command.index("--target-org") + 1], TARGET)
            return transport([{"errorCode": "INVALID_CROSS_REFERENCE_KEY"}], code=404,
                             exit_code=1)

        with mock.patch.object(dispatcher, "run_tool", side_effect=fake_cli) as run:
            result = dispatch()
        self.assertEqual(result.status, "ERROR")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1:4], ["api", "request", "rest"])

    def test_http_success_and_nested_failed_is_fail_even_with_exit_zero(self):
        report = deploy_result(status="Failed", done=True, success=False)
        with mock.patch.object(dispatcher.subprocess, "run",
                               return_value=transport({"deployResult": report})):
            result = dispatch()
        self.assertEqual(result.status, "FAIL")
        self.assertEqual(result.metadata["reported_job_id"], JOB)

    def test_wrong_job_is_rejected_even_with_http_success(self):
        with mock.patch.object(dispatcher.subprocess, "run", return_value=transport(
                {"deployResult": deploy_result(id=OTHER_JOB)})):
            result = dispatch()
        self.assertEqual(result.status, "ERROR")
        self.assertEqual(result.metadata["reported_job_id"], OTHER_JOB)

    def test_http_failure_cannot_become_pass_or_claimed_deploy_failure(self):
        for code in (301, 401, 403, 404, 429, 500, True, "200", None):
            for report in (deploy_result(), deploy_result(status="Failed", success=False)):
                with self.subTest(code=code, deploy_status=report["status"]):
                    with mock.patch.object(dispatcher.subprocess, "run", return_value=transport(
                            {"deployResult": report}, code=code)):
                        result = dispatch()
                    self.assertEqual(result.status, "ERROR")
                    self.assertEqual(result.raw_output, "")

    def test_malformed_body_is_error(self):
        for body in ("not-json", [], {}, {"deployResult": None}, {"deployResult": []}):
            with self.subTest(body=body):
                with mock.patch.object(dispatcher.subprocess, "run", return_value=transport(body)):
                    self.assertEqual(dispatch().status, "ERROR")

    def test_transport_failure_never_uses_successful_deploy_body(self):
        for status, exit_code in ((1, 0), (False, 0), (0, 1), (0, -9)):
            with self.subTest(status=status, exit_code=exit_code):
                with mock.patch.object(dispatcher.subprocess, "run", return_value=transport(
                        status=status, exit_code=exit_code)):
                    self.assertEqual(dispatch().status, "ERROR")

    def test_receipt_retains_legacy_shape_without_transport_headers(self):
        sentinel = "synthetic-cookie-must-not-be-retained"
        with mock.patch.object(dispatcher.subprocess, "run", return_value=transport(
                headers={"set-cookie": sentinel})):
            result = dispatch()
        self.assertEqual(result.status, "PASS")
        self.assertEqual(json.loads(result.raw_output), {"status": 0, "result": deploy_result()})
        self.assertNotIn(sentinel, repr(result))
        self.assertEqual(result.metadata["report_transport"], "sf_api_request_rest")
        self.assertEqual(result.metadata["report_http_status"], 200)

    def test_malformed_envelope_cannot_leak_arbitrary_content(self):
        sentinel = "synthetic-secret-in-invalid-status"
        with mock.patch.object(dispatcher.subprocess, "run", return_value=transport(
                status={"set-cookie": sentinel})):
            result = dispatch()
        self.assertEqual(result.status, "ERROR")
        self.assertNotIn(sentinel, repr(result))


if __name__ == "__main__":
    unittest.main()



class TestExactEvidence:
    def test_literal_wildcard_is_not_a_component(self, monkeypatch):
        reply = deploy_result()
        reply["details"]["componentSuccesses"][0]["fullName"] = "*"
        calls = []

        def run(*a, **kw):
            calls.append(a)
            return transport({"deployResult": reply})

        monkeypatch.setattr(dispatcher, "run_tool", run)
        result = dispatcher.dispatch_meta_api("acme", "A3", deploy_job_id=JOB, deploy_components=["Flow:*"])
        assert result.status == "ERROR" and not calls

    def test_readable_but_foreign_or_nested_manifest_is_invalid(self, tmp_path, monkeypatch):
        path = tmp_path / "package.xml"
        calls = []

        def run(*a, **kw):
            calls.append(a)
            return transport()

        monkeypatch.setattr(dispatcher, "run_tool", run)
        manifest = "<Package><types><members>Expected</members><name>Flow</name></types><version>65.0</version></Package>"
        for invalid in [manifest.replace("Expected", "Expected<other/>Beta"),
                        manifest.replace("<Package>", '<Package xmlns="urn:acme">'),
                        manifest.replace("</types>", "<member>Beta</member></types>")]:
            path.write_text(invalid, encoding="utf-8")
            result = dispatcher.dispatch_meta_api("acme", "A3", deploy_job_id=JOB, deploy_manifest=str(path))
            assert result.status == "ERROR" and not calls

    def test_unknown_xml_encoding_is_a_report_error(self, tmp_path):
        path = tmp_path / "package.xml"
        path.write_bytes(b'<?xml version="1.0" encoding="acme-unknown"?><Package/>')
        _, _, error = dispatcher._parse_deploy_manifest(str(path))
        assert error and str(path) not in error

    def test_contradictory_or_unreadable_json(self, monkeypatch):
        clean = transport()
        for text in [clean.stdout.replace('"success": true', '"success": false, "success": true', 1),
                     "[" * 2500 + "]" * 2500]:
            monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: subprocess.CompletedProcess([], 0, text, ""))
            assert dispatch().status == "ERROR"

    def test_decode_problem_is_a_report_error(self, monkeypatch):
        def unreadable(*a, **kw):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad output")

        monkeypatch.setattr(dispatcher, "run_tool", unreadable)
        assert dispatch().status == "ERROR"

    def test_case_sensitive_org_identity_and_its_long_form(self, monkeypatch):
        org = "00D00000000000A"
        for returned, status in [(org[:-1] + "a", "ERROR"), (org + "EAQ", "PASS"), (org, "PASS")]:
            reply = transport({"deployResult": deploy_result(orgId=returned)})
            monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: reply)
            result = dispatcher.dispatch_meta_api(org, "A3", deploy_job_id=JOB, deploy_components=["Flow:Expected"])
            assert result.status == status

    def test_other_target_cannot_be_stripped_away(self, monkeypatch):
        for field in ["root", "response", "body", "deployResult"]:
            reply = transport()
            envelope = json.loads(reply.stdout)
            response = envelope["result"]
            body = response["body"]
            location = {"root": envelope, "response": response, "body": body, "deployResult": body["deployResult"]}[field]
            location["targetOrgAlias"] = "beta" if field != "deployResult" else ["beta"]
            reply.stdout = json.dumps(envelope)
            monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: reply)
            assert dispatch().status == "ERROR"

    def test_missing_error_counts_are_unknown(self, monkeypatch):
        for key in ("numberComponentErrors", "numberTestErrors"):
            report = deploy_result()
            del report[key]
            monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: transport({"deployResult": report}))
            assert dispatch().status == "ERROR"

    def test_contradictory_detail_or_incomplete_counts(self, monkeypatch):
        for additions in [
            {"componentFailures": [{"success": False}]},
            {"runTestResult": {"failures": [{"name": "Acme"}]}},
            {"runTestResult": {"numFailures": 1}},
            {"componentFailures": "missing"},
            {"numberComponentsDeployed": 1, "numberComponentsTotal": 2},
            {"numberTestsCompleted": 0, "numberTestsTotal": 2},
        ]:
            report = deploy_result()
            (report if next(iter(additions)).startswith("number") else report["details"]).update(additions)
            monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: transport({"deployResult": report}))
            assert dispatch().status in ("ERROR", "FAIL")

    def test_a_deploy_without_tests_may_say_null(self, monkeypatch):
        report = deploy_result()
        report["details"]["runTestResult"] = None
        monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: transport({"deployResult": report}))
        assert dispatch().status == "PASS"

    @pytest.mark.parametrize("details", [{}, {"runTestResult": None}])
    @pytest.mark.parametrize("counts,expected", [
        ({"numberTestsCompleted": 0, "numberTestsTotal": 0}, "PASS"),
        ({"numberTestsCompleted": 2, "numberTestsTotal": 2}, "ERROR"),
        ({"numberTestsTotal": 2}, "ERROR"),
        ({"numberTestsCompleted": False, "numberTestsTotal": 0}, "ERROR"),
    ])
    def test_missing_test_results_cannot_come_with_tests_that_ran(self, monkeypatch, details, counts, expected):
        report = deploy_result(**counts)
        report["details"].update(details)

        def read(command, **kwargs):
            assert command == ["sf", "api", "request", "rest",
                               f"/services/data/v{dispatcher._META_API_REPORT_API_VERSION}/metadata/"
                               f"deployRequest/{JOB}?includeDetails=true",
                               "--method", "GET", "--target-org", TARGET, "--json"]
            return transport({"deployResult": report})

        monkeypatch.setattr(dispatcher, "run_tool", read)
        result = dispatch()
        assert result.status == expected
        if expected == "ERROR":
            assert "failure details or totals" in result.detail

    def test_completed_tests_with_results_still_confirm_the_totals(self):
        report = deploy_result(numberTestsCompleted=2, numberTestsTotal=2)
        report["details"]["runTestResult"] = {"numTestsRun": 2, "numFailures": 0, "failures": []}
        assert dispatcher._consistent_totals(report)

    def test_bad_report_fields_are_private(self, monkeypatch):
        for key in ("id", "status", "success", "done", "checkOnly", "numberTestErrors", "targetAlias"):
            report = deploy_result(**{key: "private Acme note"})
            monkeypatch.setattr(dispatcher, "run_tool", lambda *a, **kw: transport({"deployResult": report}))
            result = dispatch()
            assert result.status == "ERROR"
            assert "private Acme note" not in result.detail
