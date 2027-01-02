"""Plain-text rendering of the check reports. The JSON report is the source; text says the same."""
from __future__ import annotations

import os

from . import gaps

ALTERNATIVES = ("--changed-from RESULT.json (recommended: the components a dry-run reports as Created or Changed), "
                "--baseline DIR or --only Type:Name")


def scope_line(report: dict) -> str:
    s = report["scope"]
    n, by = s["in_scope"], s["by_status"]
    counts = ", ".join(f"{v} {k}" for k, v in by.items()) or "none"
    where = ", ".join(s["paths"])
    if s["mode"] == "all":
        return (f"Scope: everything under {where}: {n} component(s) in {s['files_read']} file(s). No change scope was "
                f"given, so whatever was retrieved is checked as if it were the change. To check only the change, "
                f"use {ALTERNATIVES}.")
    if s["mode"] == "changed-from":
        dr = s["deploy_result"] or {}
        kind = {True: "check-only", False: "deploy", None: "unspecified"}.get(dr.get("check_only"), "unspecified")
        return (f"Scope: {n} component(s) the {kind} result {s['source']} reports as Created, Changed or Failed "
                f"({counts}); {s['unchanged_not_checked']} unchanged not checked; {s['outside_the_change']} other "
                f"component(s) under {where} are not in the result.")
    if s["mode"] == "baseline":
        return (f"Scope: {n} component(s) new or changed against the baseline {s['source']} ({counts}); "
                f"{s['unchanged_not_checked']} unchanged not checked.")
    if s["mode"] == "only":
        return (f"Scope: {n} component(s) named with --only; {s['outside_the_change']} other component(s) under "
                f"{where} were read for context only.")
    return (f"Scope: {n} component(s) in the files and folders given; {s['outside_the_change']} component(s) around "
            "them were read for context only.")


def _label(f: dict, mode: str) -> str:
    if f["inherited"] is True:
        return " [inherited]"
    if f["inherited"] is False and mode == "baseline" and f["component"]["status"] == "changed":
        return " [new in this change]"
    return ""


def _look_first(findings: list[dict]) -> list[str]:
    """One line near the end of a long report, where a terminal shows it: what to look at. The command ends
    without an error code for a warning (`--fail-on` changes that), so a reader could take the end for a pass."""
    new = [f for f in findings if f["severity"] in ("error", "warning") and f["inherited"] is not True]
    if not new:
        return []
    counts = [f"{n} {word}{'' if n == 1 else 's'}" for word in ("error", "warning")
              if (n := sum(f["severity"] == word for f in new))]
    named = list(dict.fromkeys(f"{f['rule']} in {f['component']['name']}" for f in new))
    more = f" and {len(named) - 3} more" if len(named) > 3 else ""
    return [f"Look at this first: {' and '.join(counts)}, {', '.join(named[:3])}{more}. "
            "This check only read files; it deployed nothing."]


def metadata_text(report: dict) -> str:
    lines = [scope_line(report)]
    s = report["scope"]
    for item in s["not_found"]:
        state = f" ({item['state']})" if item.get("state") else ""
        lines.append(f"Not found under the checked folder: {item['type']}:{item['name']}{state}")
    if s["ignored_by_config"]:
        lines.append(f"{s['ignored_by_config']} component(s) skipped by {report['ignored']['config']}.")
    current = None
    for f in report["findings"]:
        c = f["component"]
        group = (c["type"], c["name"], f["file"])
        if group != current:
            current = group
            lines.append("")
            status = f" ({c['status']})" if c["status"] != "unknown" else ""
            lines.append(f"{c['type']} {c['name']}{status}  {f['file']}")
        at = f":{f['line']}" if f["line"] else ""
        confirmed = f" (also {', '.join(f['confirmed_by'])})" if f["confirmed_by"] else ""
        lines.append(f"  {f['severity']:<7} {f['rule']}{at}{_label(f, s['mode'])}{confirmed}")
        lines.append(f"          {f['message']}")
        lines.append(f"          Do: {f['action']}")
    if report.get("lessons"):
        lines += ["", "From earlier work (lessons):", report["lessons"]]
    lines += ["", report["analyzer"]["summary"], *_look_first(report["findings"])]
    t = report["totals"]
    inherited = f", {t['inherited']} inherited" if t["inherited"] else ""
    own_only = report["analyzer"]["status"] == "not-installed"
    if not report["findings"]:
        if not report["coverage"]["checked"] and not s["originals_unreadable"]:
            verdict = "Nothing was checked."
        elif not report["complete"]:
            verdict = "The rules that ran found nothing, but the check is not complete."
        else:
            verdict = "No findings from Torque's own rules." if own_only else "No findings in scope."
    else:
        verdict = (f"Totals: {t['error']} error(s), {t['warning']} warning(s), {t['note']} note(s) in "
                   f"{t['components']} component(s){inherited}.")
    lines.append(f"{verdict} Not checked: {'; '.join(report['not_checked'])}.")
    lines.append(report["coverage"]["line"])
    if own_only:
        lines.append("Torque's own rules only, Code Analyzer is not installed.")
    if report["gaps"]:
        lines.append(gaps.line(report["gaps"]))
    return "\n".join(lines)


def result_text(r) -> str:
    """One screen for a saved deploy result (`torque check result`)."""
    c = r.counts()
    kind = "check-only (validate or dry-run)" if r.check_only else ("real deploy" if r.check_only is False
                                                                    else "check-only or real: not stated")
    if r.conflicting_components or (r.detail and r.invalid_component_rows()):
        components = "Components: inconsistent or missing component identities or change states. Component counts are unknown."
    elif None in c.values():
        d = r.declared
        stated = ", ".join(f"{v} {k}" for k, v in (("in total", d.get("total")), ("deployed", d.get("deployed")),
                                                     ("failed", d.get("failed"))) if v is not None)
        components = ("Components: the file has no per-component list" + (f"; it states {stated}" if stated else "")
                      + f". For the list, save `sf project deploy report --job-id {r.report_id()} --target-org ALIAS "
                      "--json` to a file and read that.")
    else:
        components = "Components: " + ", ".join(f"{v} {k}" for k, v in c.items()) + "."
    lines = [f"Deploy {r.id or '(no id in the file)'}: {r.status or 'status not stated'}, {kind}.",
             f"Target org: {r.target_org or 'not stated in the file'}.", components]
    if r.read_notes:
        lines.append("Read despite: " + "; ".join(r.read_notes) + ".")
    if r.cli_error:
        lines.append(f"CLI said: {r.cli_error}")
    if r.detail and r.declared.get("failed") and r.declared["failed"] != c["failed"]:
        lines.append(f"The result declares {r.declared['failed']} component error(s). Check the full job report.")
    if r.test_errors and r.test_errors != len(r.test_failures):
        lines.append(f"The result declares {r.test_errors} test error(s). Check the full job report.")
    if r.failures:
        lines += ["", "Component failures:"]
        for f in r.failures:
            at = f" line {f.line}" + (f":{f.column}" if f.column else "") if f.line else ""
            where = f" ({os.path.basename(f.file_path)})" if f.file_path else ""
            lines.append(f"  {f.type} {f.name}{where}{at}: {f.problem or 'no problem text'}")
    if r.test_failures:
        lines += ["", f"Test failures ({len(r.test_failures)} of {r.tests_run if r.tests_run is not None else '?'} run):"]
        for t in r.test_failures:
            lines.append(f"  {t['class']}.{t['method']}: {t['message']}")
    if r.coverage_warnings:
        lines += ["", "Coverage warnings:"]
        for w in r.coverage_warnings:
            lines.append(f"  {(w['name'] + ': ') if w['name'] else ''}{w['message']}")
    lines += ["", "Next: " + next_step(r)]
    return "\n".join(lines)


def next_step(r) -> str:
    report = (f"save `sf project deploy report --job-id {r.report_id()} --target-org ALIAS --json` "
              "to a file, then rerun `torque check result` on it.")
    assessment = r.assessment()
    if assessment == "ambiguous_json":
        return "identify the intended job and provide one unambiguous JSON report. Do not select a job from this file."
    if assessment == "pending":
        return "the deploy has not finished. " + report
    if assessment == "failed":
        if r.status == "SucceededPartial":
            return "check which components landed, then fix the failures above and validate again."
        return "fix the failures above and validate again with a dry-run."
    if assessment == "failure_without_detail":
        if r.status == "Canceled":
            return ("the deploy was canceled, so do not count on any of it being in the org. Find out why it was "
                    "canceled, then run it again.")
        if r.coverage_warnings and not (r.test_errors or r.declared.get("failed")):
            return "raise the test coverage listed above, then validate again with a dry-run."
        return "the file does not list what failed; " + report
    if assessment == "missing_components":
        return "get the component list before checking the scope. " + report
    if assessment == "conflicting_counts":
        return "the reported counts are invalid or disagree. Check the scope and " + report
    if assessment == "conflicting_components":
        return "confirm the component names and change states, including deletions. Check the scope and " + report
    if assessment != "reported_success":
        return "the file does not confirm the final outcome and deployment type. " + report
    if r.check_only:
        return (f"`torque check metadata --changed-from {r.path}` to check what would change, then deploy "
                "after resolving findings and confirming the target.")
    if r.components and all(c.state in ("Unchanged", "Deleted") for c in r.components):
        return ("nothing to compare with the org: every component in this result is unchanged or deleted. "
                "Confirm each deletion in the org itself.")
    return ("confirm what landed in the org: `torque check deployed --changed-from "
            f"{r.path} --target-org ALIAS`.")
