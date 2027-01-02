"""Check guide examples against the local files, commands and choices readers get."""
import json
from pathlib import Path
import re

import pytest

from torque import cli, demo, workspace

ROOT = Path(__file__).resolve().parents[1]


def guide(path):
    return (ROOT / path).read_text(encoding="utf-8")


def section(path, title):
    return " ".join(guide(path).split(title, 1)[1].split("\n## ", 1)[0].split())


def test_commands_and_references_in_recipes_rendered_from_source():
    """Check shared text before the generated copies are refreshed."""
    from test_recipe_commands import citations, commands_in, problem_of
    from test_recipe_sources import SYNC

    problems = []
    for name, body in SYNC.recipes(ROOT, problems).items():
        text = body.decode("utf-8")
        for number, command, complete in commands_in(text):
            if error := problem_of(command, complete):
                problems.append(f"{name}:{number}: {command}: {error}")
        for kind, reference, path in citations(text):
            if not path.exists():
                problems.append(f"{name}: missing {kind} {reference}")
    assert not problems, "\n".join(problems)


def test_demo_guide_locates_the_saved_files_from_the_demo_root(tmp_path):
    result = demo.create_demo(tmp_path / "acme")
    text = guide("docs/demo.md")
    for key in ("handoff", "evidence"):
        path = Path(result[key])
        assert path.is_file()
        assert path.relative_to(result["workspace"]).as_posix() in text
    assert "every conclusion in them is labelled" not in text


def test_one_off_installer_also_works_for_the_next_command():
    text = section("docs/installation.md", "## One line from the last release")
    first = re.search(r"uvx --from (\S+) torque demo torque-demo", text)
    assert first and "uvx --from" in text[first.end():] and "cd torque-demo" in text[first.end():]
    assert f"uvx --from {first[1]} torque " in text[first.end():]


def test_installation_names_the_root_files_that_an_upgrade_can_change():
    upgrade = section("docs/installation.md", "## Upgrade or remove")
    assert "AGENTS.md" in upgrade and "CLAUDE.md" in upgrade
    assert "Root instructions, client and initiative content are not" not in upgrade


def test_windows_guide_covers_host_choice_and_both_before_state_limits():
    from torque import before_state
    from torque.hosts import HOSTS

    text = section("docs/installation.md", "## Windows")
    for host in HOSTS:
        assert f"`{host.binary}`" in text
    for limit in (before_state._WINDOWS_FILE_LIMIT, before_state._WINDOWS_FOLDER_LIMIT):
        assert f"exceeds {limit}" in text


def test_installation_allows_a_warning_before_a_saved_deploy_result(tmp_path, capsys):
    result = tmp_path / "acme.json"
    result.write_text('Update available\n{"status":0,"result":{"status":"Succeeded","done":true,"checkOnly":false}}',
                      encoding="utf-8")
    assert cli.main(["check", "result", str(result), "--json"]) == 0
    assert "warning" in json.loads(capsys.readouterr().out)["read_notes"][0]
    assert "breaks every" not in section("docs/installation.md", "## First steps")


def test_session_file_requirements_are_distinct_from_an_attached_browser():
    rows = guide("docs/installation.md").splitlines()
    row = next(line for line in rows if "--storage-state" in line)
    assert "Salesforce CLI" in row and "Chromium" in row
    assert " or an explicitly configured" not in row


def test_skill_guide_covers_the_workspace_inherited_by_a_session(tmp_path, monkeypatch, capsys):
    firm = workspace.init_workspace(tmp_path / "acme", "Acme")
    monkeypatch.setenv("TORQUE_WORKSPACE", str(firm))
    assert cli.main(["workflows", "show", "salesforce-flow/gotchas", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["source"].startswith(".agents/skills/")
    assert "TORQUE_WORKSPACE" in guide("docs/skills.md")


def test_shared_lesson_scope_is_explicit_in_the_workspace_rule():
    rule = guide(".claude/rules/workspace-context.md")
    assert "shares it with no one" not in rule
    assert "firm" in rule and "across" in rule


def test_the_upgrade_guide_distinguishes_current_blocks_and_detected_host_limits():
    text = section("docs/workspace-upgrades.md", "## The Torque block in AGENTS.md")
    assert "only when `CLAUDE.md` imports it" not in text
    assert "32 KiB" in text and "under 32 KiB" not in text
    assert "own_text" in text


def test_upgrade_guide_distinguishes_normal_writes_and_recovery():
    text = guide("docs/workspace-upgrades.md")
    assert "each with the command that compares or keeps it" not in " ".join(text.split())
    assert "normal upgrade" in section("docs/workspace-upgrades.md", "### When the gate still runs")
    assert "old default" in section("docs/workspace-upgrades.md", "## Claude Code copies")
    overlay = section("docs/workspace-upgrades.md", "## Upgrade without a merge")
    assert "every host" not in overlay and "switches no local file off" not in overlay
    assert "nothing to write" in overlay.lower() and "exit 3" in overlay
    assert "--overlay" in overlay.split("To take the packaged text", 1)[1].split(".", 1)[0]
    # Pasting a single box must never both upgrade a workspace and undo that upgrade.
    blocks = re.findall(r"```sh\n(.*?)```", text, re.S)
    assert any("--overlay-rollback" in block for block in blocks)
    assert not any("--overlay-rollback" in block and "--overlay\n" in block for block in blocks)


def test_host_guide_selects_the_workspace_and_explicit_settings_write():
    text = guide("docs/hosts.md")
    choices = section("docs/hosts.md", "## Choosing the host")
    assert "torque doctor --workspace" in choices
    assert "torque doctor --workspace" in text.split("cannot prove that the host calls the hook", 1)[1]
    settings = next(line for line in text.splitlines() if line.startswith("| Permission rules |"))
    assert "torque approval permissions --workspace" in settings and "--write" in settings


def test_continuation_mentions_opt_in_browser_credentials():
    text = section("docs/continuation.md", "## Architecture")
    assert "--storage-state" in text


def test_masking_setup_keeps_the_install_choices_and_download_separate():
    setup = guide("docs/masking.md").split("## Set it up once", 1)[1].split("## Make a copy", 1)[0]
    blocks = re.findall(r"```sh\n(.*?)```", setup, re.S)
    for command in ("pipx inject", "pip install", "torque mask setup --yes"):
        assert any(command in block for block in blocks)
    assert not any("pipx inject" in block and "pip install" in block for block in blocks)
    assert not any(re.search(r"^torque mask setup *(?:#.*)?$", block, re.M)
                   and "setup --yes" in block for block in blocks)


def test_masking_guide_names_what_is_kept_and_restored():
    from torque.masking import tokens
    from torque.masking.spans import Span

    names = ["Acme", "ACME"]
    copies, mapping, _ = tokens.mask(names, [[Span(0, 4, "PERSON", 1.0, "example")]] * 2)
    assert tokens.restore(" ".join(copies), mapping) == ("Acme Acme", 0)
    text = section("docs/masking.md", "## Make a copy")
    assert "first spelling" in text
    assert "replacements.json" in text and "paths" in text
    assert "SYSTEM" in text and "Administrators" in text


def test_ticket_keeps_the_snapshot_route_usable_through_session_add():
    text = guide("docs/getting-started.md")
    deploy = section("docs/getting-started.md", "## 5.")
    record = section("docs/getting-started.md", "## 7.")
    assert "--evidence clients/sample/tier/deploy.json" in record
    for filename in ("deploy-report.json", "underlying-result.json"):
        assert filename in deploy and filename in record
    assert "unexplained-additions" in deploy
    assert "snapshot" in deploy and "no earlier version to restore" in deploy
    snapshot = deploy.split("To request a snapshot", 1)[1]
    assert "failed or incomplete retrieve stops a production deploy even if the CLI exits successfully" in snapshot
    assert "a sandbox can proceed with a warning and a partial backup" in snapshot
    assert "A confirmed new component has no earlier version to restore" in snapshot
    assert "new permission set" in text.split("## 3.", 1)[1].split("## 4.", 1)[0]
    access = section("docs/getting-started.md", "## 6.")
    assert "Membership_Staff" in access and "page" in access
    assert "candidate" in record and "same day" in record


def test_live_exercise_supplies_exact_qa_scope_and_explains_capture():
    from jsc_qa.cli import build_parser

    text = guide("docs/live-acceptance.md")
    args = build_parser().parse_args(["run", "field", "--org", "acme", "--deploy-job-id", "JOB",
                                      "--deploy-component", "CustomField:Acme__c.Beta__c"])
    assert args.deploy_components == ["CustomField:Acme__c.Beta__c"]
    assert "--deploy-component" in text and "--deploy-job-id" in text
    assert "before and after" in text
    assert "original value" in section("docs/live-acceptance.md", "## Interpret the evidence")


def test_check_route_separates_every_write_from_the_dry_run_and_review():
    text = guide("docs/checks.md").split("## The route", 1)[1].split("## `torque check metadata`", 1)[0]
    blocks = re.findall(r"```sh\n(.*?)```", text, re.S)
    deploys = [block for block in blocks if "sf project deploy start" in block]
    assert len(deploys) == 2
    assert "--dry-run" in deploys[0] and "--dry-run" not in deploys[1]
    assert "reported_success" in text.split(deploys[0])[1].split(deploys[1])[0]


def test_guide_explains_which_unchecked_names_can_be_missing(tmp_path):
    from jsc_common.coverage import NAMES
    from torque.checks import metadata

    wanted = [f"PermissionSet:Acme{i}" for i in range(NAMES + 1)]
    report = metadata.check([str(tmp_path)], only=wanted, analyzer_mode="off", lessons=False)
    assert wanted[-1] not in report["coverage"]["line"]
    assert wanted[-1] == report["coverage"]["not_checked"][-1]["name"]
    text = section("docs/checks.md", "### Not checked")
    assert f"{NAMES} names" in text and "coverage.not_checked" in text
    assert "An item that is not named was looked at" not in text


def test_check_scope_documents_repeated_and_empty_results():
    from torque.checks import deploy_result

    empty = deploy_result.DeployResult(path="", raw={}, declared={"total": 0})
    assert empty.explicit_empty()
    text = section("docs/checks.md", "## `torque check result`")
    assert "duplicate or ambiguous names" not in text
    assert "zero total" in text and "empty scope" in text


def test_deletion_advice_applies_only_after_a_real_deploy(tmp_path, capsys):
    path = tmp_path / "acme.json"
    result = {"id": "0Af000000000001AAA", "status": "Succeeded", "success": True, "done": True,
              "files": [{"type": "Flow", "fullName": "Acme", "state": "Deleted"}]}
    for check_only in (True, False):
        path.write_text(json.dumps(dict(result, checkOnly=check_only)), encoding="utf-8")
        assert cli.main(["check", "result", str(path), "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["assessment"] == "reported_success"
        expected = "check metadata" if check_only else "Confirm each deletion"
        assert expected in report["next_step"]
    text = section("docs/checks.md", "## `torque check result`")
    assert "real deploy" in text.split("unchanged or deleted", 1)[0][-90:]


def test_metadata_guide_describes_optional_writes_and_report_limits():
    text = guide("docs/checks.md").split("## `torque check result`", 1)[0]
    for word in ("shown", "PyYAML", "absolute", "three", "code-analyzer:", "inherited", "null", ".cls-meta.xml"):
        assert word in text
    assert "Standard library only" not in text


def test_rule_table_names_important_detection_limits():
    table = guide("docs/checks.md").split("### Rules", 1)[1].split("### Code Analyzer", 1)[0]
    rows = {line.split("`")[1]: line for line in table.splitlines() if line.startswith("| `")}
    assert "default" in rows["flow.reruns-on-every-update"]
    assert "`ka`" in rows["flow.hard-coded-id"]
    assert "system context" in rows["flow.system-mode-without-sharing"]
    assert "$User.*" not in rows["rule.profile-or-user-literal"]


def test_deployed_guide_matches_the_comparison_corpus_and_scope():
    from test_check_mutations import CASES

    text = section("docs/checks.md", "## `torque check deployed`")
    assert f"{len(CASES)} pairs" in text
    assert "stringValue" in text and "field-level security" in text
    assert "by name" in text and "namespace" in text


def test_both_criterion_examples_include_the_required_scope():
    commands = re.findall(r"`torque (change criterion [^`]+)`", guide("docs/engagement-records.md"))
    parser = cli.build_parser()
    assert {parser.parse_args(command.split()).criterion_action for command in commands} == {"add", "retire"}


def test_record_guide_distinguishes_the_journal_and_the_change_report():
    path = "docs/engagement-records.md"
    record = section(path, "## Session records")
    assert "distinct" in record and "without" in record and "as_user" in record
    assert f"{cli.INPUT_LIMIT:,}" in record
    assert "when available" in section(path, "## Record what actually happened")
    report = section(path, "## Resume and hand over")
    assert "ignores `--since`" in report and "keeps `--since`" in report
    assert "linked session evidence" in report
    assert "replaces an unchanged file" in report and "keeps the replaced text in `FILE.bak`" in report
    assert "The next export replaces that backup" in report and "`FILE.bak.1`" in report
    assert "If `FILE.bak` holds anything else, Torque first saves it as `FILE.bak.1`" in report
    assert "A file edited since Torque wrote it, or that Torque did not write, is kept" in report
    assert "`*.json`" in report


def test_core_errors_cover_package_routes_and_json_exceptions(tmp_path, capsys):
    text = section("docs/engagement-records.md", "## Errors")
    assert all(f"`{route}`" in text for route in (*cli.DELEGATES, *cli.PUBLIC_ROUTES))
    (tmp_path / "acme").mkdir()
    assert cli.main(["workspace", "init", str(tmp_path), "--name", "beta", "--json"]) == 2
    failure = json.loads(capsys.readouterr().out)
    assert failure["code"] in text and failure["schema"] in text
    assert "check result" in text and "session add" in text


def test_workflow_map_matches_the_catalogue_and_scopes_the_recovery_example():
    recipes = json.loads(guide("workflows/catalogue.json"))
    text = guide("docs/workflow-continuity.md")
    retained, added = text.split("## Retained command map", 1)[1].split("Added names", 1)
    for recipe in recipes:
        where = added.split("**.", 1)[0] if recipe["source_command"] is None else retained
        assert re.search(r"(?<![\w-])" + re.escape(recipe["name"]) + r"(?![\w-])", where)
    recovery = re.search(r"`torque recover show --org [^`]+`", text).group()
    assert "--workspace" in recovery and "--client" in recovery
    assert "gives it the wrong words" not in text


def test_meeting_default_is_the_path_passed_to_the_package(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    scope = workspace.init_workspace(tmp_path / "beta", "Beta")
    client = workspace.add_client(scope, "acme")
    argv = []
    # Capture the delegation, without loading any video or provider.
    monkeypatch.setitem(sys.modules, cli.DELEGATES["meeting"], SimpleNamespace(main=lambda: argv.extend(sys.argv)))
    assert cli.main(["meeting", "--workspace", str(scope), "--client", "acme", "--video", "acme.mp4"]) == 0
    path = Path(argv[argv.index("--output") + 1])
    text = section("docs/package-migration.md", "## Runtime and client configuration")
    assert path.parent.relative_to(client).as_posix() in text
    assert "state/meetings" in text


def test_assignment_guide_covers_ids_without_a_query_comparison():
    from jsc_revert.wrappers import _assignment_capture, org_assign_permset

    value = "0Pa" + "A" * 12
    capture = org_assign_permset._assignment_result(json.dumps({"result": [{"id": value}]}))
    _assignment_capture.record_difference(capture, None, None, "psa")
    assert capture["created_psa_ids"] == [value]
    assert capture["assignment_before_ids"] is None
    text = section("docs/package-migration.md", "## Recovery and local state safety")
    assert "assignment_before_ids" in text and "assignment_after_ids" in text
    assert "assignment response" in text


def test_package_guide_distinguishes_saving_a_job_from_saving_its_recovery_data():
    text = section("docs/package-migration.md", "## Recovery and local state safety")
    assert "polling_queue_entry_id" in text and "underlying-result.json" in text
    assert "successful wait captures" not in text.lower()
    assert "lowercase" in text and "interrupted initial lookup" in text and "exit 30" in text
    assert "upsert_mode" in text and "created" in text
    assert "torque doctor --workspace PATH --client NAME --json" in text


def test_package_guide_documents_partial_coverage():
    guide_path = "docs/package-migration.md"
    text = section(guide_path, "## Evidence behavior")
    assert "LEAK_OBSERVED" in text and "6 nested levels (P1)" in text and "P0 at 8" in text
    assert "For client work add" not in text
    seed = next(line for line in guide(guide_path).splitlines() if "config/test-users.json" in line)
    assert "POSIX" in seed and "multiprofile" in seed
    assert "optional" in section(guide_path, "## Packaging contract")
    assert "authenticated browsers and model providers remain untested" not in guide(guide_path)


def test_browser_guide_leaves_the_session_file_for_the_script():
    text = guide("docs/browser-sign-in.md")
    scripted = text.split("## Session file", 1)[1].split("## Workspace modes", 1)[0]
    blocks = re.findall(r"```sh\n(.*?)```", scripted, re.S)
    save = next(block for block in blocks if " login " in block)
    remove = next(block for block in blocks if " logout " in block)
    assert save != remove
    assert "new_context" in scripted.split(save, 1)[1].split(remove, 1)[0]
    assert "matching marker" in scripted
    assert "older markers without a checksum" in " ".join(scripted.split())
    assert "Chromium" in section("docs/browser-sign-in.md", "## Two modes")
    modes = section("docs/browser-sign-in.md", "## Workspace modes")
    assert "--workspace W --client NAME" in modes and "Run it yourself" not in modes


def test_browser_seed_example_cannot_make_the_default_smoke_test_cover_a_role():
    from jsc_browser_tests.library.smoke_login import FLOW
    from jsc_browser_tests.matrix import expand_cells
    from jsc_qa.seed_validator import validate_seed_schema

    seed = guide("docs/browser-sign-in.md").split("## Test users", 1)[1].split("## What a live", 1)[0]
    data = json.loads(seed.split("```json", 1)[1].split("```", 1)[0])
    validate_seed_schema(data)
    cells = expand_cells([FLOW], ["admin", *data["users"]])
    assert [cell.profile for cell in cells if cell.applicable] == ["admin"]
    assert FLOW.spec.name in seed and "NOT_APPLICABLE" in seed
    assert "presence" in seed and "reads" in seed


def test_browser_guide_names_what_the_command_can_observe():
    path = "docs/browser-sign-in.md"
    assert "never printed, logged, written to disk" not in guide(path)
    assert "unknown" in section(path, "## Host tab")
    assert "page user" in section(path, "## Exit codes")
    relay = section(path, "## What protects")
    assert "wrong paths" in relay and "default" in relay


def test_guarded_setup_covers_the_sample_and_removal_uses_the_parser():
    text = guide("docs/guarded-reads.md")
    setup = section("docs/guarded-reads.md", "## Turning it on")
    assert "metadata and nothing else" not in text
    assert "connected mode" in setup.split("guarded-reads on", 1)[0]
    fields = re.findall(r'--(?:group-by|where) "?([A-Za-z]+)', text.split("## Turning it on")[0])
    assert fields and all(field in setup for field in fields)
    remove = re.search(r"`torque (guarded test-records remove [^`]+)`", setup)
    assert remove
    args = cli.build_parser().parse_args(remove.group(1).split())
    assert args.rid and args.client and args.workspace


def test_guarded_guide_distinguishes_missing_and_reported_classifications():
    from torque import guarded_core as core

    policy = core.Policy(classification="ignore")
    facts = core.require_facts(policy, core.OrgFacts(True, {"acme": ("", "Confidential", "")}))
    assert facts.classified("acme") and not facts.classified("beta")
    text = section("docs/guarded-reads.md", "## The rules")
    assert "still" in text.split("set-classification", 1)[1] and "classified or sensitive" not in text
    assert "<blank>" in text.split("Test records", 1)[1]
    assert "--note" in section("docs/guarded-reads.md", "## Where things are kept")


def test_approval_walkthrough_separates_the_ids_needed_by_the_request(tmp_path):
    import shlex

    text = guide("docs/connected-approval.md")
    setup = section("docs/connected-approval.md", "## Setting it up")
    example = text.split("## One write, start to finish", 1)[1].split("What an approval binds", 1)[0]
    root = workspace.init_workspace(tmp_path / "beta", "Beta")
    acme = workspace.add_client(root, "Acme")
    assert "client add Acme" in setup and "instance" in setup
    if not (acme / "approvals" / "granted").is_dir():
        assert "mkdir -p W/clients/acme/approvals/granted" in text
    blocks = re.findall(r"```sh\n(.*?)```", example, re.S)
    change = next(block for block in blocks if "change create" in block)
    request = next(block for block in blocks if "approval request" in block)
    assert change != request
    assert "project" in example.split(change, 1)[0]
    cli.build_parser().parse_args(shlex.split(request.split(" -- sf ", 1)[0].replace("\\\n", " "))[1:])
    assert "before-state" in example.split("--audit-trail", 1)[1]
    assert "only" in example.split("--audit-trail FILE", 1)[1].split(".", 1)[0]


def test_before_state_guide_explains_which_exported_records_count(tmp_path):
    from torque import before_state

    data = tmp_path / "acme.json"
    data.write_text(json.dumps({"records": [
        {"attributes": {"type": "Account", "referenceId": "acme"}},
        {"attributes": {"type": "Account"}, "Id": "001000000000001"},
    ]}), encoding="utf-8")
    before_state._normalize_exports(tmp_path, None)
    assert [path.name for path in (tmp_path / "records").iterdir()] == ["Account__001000000000001.json"]
    before = {"files": [{"path": "objects/Acme__c.object"}]}
    assert not before_state.coverage(["CustomField:Acme__c.Beta__c"], before)
    text = section("docs/connected-approval.md", "## Before-state for production")
    assert "referenceId" in text and "top-level" in text
    assert "paths" in text and "contents" in text


def test_approval_guide_limits_the_claims_for_the_selected_command():
    text = guide("docs/connected-approval.md")
    intro = text.split("\n\n**Tier 1", 1)[0]
    assert "Each step is recorded in the" not in intro and "approval log" in intro
    counts = text.split("sf org list sobject record-counts", 1)[1].split("files Salesforce", 1)[0]
    assert "child counts" in counts and "deletes" in counts
    files = text.split("What an approval binds", 1)[1].split("Any other word", 1)[0]
    assert "an object's child binds its object folder" not in files
    assert "recognized path" in files
    retries = text.split("approval is returned", 1)[1].split("A recovery approval", 1)[0]
    assert "each logged" not in retries and "writable" in retries
    report = text.split("before the flow starts.", 1)[1].split("Under a window", 1)[0]
    assert "multiprofile" in report and "No session URL or session ID reaches" not in report


def test_doctor_probe_count_depends_on_usable_consent():
    probes = guide("docs/connected-approval.md").split("### Doctor probes", 1)[1].split("| Probe |", 1)[0]
    assert "--client" in probes and "usable consent" in probes and "cleanup" in probes


def test_delegated_provisioning_accounts_and_inputs_are_ready_before_use():
    doc = "docs/delegated-approver.md"
    setup = section(doc, "## Provisioning order").split("5. **Delegated setup", 1)[0]
    accounts = setup.split("2. **Workspace", 1)[0]
    assert "SETUP" in accounts.split("Authenticate", 1)[1]
    for path in ("client.json", "agreement.pdf", "W/clients", "W/.torque"):
        assert path in setup
    assert "change create" in section(doc, "## Reviewing a request").split("approval request", 1)[0]
    assert "named approver" in section(doc, "### Paths the approver account needs")


def test_delegated_guide_covers_the_actual_presence_checks():
    from torque import presence

    roles = section("docs/delegated-approver.md", "## The two delegate roles")
    for marker in presence.AGENT_PROCESS_MARKERS:
        assert f"`{marker}`" in roles
    assert str(presence.MAX_ANCESTORS) in roles
    assert "root" in roles and "approver-owned" in roles


def test_approval_lookup_example_uses_a_valid_key(tmp_path, capsys):
    from torque import approval

    text = section("docs/delegated-approver.md", "## Granting")
    keys = re.findall(r"--idempotency-key (\S+) --json", text)
    assert len(keys) == 2 and keys[0] == keys[1] and approval.IDEMPOTENCY_KEY.fullmatch(keys[0])
    root = workspace.init_workspace(tmp_path / "beta", "Beta")
    workspace.add_client(root, "Acme")
    assert cli.main(["approval", "lookup", "--workspace", str(root), "--client", "Acme",
                     "--idempotency-key", keys[0], "--json"]) == 1
    assert not capsys.readouterr().out
    assert "plain text" in text and "file name" in text
    assert "decision" in text.split("### Idempotency", 1)[0]


def test_approval_guide_separates_window_uses_from_status_and_refusals():
    from torque import approval

    doc = "docs/delegated-approver.md"
    assert approval._ttl({"kind": "browser", "browser_minutes": 10}) == 600
    grant = section(doc, "## Granting")
    assert "1 to 30" in grant and "multiple actions" in grant
    assert "detail.used" in section(doc, "## Waiting for the decision")
    deny = section(doc, "## Denying")
    assert not approval.REASON_CLASS.fullmatch("-acme")
    assert "start" in deny and "500" in deny
    reasons = section(doc, "## Reason classes")
    assert "--wait" in reasons.split("| Class", 1)[0]
    assert "60 seconds" in next(line for line in guide(doc).splitlines() if line.startswith("| `request-expired`"))
    assert "usable consent" in section(doc, "## The unattended profile")


def test_execution_guide_covers_best_effort_and_non_bash_outcomes():
    from torque.execution import outcome

    assert outcome({"hook_event_name": "PostToolUse", "tool_name": "acme", "tool_response": {"exitCode": 1}}) == (
        "failed", 1
    )
    path = "docs/delegated-approver.md"
    assert "exitCode" in section(path, "## Execution records")
    assert "partial last line in the change record" not in guide(path)
    assert "ai_access.connected.approval_history" in guide(path)
    assert "PyYAML" in section(path, "## Offline contract command")
    assert "Windows" in section(path, "## Launch bindings and launch records")


def test_lesson_walkthrough_reaches_a_proposal_before_any_apply(tmp_path, monkeypatch, capsys):
    import shlex

    root = workspace.init_workspace(tmp_path / "beta", "Beta")
    workspace.add_client(root, "Acme")
    monkeypatch.chdir(root)
    text = guide("docs/lessons.md").split("## The loop", 1)[1].split("## Where", 1)[0]
    block = text.split("```sh", 1)[1].split("```", 1)[0].replace("\\\n", " ")
    commands = [shlex.split(line, comments=True)[1:] for line in block.splitlines() if line.startswith("torque ")]
    assert not any("--apply" in tokens for tokens in commands)
    values = {"NAME": "acme"}
    for tokens in commands:
        if tokens[0] not in {"session", "lesson", "context"}:
            continue
        args = [values.get(word, word) for word in tokens]
        assert cli.main([*args, "--json"]) == 0
        result = json.loads(capsys.readouterr().out)
        if args[0] == "session":
            values["ID"] = result["lessons"][0]["id"].rsplit("-", 1)[1]
        if args[:2] == ["lesson", "promote"]:
            proposal = Path(result["proposal"])
            assert proposal.is_file() and values["ID"] in proposal.name
            values["PROPOSAL"] = str(proposal)
    apply = next(line for line in text.splitlines() if line.startswith("torque lesson promote --apply"))
    args = [values.get(token, token) for token in shlex.split(apply)[1:]]
    assert cli.main(args) == 0
    assert len(list((root / "lessons").glob("L-*.md"))) == 1


def test_lesson_guide_describes_supported_scope_and_limits():
    from jsc_memory import vocab

    doc = "docs/lessons.md"
    assert "TORQUE_WORKSPACE" in section(doc, "## Where lessons live")
    assert not vocab.error_matches("ERR", "err")
    assert "four" in section(doc, "## The file")
    assert "ten" in section(doc, "## Feedback")
    promotion = section(doc, "## Review and promotion")
    assert "--workspace . --client NAME" in promotion
    assert "`state: active`" in promotion
    assert "remove the evidence" in promotion and "`source: consultant`" in promotion
    assert "Every print appends" not in section(doc, "## Recall")
    assert "one line per lesson shown" not in section(doc, "## Limits")


def test_lesson_recipe_covers_commands_promised_by_the_shortcuts():
    from jsc_memory import cli as lessons

    commands = lessons.build_parser()._subparsers._group_actions[0].choices
    recipe = guide("workflows/lesson.md")
    for command in commands:
        assert re.search(rf"\b{re.escape(command)}\b", recipe), command
    assert "--learned-from" in recipe and "--learned-scope" in recipe
    assert "--source" in recipe and "--scope" in recipe


def test_lesson_followups_keep_the_selection():
    scope = "--workspace <private-path> --client <client-name>"
    for name in ("shared/lessons", "collect-lessons", "lesson-show", "session-save"):
        text = " ".join(guide(f"workflows/{name}.md").split())
        followups = re.findall(r"`torque lesson (?:helpful|stale|verify|show|list|promote)\b[^`]*`", text)
        assert followups and (all(scope in cmd for cmd in followups) or "same workspace and client" in text), name
    assert "report" in guide("workflows/collect-lessons.md")
    assert "each exit code" not in guide("workflows/session-save.md")


@pytest.mark.parametrize("recipe", ["context", "session-resume"])
def test_workflow_can_find_omitted_notes_in_context_json(recipe, tmp_path):
    root = workspace.init_workspace(tmp_path / "beta", "Beta")
    client = workspace.add_client(root, "Acme")
    (client / "context.md").write_text("a" * (workspace.NOTE_FILE_LIMIT + 1), encoding="utf-8")
    data = workspace.get_context(root, "acme")
    assert data["more_command"] is None
    assert any(note["state"] == "cut" and note["path"] for note in data["notes_files"])
    text = guide(f"workflows/{recipe}.md")
    for key in ("where_things_stand", "notes_files"):
        assert key in data and key in text
    assert "firm" in text


def test_handoff_recipe_distinguishes_a_summary_from_change_history():
    handoff = guide("workflows/handoff.md")
    assert ".new" in handoff and "summaries" in handoff
    assert "local" in guide("workflows/status.md").split("For browser testing", 1)[1].split("\n\n", 1)[0]


def test_workspace_recipes_point_to_the_configuration_the_commands_use():
    update = guide("workflows/update-torque.md")
    assert "AGENTS.md" in update and "CLAUDE.md" in update
    assert "torque client set-org" in guide("workflows/connect-org.md")
    assert "torque doctor" in guide("workflows/help.md")


def test_small_change_uses_the_actual_saved_result_and_a_scoped_browser(tmp_path, capsys):
    text = guide("workflows/small-change.md")
    raw = json.dumps({"status": 0, "result": {"status": "Failed", "done": True, "checkOnly": False}})
    for name, body in (("underlying-result.json", raw),
                       ("deploy-report.json", json.dumps({"command": ["acme"], "stdout": raw}))):
        assert name in text
        report = tmp_path / name
        report.write_text(body, encoding="utf-8")
        assert cli.main(["check", "result", str(report), "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "Failed"
    assert "--change" in text and "incomplete" in text
    login = re.search(r"`torque browser login ([^`]+)`", text)
    assert login and all(flag in login[1] for flag in ("--workspace", "--client", "--target-org"))
    assert "Login" in text[login.end():]


def test_validation_recipe_distinguishes_the_assessment_and_checked_components(tmp_path):
    from torque.checks import metadata

    text = guide("workflows/validate-change.md")
    result = tmp_path / "acme.json"
    failure = {"componentType": "Flow", "fullName": "Acme", "success": False, "problem": "Acme"}
    result.write_text(json.dumps({"status": 1, "result": {
        "checkOnly": True, "done": True, "success": False, "status": "Failed",
        "details": {"componentFailures": [failure]},
    }}), encoding="utf-8")
    (tmp_path / "Acme.flow-meta.xml").write_text("<Flow/>", encoding="utf-8")
    output = metadata.check([str(tmp_path)], changed_from=str(result), analyzer_mode="off", lessons=False)
    assert output["scope"]["by_status"] == {"failed": 1}
    for word in ("assessment", "Failed", "Coverage", "Not checked"):
        assert word in text
    assert "when it is installed" not in text and "authorized" in text
    packet = guide("workflows/prep-changeset.md")
    assert "--json" in next(line for line in packet.splitlines() if "torque check metadata" in line)


def test_flow_version_in_verification_recipe_comes_from_the_json_report():
    from jsc_advisory.flow import render_flow, verify_flow

    class Acme:
        def query(self, org, query, *, tooling):
            return {"records": [{"ActiveVersionId": "acme-active"} if tooling else {"IsActive": True}]}

    report = verify_flow(Acme(), "acme", "Acme")
    assert report["sources"]["tooling_flow_definition"]["active_version_id"] == "acme-active"
    assert "acme-active" not in render_flow(report)
    text = guide("workflows/verify-change.md")
    assert "--json" in next(line for line in text.splitlines() if "torque advisory flow" in line)
    assert "active_version_id" in text and "activate it first" not in text
    assert "--source-dir" in text and "profile" in text and "local" in text
    assert "--workspace" in next(line for line in text.splitlines() if "torque browser login" in line)


def test_migration_examples_are_separate_writes_and_recovery_needs_a_snapshot():
    text = guide("workflows/prep-migration.md")
    commands = re.findall(r"```sh(.*?)```", text, flags=re.S)
    assert commands and all(block.count("torque data bulk ") <= 1 for block in commands)
    assert "torque data bulk delete" in text
    assert "older" in text.lower() and "replay.csv" in text
    assert "snapshot ID" in guide("workflows/snapshot.md")


def test_recovery_guide_separates_list_and_preview(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace
    from jsc_revert import manifest, org_detect

    root = workspace.init_workspace(tmp_path / "beta", "Beta")
    workspace.add_client(root, "Acme")
    org = SimpleNamespace(org_id_18="acme" * 3 + "123456", org_id_short="acme" * 3 + "123",
                          alias="acme", detected_org_type="sandbox", is_sandbox=True)
    snapshot = {"org": vars(org), "operation_type": "data_bulk_update", "snapshot_id": "acme",
                "parent_snapshot_id": "beta", "payload": {}, "revert_capabilities": {"automatic_revertible": False}}
    monkeypatch.setattr(org_detect, "resolve_org", lambda alias: org)
    monkeypatch.setattr(manifest, "list_snapshots", lambda *args, **kwargs: [(tmp_path, snapshot)])
    monkeypatch.setattr(manifest, "load_by_id", lambda *args: (tmp_path, snapshot))
    scope = ["--workspace", str(root), "--client", "acme", "--org", "acme"]
    assert cli.main(["recover", "show", *scope]) == 0
    assert "parent_snapshot_id" not in capsys.readouterr().out
    assert cli.main(["recover", "preview", "acme", *scope]) == 0
    assert "parent_snapshot_id" in capsys.readouterr().out
    assert "parent_snapshot_id" in guide("workflows/revert-show.md")
    assert "--limit" in guide("workflows/revert-discard.md")
    assert "exit 0" in guide("workflows/revert-preview.md").lower()
    assert "unknown" in guide("workflows/revert.md")
    assert "older" in guide("workflows/undo.md").lower()


def test_qa_recipe_warns_about_execution_and_missing_evidence():
    from jsc_qa.dispatcher import dispatch_meta_api

    report = dispatch_meta_api("acme", "Acme", deploy_components=["Flow:Acme"])
    assert report.status == "MANUAL_REQUIRED" and "--deploy-job-id" in report.detail
    text = guide("workflows/qa.md")
    assert "runs" in text.split("torque qa run")[0] and "MetaAPI" in text
    assert "ERROR" in text and "FAIL" in text


@pytest.mark.parametrize("name", ["qa-browser", "qa-multiprofile"])
def test_browser_recipes_scope_logins_and_describe_the_bundled_journey(name):
    from jsc_browser_tests.library.smoke_login import FLOW

    text = guide("workflows/" + name + ".md")
    logins = re.findall(r"`torque browser login --[^`]+`", text)
    assert len(logins) == 2
    for command in logins:
        assert "--workspace" in command and "--client" in command
    assert FLOW.spec.name in text and "--json" in text
    if name == "qa-browser":
        assert "installed help lists" not in text and "dependency" in text
        assert "stop every Torque browser run" not in text
    else:
        assert "NOT_APPLICABLE" in text and "unverified" in text
        assert "can read" in text


def test_replay_scan_guide_matches_the_report(tmp_path, capsys):
    script = tmp_path / "acme.py"
    script.write_text("# " + "%2525252525" * 2, encoding="utf-8")
    assert cli.main(["browser", "sanitize-replay", str(script)]) == 2
    report = capsys.readouterr().out
    assert "still percent-encoded" in report and "line 1" not in report
    text = guide("workflows/qa-sanitize-replay.md")
    assert "count" in text and "file and line" not in text


def test_probe_description_only_promises_empty_inputs_for_collections():
    from jsc_probes.apex import generate_probes_for_class

    source = "public class Acme { public static void create(String value) {} }"
    report = generate_probes_for_class(source, "Acme")
    assert "NullInputs" in report and "EmptyCollections" not in report
    source = source.replace("String", "List<String>")
    assert "EmptyCollections" in generate_probes_for_class(source, "Acme")
    entry = next(row for row in json.loads(guide("workflows/catalogue.json")) if row["name"] == "probes")
    assert entry["description"] in guide("workflows/probes.md")
    assert "supported" in entry["description"] and "collection" in entry["description"]


@pytest.mark.parametrize("name", ["diagnose", "logs", "triage-alert"])
def test_lookup_and_feedback_in_the_same_client(name):
    text = guide("workflows/" + name + ".md")
    for action in ("for", "helpful", "verify"):
        command = re.search(rf"`torque lesson {action} ([^`]+)`", text)
        assert command and "--workspace <private-path> --client <client-name>" in command[1]


def test_flow_analysis_distinguishes_changes_from_a_full_review(tmp_path):
    from torque.checks import metadata

    (tmp_path / "Acme.flow-meta.xml").write_text("<Flow/>", encoding="utf-8")
    result = metadata.check([str(tmp_path)], baseline=str(tmp_path), analyzer_mode="off", lessons=False)
    assert result["coverage"]["checked"] == 0
    text = guide("workflows/flow-analyzer.md")
    assert "unchanged" in text and "built-in" in text and "when installed" not in text
    assert "one match" in text and "supplied" in text


def test_training_guide_opens_the_scoped_login_address():
    text = guide("workflows/training.md")
    command = re.search(r"`torque browser login ([^`]+)`", text)
    assert command and "--workspace" in command[1] and "--client" in command[1]
    assert "address" in text[command.end():]


def test_quick_start_warns_about_the_demo_folder_and_upgrade_boundary():
    readme = guide("README.md")
    setup = readme.split("## Install and try", 1)[1].split("torque demo torque-demo", 1)[0]
    assert "outside" in setup and "new" in setup
    block = workspace.floor_block()[0]
    first, rest = block.split("\n", 1)
    report = workspace.floor_splice(f"Acme\n{first}\nBeta\n{rest}")
    assert report["status"] == "edited" and "Acme" in report["text"] and "Beta" not in report["text"]
    upgrade = readme.split("torque workspace upgrade PATH --check", 1)[1].split("## ", 1)[0]
    assert "inside" in upgrade and "AGENTS.md" in upgrade
    assert "both" in readme.split("## Continue real client work", 1)[1].split("## What is included", 1)[0].split("--no-hook", 1)[1][:60]


def test_readme_describes_references_and_partial_coverage():
    features = section("README.md", "## What is included")
    assert "hash" in features and "reference" in features
    assert "when installed" not in features and "one screen" not in features
    assert "supported" in features and "local address" in features and "can miss" in features


def test_readme_covers_missing_replay_and_polling_files(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from jsc_revert import post_deploy_polling
    from jsc_revert.wrappers import _common, data_bulk_upsert

    result = {"status": 0, "result": {"records": [], "totalSize": 0, "done": True}}
    monkeypatch.setattr(_common, "run_sf_subprocess", lambda *a, **kw: (0, json.dumps(result), ""))
    assert data_bulk_upsert._query_by_ext_ids_tagged(
        "acme", "Account", "Acme__c", ["beta"], ["Acme__c"], tmp_path / "before.csv"
    ) == ("no_match", 0)
    assert not (tmp_path / "replay.csv").exists()

    def unavailable(**kwargs):
        raise OSError("Acme")

    monkeypatch.setattr(post_deploy_polling, "enqueue", unavailable)
    context = SimpleNamespace(snapshot_id="acme", org=SimpleNamespace(alias="acme", org_id_short="beta"),
                              operation_type="deploy")
    assert _common.auto_enqueue_if_pending(context, "pending_finalize_required", "acme") is None
    recovery = section("README.md", "For a metadata recovery bundle")
    assert "existing" in recovery and "older" in recovery and "queue" in recovery and "warning" in recovery
    assert "no replay file" in recovery


def skill(name):
    return guide(f".agents/skills/salesforce-{name}/SKILL.md")


@pytest.mark.parametrize("name", ["build", "flow", "delivery"])
def test_skills_give_a_complete_browser_command(name):
    text = skill(name)
    commands = re.findall(r"`torque browser login ([^`]+)`", text)
    assert any(all(arg in command.split() for arg in ("--target-org", "--workspace", "--client"))
               for command in commands)
    assert "local address" in text


def test_query_advice_example_matches_the_cited_note():
    from jsc_advisory.catalogue import platform_notes

    text = skill("soql-review")
    command = re.search(r'torque advisory notes --command "([^"]+)"', text)
    assert command
    ids = {row["id"] for row in platform_notes(command[1], 3)}
    assert "flowdefinitionview-is-standard-api" in ids
    assert "catalogue says Tooling only" not in text


def test_analyzer_skill_keeps_the_available_report():
    text = skill("code-analyzer-review")
    assert all(word in text for word in ("Created", "Changed", "Failed", "temporary", "--json"))
    assert "custom fields" in text and "field-level security" in text


def test_tagged_checks_do_not_promise_full_manual_coverage():
    from torque.checks import rules_doc

    assert "variables" not in rules_doc.FLOW_ELEMENTS
    builds = skill("build")
    assert "custom fields" in builds and "field-level security" in builds
    assert "validation rules" in next(line for line in builds.splitlines() if "secret.looks-like-secret" in line)
    flow = skill("flow")
    assert "fault handlers" in flow and "resources by hand" in flow
    assert "active_version_id" in flow and "--json" in flow and "--baseline" in flow


def test_flow_impact_skill_scopes_the_inventory_by_operation():
    from jsc_advisory.impact import ImpactRequest, _triggers

    class Acme:
        def query(self, *args, **kwargs):
            usage = {f"Usage{when}{event}": (when, event) == ("Before", "Insert")
                     for when in ("Before", "After") for event in ("Insert", "Update", "Delete")}
            return {"records": [{"Name": "Acme", "Status": "Active", **usage}]}

    unknowns = []
    assert _triggers(Acme(), ImpactRequest("acme", "Account"), unknowns) == []
    assert _triggers(Acme(), ImpactRequest("acme", "Account", "insert"), unknowns) == ["Acme"]
    assert unknowns == []
    text = skill("flow")
    assert "--operation insert" in text and "--operation delete" in text and "25" in text


def test_delivery_example_gives_one_status_to_the_shell():
    text = skill("delivery")
    example = re.search(r"`torque session add ([^`]+)`", text)
    assert example and "|" not in example[1]
    assert cli.build_parser().parse_args(["session", "add", *example[1].split()]).status in workspace.STATUSES
    assert "`--status accepted` requires `--accepted-by TEXT`" in text


def lesson(name):
    from jsc_memory import lesson as record

    return record.parse(guide("lessons/" + name + ".md"))


def test_lesson_examples_cover_both_windows_encodings(tmp_path, capsys):
    path = tmp_path / "acme.json"
    result = {"status": "Succeeded", "done": True, "success": True}
    path.write_text(json.dumps({"result": result}), encoding="utf-16")
    assert cli.main(["check", "result", str(path)]) == 2
    assert "not a deploy result" in capsys.readouterr().err
    result["id"] = "0Af000000000001AAA"
    path.write_text(json.dumps({"result": result}), encoding="utf-16")
    with pytest.raises(UnicodeError):
        path.read_text(encoding="utf-8-sig")
    assert cli.main(["check", "result", str(path)]) == 0
    assert "Succeeded" in capsys.readouterr().out
    assert "UTF-16" in lesson("cli-json-output-clean").do
    assert "UTF-8" in lesson("apex-script-byte-order-mark").body


def test_browser_lesson_uses_the_selected_client():
    example = lesson("browser-sign-in-front-door").do
    assert "--target-org ALIAS" in example and "--workspace" in example and "--client" in example


def test_version_and_length_lessons_name_what_the_rules_cover(tmp_path):
    from torque.checks import metadata

    before, now = tmp_path / "beta", tmp_path / "acme"
    for folder, api in [(before, "64.0"), (now, "63.0")]:
        folder.mkdir()
        (folder / "Acme.flow-meta.xml").write_text(f"<Flow><apiVersion>{api}</apiVersion></Flow>",
                                                   encoding="utf-8")
    for kind in ("Profile", "PermissionSet"):
        (now / f"Acme.{kind.lower()}-meta.xml").write_text(
            f"<{kind}><description>{'a' * 256}</description></{kind}>", encoding="utf-8"
        )
    rows = metadata.check([str(now)], baseline=str(before), analyzer_mode="off", lessons=False)["findings"]
    assert [row["component"]["type"] for row in rows if row["rule"] == "doc.too-long"] == ["PermissionSet"]
    assert any(row["rule"] == "flow.api-version-behind" and row["severity"] == "error" for row in rows)
    assert "profile" in lesson("description-length-limit").body.lower()
    assert "--baseline" in lesson("flow-api-version-retrieved").body


def test_lessons_distinguish_manual_checks_and_metadata_rules():
    from torque.checks.rules_misc import SECRET_TYPES

    assert "button" in lesson("flow-screen-action-triggers").body
    scan = lesson("retrieved-metadata-secrets").body
    assert all(kind in scan for kind in SECRET_TYPES)
    assert "component" in lesson("retrieve-wildcard-gaps").body and "companion" in lesson("retrieve-wildcard-gaps").body


def test_permission_lesson_does_not_assume_a_field_query_for_a_permission_set(tmp_path, monkeypatch):
    from torque.checks import deployed

    (tmp_path / "Acme.permissionset-meta.xml").write_text("<PermissionSet/>", encoding="utf-8")
    monkeypatch.setattr(deployed, "retrieve", lambda *args: (set(), [], 1, {}, {}))
    monkeypatch.setattr(deployed, "_client", object)
    report = deployed.check("acme", source_dir=str(tmp_path))
    assert not report["fields"]
    text = lesson("permission-set-deploy-replaces").body
    assert "--target-org" in text and "--only PermissionSet:" in text
    assert "separately" in text


def test_result_and_coverage_examples_match_the_terminal(tmp_path, capsys):
    data = tmp_path / "acme.json"
    errors = [{"componentType": "Flow", "fullName": f"Acme{i}", "problem": "Example"}
              for i in range(80)]
    data.write_text(json.dumps({"status": 1, "result": {
        "status": "Failed", "done": True, "checkOnly": True, "details": {"componentFailures": errors}
    }}), encoding="utf-8")
    assert cli.main(["check", "result", str(data)]) == 0
    assert len(capsys.readouterr().out.splitlines()) > len(errors)
    from check_fixtures import Tree
    Tree(tmp_path / "project").permset("Acme_Reader")
    assert cli.main(["check", "metadata", str(tmp_path), "--analyzer", "off"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "Not checked:" in lines[-2] and "Coverage" in lines[-1]
    page = "docs/checks.md"
    assert "One screen" not in section(page, "## `torque check result`")
    assert "before" in section(page, "### Not checked").split("`Not checked`", 1)[1]


def test_getting_started_checks_the_job_before_the_comparison():
    text = section("docs/getting-started.md", "## 5.")
    deploy, comparison = text.split("torque check deployed", 1)
    assert "torque check result deploy.json --counts-only" in deploy
    assert "reported_success" in deploy and "check_only" in deploy
    assert "deploy-report.json" in comparison and "both" in comparison


def test_session_file_output_does_not_require_an_edition():
    mode = section("docs/browser-sign-in.md", "## Session file")
    assert "edition when known" in mode and "contents" in mode


def test_deploy_success_and_failed_capture_are_described_together():
    recovery = section("docs/package-migration.md", "## Recovery and local state safety")
    assert "partial snapshot" in recovery.split("stale", 1)[0]
    assert "Do not repeat a successful write" in recovery


def test_explicit_recall_shows_candidate_hints_by_default(tmp_path, capsys):
    root = workspace.init_workspace(tmp_path / "beta", "Beta")
    workspace.add_client(root, "acme")
    scope = ["--workspace", str(root), "--client", "acme", "--json"]
    assert cli.main(["lesson", "add", "Acme Flow", "--type", "Flow", *scope]) == 0
    capsys.readouterr()
    assert cli.main(["lesson", "for", "--type", "Flow", *scope]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["candidate_hints"]) == 1
    recall = section("docs/lessons.md", "## Recall")
    assert "candidate_hints" in recall and "Not shown by default: candidates" not in recall
    row = next(line for line in guide("README.md").splitlines() if line.startswith("| Lessons from earlier work |"))
    assert "waits for review" in row and "`torque lesson for`" in row and "as a hint" in row
