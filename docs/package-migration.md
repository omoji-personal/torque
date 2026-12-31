# Package continuation in Torque

The ten Python package roots carried over from the earlier toolkit are the implementation foundation. This is a continuation of the working consulting environment, with client configuration and persisted state moved out of the public distribution. It is not a rewrite of the daily workflow into an advisory-only engine. Internal `jsc_*` imports and compatibility command names are legacy identifiers kept for compatibility and to reduce churn. The source repositories were read only during the port.

The user's six months of daily use describes the earlier toolkit's overall working environment. It does not establish that every package, surface, later addition, or migrated integration has six months of live validation. The package-port checkpoints below are offline. A later bounded Salesforce metadata/data acceptance run is recorded in [validation](validation.md). These package checks did not exercise authenticated browsers or model providers. See [browser sign-in](browser-sign-in.md) for separate host-tab evidence.

## Provenance and selection

`packages/provenance.json` records every selected source file, source-relative path, original SHA-256, current destination SHA-256, and whether it changed. Source revision: commit `017c20fdf3b80ef3fc4b85d621e90aa36c21fc81` of the earlier toolkit's repository, which the manifest records under the neutral label `prior-toolkit`. Per-file hashes identify the actual inspected source bytes, including any local differences from that commit. New integration files are identified separately. The advisory catalogue retains its own nested provenance back to Torque `3c40916`.

The manifest and this tree name no earlier employer or product. Legacy identifiers
such as the `jsc_*` package names are kept for compatibility, and required public
author/license notices are retained, under the
[public naming policy](../CONTRIBUTING.md#public-naming-and-attribution).
They do not authorize private client records, authentication material or personal
paths in the distribution. When a carried file changes, retain its original
`source_sha256`, recompute `destination_sha256` from its current bytes, set `adapted`
to whether those hashes differ, and rerun `python scripts/check-provenance.py`.
A carried file that is removed leaves `files` and is kept under `removed_files` with
its source path, its source hash and the reason.

Selected code and generalized tests were imported. The source's managed application, client documents, org aliases, domain browser flows and test-user records, deployment histories, log archives, credentials, and global hook installation were excluded. Empty browser configuration and synthetic fixtures are intentional template inputs. Existing Apache attribution is retained in source headers and `packages/licenses/`; the third-party browser page-object manifest records a reference dependency, not bundled `node_modules` or a required runtime download.

| Root / import | Preserved behavior | Continuation changes |
| --- | --- | --- |
| `jsc_common` / `jsc_common` | Shared target classification | Call-time selected-client storage and configuration helpers; no default list of private production aliases |
| `revert` / `jsc_revert` | Metadata pre-snapshots, drift checks, per-org concurrency locks, execution wrappers, post-operation classification and polling, supported revert plans, manual recovery guidance | Selected-client state, current explicit target checked against snapshot org, same-interpreter wrapper execution, local stale-lock audit |
| `qa_orchestrator` / `jsc_qa` | 67-row change taxonomy, surface selection, exact-job/component MetaAPI verification, real dispatch, test-user validation | Generic application rows; no ambient global token required; client-specific adapters loaded explicitly; automatic gate-success claim removed |
| `debug_log_analyzer` / `jsc_loganalyzer` | Debug-log parsing, findings and scoring, static code checks | JSON includes analyzed-log coverage. Side-Eff checks the findings even when the analyzer exits zero. The Code Analyzer text report labels missing raw counts as `not reported` and keeps the totals calculated from listed violations separate. |
| `memory` / `jsc_memory` | The `torque lesson` commands, client-private storage resolved at call time, serialized writes | Rewritten as the [lessons loop](lessons.md): one Markdown file per lesson, scopes as folders (client, initiative, firm, platform), a scrub at capture, recall at the point of use, feedback, review and promotion. The hook-driven capture, spool, ranker, index and injector had no caller and were removed (`removed_files` in the manifest); `torque lesson migrate` imports the earlier JSON lessons |
| `browser_tests` / `jsc_browser_tests` | Authentication helpers, Login As, CDP support, Lightning component helpers, matrices, assertions, execution, screenshots/reports, registry-based cleanup, optional vision | Generic smoke flow plus explicitly supplied trusted client flow files; empty domain registry; honest empty/unknown coverage and cleanup outcomes |
| `meeting_processor` / `meeting_processor` | Adaptive video frame extraction, transcript parsing/correlation, output assembly, optional frame descriptions | Explicit output directory or selected-client meeting artifacts |
| `adversarial_probes` / `jsc_probes` | Static Apex analysis and probe synthesis | Generic sample inputs and install-aware dispatch; synthesized probes are not claims of executed tests |
| `ai_prompt_regression` / `jsc_ai_prompt_regression` | Output contracts, fixture loading, model replay and validation | Client-scoped prompt staging and explicitly configured fixtures; provider replay remains optional |
| `salesforce_advisory` / `jsc_advisory` | Nonblocking platform advice, read-only evidence collection, checks and receipts | Optional intended-user assignment filter; observations remain distinct from assertions/exceptions and effective-access proof |

Execution breadth includes metadata deploy and quick/resume/abort, anonymous Apex, record create/update/delete/undelete/upsert, tree import, bulk update/upsert/delete/import, permission-set and permission-set-license assignment, package install/uninstall, capture, polling, preview, and supported reverts. Preserving a wrapper does not imply every operation is automatically reversible. The existing capability model remains authoritative: several operations provide forensic snapshots and manual recovery instructions only. Data restoration limitations such as null and unquotable values remain explicit.

## Runtime and client configuration

Torque sets both `TORQUE_WORKSPACE` and compatibility `JSC_ROOT` to the selected **client directory**, such as `<workspace>/clients/example`, before invoking these packages. Helpers resolve paths at call time; an in-process A → B dispatch cannot retain A's imported defaults. The launcher restores the invoking environment afterward. Direct package users may explicitly select the same private directory.

Without `--output`, `torque meeting` writes to `artifacts/meetings/TIMESTAMP` under the selected client.
The direct package default is `state/meetings`. When you select a client, keep the video, transcript
and output outside other engagements. Use a plain directory for frames and regular files without
links for the pictures, timeline and counts. If the previous timeline and count
disagree, choose another folder before processing the recording. A meeting rerun prepares all three
in a temporary folder. Writers take turns installing the results, with the new
timeline published last. A failed installation rolls back the moves. If the
filesystem also prevents rollback, the error names the recovery folder.

Default state is under `state/revert`, `state/qa-tests`, `state/vision-staging`, `state/prompt-staging`, and `state/audit-logs`. Polling uses `state/revert/_polling_queue`. [Lessons](lessons.md) live in each scope's `lessons/`, events in `.torque/lessons/`. Run `torque lesson migrate --workspace PATH --client NAME` once per client to import `state/memory`. Torque ignores `JSC_MEMORY_DIR`. In Torque scope, a stale `JSC_REVERT_DIR` is ignored. Legacy direct package callers without `TORQUE_WORKSPACE` may still explicitly select that path. Default state and configuration destinations reject resolved symlinks that escape the selected client. Explicit external configuration paths are trusted operator input, not automatically discovered documents.

| Client input | Direct package environment / behavior |
| --- | --- |
| `config/qa-router.yaml` | `TORQUE_QA_ROUTER`; otherwise bundled generic matrix |
| `config/test-users.json` | `TORQUE_TEST_USERS`. Keep credentials out. `multiprofile` checks the schema and alias, plus ownership and mode 0600 on POSIX. `browser login` reads matching entries directly. |
| `config/browser-flows/` | `TORQUE_BROWSER_FLOWS`, a path-separator-delimited file/directory list; recursive trusted Python modules exporting `FLOW` with `FlowSpec` |
| `config/object-registry.yaml` | `TORQUE_BROWSER_REGISTRY`; supplies actual test-record carriers and cleanup scope |
| `config/ai-fixtures/` | `TORQUE_AI_FIXTURES`; enables real provider replay for selected client fixtures |
| `config/parity.json` | `{ "script": "parity.py", "baseline_org": "explicit-alias" }`; launcher rejects traversal with either separator, drive/root forms and resolved escapes, then maps to `TORQUE_PARITY_SCRIPT` / `TORQUE_BASELINE_ORG`. The dispatcher rechecks containment beneath the selected client's `config` before execution, including direct package calls with a selected root |
| Explicit browser connection | `TORQUE_BROWSER_CDP` or compatibility `JSC_BROWSER_CDP`; supplied CDP endpoint |
| Explicit overlay probe | `TORQUE_TEST_RECORD_OBJECT`, optional `TORQUE_TEST_RECORD_FIELD`; no product-specific object inferred |
| Gemini models | `TORQUE_GEMINI_MODELS`, comma-separated model IDs tried in order by screenshot vision and prompt replay; otherwise the default in `jsc_common/models.py` |

Ordinary QA and execution do not read global bypass tokens. Compatibility token helpers are retained only behind their explicit commands and store state under `state/legacy-tokens`. Browser test-data writes require an identified sandbox/developer org or an explicit run-level production-write choice. An unknown org is not reclassified as safe by a token. Read-only smoke does not require a mutation token.

Browser flows are executable configuration. Domain implementations, seed users and registry carriers must be supplied by the client configuration; bundled synthetic examples are not silently promoted into client test coverage. A custom mutating flow without a cleanup registry returns incomplete cleanup even if its individual checks pass.

## Evidence behavior corrected during integration

An advisory receipt lists unanswered impact checks and evidence layers. For example, a text value of `"false"` cannot establish a permission, and an unfinished count cannot establish an empty delete scope. Other checks continue. Ordinary reports still exit 0. A partial receipt with `--strict` exits 3, including when `--field` belongs to a different object from `--sobject`.

- Empty or all-skipped/all-not-applicable browser cells report `NOT_CHECKED`, score zero and nonzero exit. This is not successful coverage.
- A browser suite needs a new run folder and separate files for its manifest, report and audit log. If the selected org and the test-user file supply different org IDs, the suite stops before running a flow.
- QA needs one whole browser flow name in the description to select a journey and checks the reported steps and user identities before counting a pass.
- Prompt replay rejects an empty or invalid model list or a timeout of zero or less (exit 2).
- A cleanup query error can give `UNKNOWN`. A missing count gives `NOT_CHECKED` or `LEAK_OBSERVED` if another count shows survivors. A missing registry for a mutating flow gives `NOT_CHECKED`. These outcomes give a nonzero exit. Successful cleanup verification means no survivors with the run's name prefix among the configured registry carriers. Other objects are outside the check.
- Side-Eff requests structured log evidence and validates finding/count consistency and positive analyzed-log coverage. P0/P1 findings produce FAIL even when the analyzer completed successfully. Missing or malformed analysis produces ERROR. An org whose log query succeeds with no log produces MANUAL_REQUIRED with the next step (a trace flag for the intended user, a reproduction, a rerun); the analyzer exits 0 with `logs_analyzed: 0` and `analysis_scope: no_logs_found` there, and 2 when the query or log retrieval fails; logs that were read are still analyzed, with `logs_unread` counting the rest. The QA report says FAILURES only for a FAIL; a run whose checks could not run, with none failed, exits 2 and says how many, as does a run that cannot start (no router, no matching change type). Clean available logs do not prove the proposed change executed, or that unlogged effects are absent.
- The log parsers read each line's event and that event's own fields first, so text inside a debug message is never taken for an event, and read trigger code units in the format the Apex Developer Guide documents (`<Trigger> on <Object> trigger event <Event>|__sfdc_trigger/[namespace/]<Trigger>`). Recursion is a trigger starting again for the same event while still running, not its total runs (200-record chunks repeat a trigger legitimately). A finding starts at 6 nested levels (P1) and rises to P0 at 8. A validation rule is reported when it rejects DML a trigger performed. FATAL_ERROR is reported as `unhandled-exception`, once per error, whatever follows it. The rule tied to one org's `Bypass_Trigger_Settings__c` setting is removed, and text output labels each finding with the P0/P1/P2 its totals use. Changed: `jsc_loganalyzer` (`parsers.py`, `cli.py`) and `tests/test_parsers.py`, `jsc_qa` (`cli.py`, `dispatcher.py`, `report.py`) and `tests/test_report_completeness.py`. Destination hashes and adaptation flags reflect these edits.
- `meeting_processor/tests/test_meeting_processor.py` runs its checks only as a script, as the offline runner runs it; imported by pytest collection it is reported as skipped instead of exiting the collection. Its destination hash reflects the edit.
- `advisory evidence --user-id` scopes direct and group assignment queries to a validated Salesforce user ID. Without it, assignment observations explicitly refer to anybody in the org. Neither proves full effective user access. Operator not-applicable declarations do not replace an observed absence or unknown result. Report completeness distinguishes observations from accepted assertions and never means actual user access was technically proven.
- The replay scanner reports matching rule/count with redacted details and does not echo the matched credential. A lesson is scrubbed when it is captured (credential-looking values refused, personal data and Salesforce Ids masked; in firm scope a known client or initiative name, an org Id or an org host refused); the scrub is an aid, not proof, and raw operational state stays private.
- Select the client and org for recovery with `--workspace PATH --client NAME --org ALIAS`. Torque checks this target against the snapshot even with `--force`. Subprocess Python invocations use the running interpreter. Fallback execution avoids an unrelated `jsc` binary on PATH.
- In a [connected](connected-approval.md) workspace (2.0.0a15), the revert wrappers (`wrappers/_common.py`) and revert execution (`revert_executor.py`) run a write only when the gate has just consumed an approval for that exact command, and refuse when the target alias now resolves to another org ID than the approved one. They find connected mode themselves (refusing when the workspace configuration cannot be read), verify the approval again, return it when the org cannot be resolved, and a revert runs only the one wrapper command it names under its approval. Dry runs and workspaces not in connected mode are unchanged.
- In a connected workspace (2.0.0a15), the browser session setup (`jsc_browser_tests/auth.py`) checks the org against the consent and a granted browser window, and installs a request guard on the browser context that refuses requests to another Salesforce org. Outside connected mode it is unchanged.
- In 2.0.0a16, the browser runner (`jsc_browser_tests/runner.py`, `suite.py`, `auth.py`, `cli.py`) compares the signed-in Username read from the page with the alias's username. A guarded (connected) run stops on a mismatch or an unreadable username; an unguarded run records the mismatch and continues. Under a window a [delegated approver](delegated-approver.md) granted, the browser runs headless only and refuses debug settings (`DEBUG`, `PWDEBUG`, `DEBUG_FILE`) before it starts. `--json` prints an identity report per cell, which the qa dispatcher (`jsc_qa/dispatcher.py`) passes on and shows. `diagnostics.py` also redacts Salesforce session tokens by their shape and credential fields in JSON.
- In 2.0.0a18, the browser session setup (`jsc_browser_tests/auth.py`) returns to Lightning after Logout As before checking the original user; the suite (`suite.py`) includes the redacted preflight failure in every unexecuted cell's result; and with `--json` the runner (`cli.py`) prints the run folder on stderr so stdout stays JSON.
- From 2.0.0a30, a page username that differs from the org alias's username stops the browser test in every mode.
- In 2.0.0a19, the revert wrappers (`wrappers/_common.py`) refuse a connected write, running nothing, when the approval lookup fails with a workspace error such as the maintenance flag.
- The audit corrections recheck parity adapter containment in `jsc_qa/dispatcher.py` at execution, and check maintenance in `wrappers/_common.py` before dry-run and non-connected shortcuts. Package dispatch through `torque` also checks maintenance before importing the delegate. See [maintenance boundaries](engagement-records.md#maintenance) for in-progress operations and direct APIs outside this coverage. Original package source hashes remain unchanged in `packages/provenance.json`; destination hashes and adaptation flags reflect these edits.
- Windows launch: every package call that starts `sf` or `gemini` goes through `jsc_common/tools.py` (new), which finds the batch file Windows installs and keeps arguments literal (`jsc_revert/tool_launch.py`, new, falls back to plain `subprocess` when the revert package is used alone; the other packages do the same inline). Changed: `jsc_revert` (`org_detect.py`, `manifest.py`, `post_deploy_polling.py`, `snapshot_pre.py`, `wrappers/_common.py`), `jsc_qa` (`cli.py`, `dispatcher.py`, `seed_validator.py`), `jsc_browser_tests` (`sf_client.py`, `vision.py`), `jsc_loganalyzer` (`cli.py`, `code_analyzer.py`), `jsc_advisory/sf.py`, `meeting_processor/cli.py`, `jsc_ai_prompt_regression/harness.py`. `jsc_revert/revert_executor.py` starts its child with the real interpreter in a Windows virtual environment. `jsc_probes/cli.py` publishes a draft without a hard link where the filesystem has none. Destination hashes and adaptation flags reflect these edits.
- Neutral naming: comments, docstrings and notices in the carried packages describe their origin as the earlier toolkit, and the manifest records the source repository as `prior-toolkit`. Changed: `jsc_common/workspace.py`, `jsc_revert` (`__init__.py`, `mcp_capture.py`, `org_sequence.py`) and its tests (`test_org_sequence.py`, `test_restore_path.py`), `jsc_loganalyzer/code_analyzer.py` and its test (`test_code_analyzer.py`), `jsc_memory/__init__.py`, `jsc_browser_tests` (`report.py`, `provisioning/object_registry.py`), `jsc_probes` (`__init__.py`, `cli.py`), `jsc_advisory` (`__init__.py`, `cli.py`, `sf.py`, the note in `data/provenance.json`), the notes line of `jsc_qa/data/qa-router.yaml` and `packages/licenses/NOTICE.txt`. Three display strings changed with them: the browser suite report title (`Gold-Standard Suite Report`), the `jsc_revert.mcp_capture` parser description and the `--json` help of `jsc_loganalyzer.code_analyzer`. No behavior, identifier or license term changed. Source hashes and the source commit are unchanged; destination hashes and adaptation flags reflect these edits.
- Advisory catalogue content corrected from the field record (2026-11-14): `tooling-api-refuses-permission-objects` no longer says `FieldDefinition` and `EntityDefinition` exist only in the Tooling API; `deploy-order` gives one order for Apex and permission sets in its remedy and its requirement; `governor-limits-core` states the Winter '27 heap (10 MB and 25 MB). Each is listed in `jsc_advisory/data/provenance.json` under `adaptations`. `advisory notes` shows three notes by default (was two), so a plain field deploy shows `fls-not-automatic`. Every entry also carries an `applies` object written by hand (`tasks`, `types`, optional `errors` matchers), so the lessons recall need not guess a note's moment from its title. Changed: `jsc_advisory/data/salesforce-platform.json`, `data/provenance.json`, `cli.py`; destination hashes reflect these edits.
- Command help carries the reference the recipes used to repeat (unreleased): descriptions or epilogs for `torque advisory`, `lesson` (with `lesson helpful` and `lesson stale`), `recover` and each of its subcommands, `qa token-grant`, `token-show` and `token-revoke`, `browser sanitize-replay`, `probes`, `logs` and `meeting`. Help text only: no option, default or behavior changed. Changed: `cli.py` of `jsc_advisory`, `jsc_memory`, `jsc_revert`, `jsc_qa`, `jsc_browser_tests`, `jsc_probes`, `jsc_loganalyzer` and `meeting_processor`; destination hashes reflect these edits.

## Recovery and local state safety

After a successful, synchronous `--metadata` deploy, Torque tries to retrieve the
resulting state under the org lease. A capture failure leaves a partial snapshot.
Do not repeat a successful write. Undo checks and restores only components the deploy
report names, including their companion files. It leaves other items in the backup alone.
Without a usable list, undo restores only components named exactly by `--metadata`.
It lists the rest for review and returns 21 if any remain. The same holds for a name or a
kind you gave with `--metadata` that the report does not mention at all, and for anything the deploy sent
that undo does not cover: a new label in the label file, for example. Older snapshots keep their original scope.
Missing legacy baselines, failed retrievals, missing checksums and unknown state
refuse recovery even with `--force`. Verified differences require that explicit
override. Snapshots without complete before/after evidence, including deployments
finalized asynchronously without a captured result, require manual review.

With complete captures before and after a deploy of both new and existing components,
undo checks both groups, restores the saved versions and names the new ones it leaves
in Salesforce (exit 21 on success). A missing component stops this restore even with
`--force`. For a mixed deploy made with 2.0.0a29, review `metadata-before/` for manual
recovery. If all components were new, there is nothing to restore (exit 51).

Undo of a deploy covers objects, fields, field sets, record types, validation rules, list views, compact layouts
and web links, page layouts, Lightning pages, tabs, apps and quick actions, flows, Apex classes, triggers, pages
and components, Lightning web components and Aura bundles, static resources, custom labels, global value sets,
custom metadata records, permission sets and custom permissions. For any other kind, such as a report, the
deploy works but ends with exit 30, and an earlier version has to be put back by hand.

`torque deploy` submits with `--async` and saves the job ID before waiting on an
exact-job report under the same org lease. The default wait is 33 minutes;
`--wait N` sets a positive number of minutes and the report subprocess timeout
is N minutes plus ten minutes. `--async` skips the report wait. Before waiting,
Torque saves the pending job ID and tries to queue it for `torque revert post-deploy poll`.
If that fails, it warns and continues. Look for `payload.polling_queue_entry_id`
in the snapshot. The recovery executor's metadata-child
timeout covers submission, the requested report wait, and local capture overhead;
`JSC_REVERT_EXECUTE_TIMEOUT_S` can raise this minimum. After a successful deploy
with `--metadata`, Torque tries to capture the new baseline. Check the snapshot
before relying on it. Polling records completion separately from recovery readiness.
An unknown post-deploy baseline requires manual review. Compare the job report with
the saved `metadata-before/` files and check for later changes before restoring
anything the job sent. A timeout without an ID warns that the
server-side deploy may still be running; inspect it before retrying.
Reports use the recorded deployment project directory. A wrapper-created project
is retained at its short temporary path, recorded in `payload.staged_project`,
so later polling can rebuild the CLI's cached component manifest without adding
the snapshot directory's depth to Windows paths. Its files use the private atomic
writer. The wrapper or poller removes this project after a confirmed terminal job.
Keep it and an ordinary caller project available while deployment is pending.
Unknown outcomes and exhausted polling retain the temporary project for investigation.
Polling keeps unreadable queue entries for review and waits when a deploy still
holds the org lock. `torque revert deploy-abort` returns 0 for a confirmed cancellation
and 20 if the deploy already succeeded. A reply for a different job can give exit 30.

When Torque copies source into a temporary project, it refuses links and files that
would overwrite one another. Deploy also forwards `--test-level`, repeated `--tests`, `--api-version`,
`--ignore-conflicts`, `--ignore-warnings` and `--post-destructive-changes`.
Options are recorded with the snapshot and remain part of the approved command.
Plan manual recovery for destructive manifests or a mix of different ways to
select components, such as a folder and `--metadata` together. Neither a dry run
nor a manifest-only deployment captures metadata before-state. Before quick
promotion, explicitly retrieve the validated components into a private baseline
directory with `sf project retrieve start --metadata Type:Name --target-org ALIAS
--target-metadata-dir PRIVATE_BASELINE --unzip --json` and verify the saved files; this
baseline supports manual recovery, including outside the current project.
If Torque cannot read the validated component list, quick deploy warns and
can still go ahead, so check that baseline yourself.

Bulk update/upsert reads UTF-8 CSV headers with or without a BOM and matches field
names without regard to case. Bulk loads reject empty or repeated column names
and rows of the wrong length. Bulk import also stops if there are no data rows (exit 10).
A missing key header or no usable keys fails capture.
Update rejects malformed IDs with the CSV row number in every org kind. Upsert
allows blank keys alongside usable keys and counts them as inserts. Each captured
existing row includes `Id`; `before.json` preserves typed values, `before.csv`
supports review, and `replay.csv` uses `#N/A` to restore prior nulls. If an old value was
the text `#N/A`, Torque warns and leaves that cell blank for manual restoration from
`before.json`. Review `replay.csv` before a manual bulk update in the same org,
using `--line-ending LF` to match the replay file on every OS.
All three artifacts use the private atomic
writer. For each nested relationship column, the query also captures the parent's
`Relationship.Id` in `before.json` and `before.csv`, without adding that evidence
column to `replay.csv`. A null external ID does not prove there was no parent.
Blank relationship cells leave the current link unchanged. To restore such a link,
replace the relationship column with its actual lookup field in a reviewed replay
file: use the captured parent Id, or `#N/A` only if that parent Id was null.
Replay does not restore fields outside the input or remove automation-created
children. Automation runs again and replay overwrites later edits.
Older CSV-only bundles require
a reviewed replay file because empty cells do not restore nulls. For upsert inserts,
use successful results from the exact bulk job to identify IDs for removal.

Bulk upsert checks each returned external key against its query. Without an exact
match, two possible matches that differ only in case make the backup incomplete. A blank Id or a
confirmed missing external key can mean an insert. A supplied Salesforce Id
requires a matching record in the backup.
Torque checks updated IDs against the backup whether the command finishes
the job or the poller observes it later. A completed bulk import or upsert with
unverifiable result IDs can return 30 even though the write succeeded. A job
that reports fewer rows than the file holds returns 21. In both cases compare
the file with the job's result files before recovery. Do not repeat a successful write.
Bulk delete requires a true or false hidden flag for every described field in
either kind of org. A delete needs more than the record IDs for its backup.
For a tree import, Torque submits saved copies of the plan and data files and
checks the returned IDs against the number of records, including children.
Undo of an update stops if the fields saved for restoration disagree with the
recorded command. Review any fields missing from the saved result before deciding
whether to use `--force`. Undo of a creation checks for later edits and requires
a second matching read immediately before deletion, even with `--force`.

Permission-set and license assignment preserve repeated `--name` and
`--on-behalf-of` values in execution and evidence. Complete before and after queries
save both `assignment_before_ids` and `assignment_after_ids`. Torque lists the difference
as newly observed IDs. By default it uses the username from org resolution. It can also
query explicit usernames. Aliases skip those queries. If either list is missing, IDs
from the assignment response can still be marked `captured`. Check which assignments
are new before removing any. Other writers can change the results between queries.
If the CLI exits successfully but the assignment reply is unreadable, check the org
before retrying (exit 30). `apex run` submits a saved copy of the UTF-8 file and prints
its manual-recovery warning in every org kind without reading stdin and steers
data changes to `torque data` or staged loads. CLI failure details are printed
and Apex error logs are saved; connected approval still
applies, and anonymous Apex remains outside automatic recovery.

Before-state coverage maps narrow source folders relative to the deploy's working
directory. Its shared metadata registry covers object children, rule containers
and common standalone types in their source and metadata retrieve formats.
Coverage still requires recovery companions where applicable, such as Apex source
and its metadata file; a registry mapping alone does not establish completeness.

For `torque approval request --before-state`, use a complete record export.
Torque keeps the original and makes individual copies of identified records. It
checks CSV column counts and looks for duplicate fields in JSON. A query that
reports failure, unfinished work or a total that disagrees with the row count
cannot supply a backup. A record import does not establish which org supplied it.

Cooperating revert wrappers use `~/.torque/org-locks/<canonical-org-id>.json` with the 18-character ID in lowercase.
The validated org ID includes its case checksum so case-insensitive filesystems
keep different orgs separate. Aliases, selected clients and snapshot locations do
not affect this key. `TORQUE_ORG_LOCK_DIR` can select one absolute local namespace
for the account; every cooperating process must use the same setting. Finish old
wrapper processes before upgrading to this namespace. Snapshots remain private
to their selected client. The lease covers verification through recovery-wrapper
completion, with validated parent-to-child ownership handoff. It coordinates one
OS account on one machine, not other accounts, machines, Salesforce users, direct
`sf` commands or independent browser writers. It is not a remote org lock and
cannot prevent edits between the deployment and the immediate capture.

The retrieve writes its temporary project file and hash list directly. Torque uses
the atomic writer for the deployment project and snapshot files such as
`underlying-result.json`. It uses exclusive random temporary files, complete writes,
file sync and atomic replacement. POSIX creates files at mode 0600 and uses
directory descriptors with no-follow opens through the parent path. Windows uses
`CREATE_NEW` with a protected owner/System DACL at creation, and pins parent
directory handles without delete sharing until replacement completes. Reparse
points are refused. Windows-specific ACL and directory-swap regressions run on
Windows; POSIX mode assertions do not establish Windows permissions. The
directory-swap threat requires an actor able to modify a relevant parent.

Single-record upsert parses quoted assignments once, rejects conflicting external
IDs and duplicate fields in JSON values, and includes the key in a one-record
sObject Collections PATCH sent through `sf api request rest`. Values retain the
CLI's literal backslashes, boolean conversion and JSON relationship objects.
The external ID remains a literal key.
A failed or incomplete lookup stops on every org type.
The installed Salesforce CLI must provide that command; there is no create/update
fallback. The pre-query captures evidence and does not choose the write branch.
Torque sets `upsert_mode` to insert or update only when the successful response
includes a boolean `created`. Otherwise it stays null and a successful write has
a partial snapshot (exit 30). Recovery is manual.
[Salesforce sObject Collections upsert contract](https://developer.salesforce.com/docs/platform/api-rest/guide/resources-composite-sobjects-collections-upsert.html).

For single and bulk updates and upserts, Torque stops before a production write
if it cannot verify every old value and reports row counts and column names
without showing values. In a sandbox an update or a bulk upsert can proceed with a
warning and a partial backup.

Record update/upsert exit zero only when the mutation and required captures
succeed. Exit 11 can mean a successful nonproduction update with missing before-state.
Check the saved phases. An interrupted initial lookup can give exit 30, as can an
incomplete readback or an unknown outcome. A partial manifest records `mutation_succeeded`
and the underlying phase separately.
If the child process running a recovery is interrupted, `torque recover run` reports
an unknown outcome and returns 30. Inspect the target before retrying.
After a confirmed successful write, repair or inspect capture rather than retrying
the mutation. Revert and browser subprocesses decode UTF-8 explicitly and refuse
undecodable structured output. Available invalid bytes are retained privately in
revert evidence, never interpreted as captured field values. Browser diagnostics
redact credential keys recursively and redact Salesforce auth URLs in text.

A lesson is one file, written whole through a temporary file and a rename. A change
to a lesson and every append to the events log hold one OS file lock per scope folder,
with the same bounded wait on every system. Torque skips unreadable lesson files and
leaves them intact. For all reported problems in a client's scope, use
`torque doctor --workspace PATH --client NAME --json`. The text reminder names up to five.

## Packaging contract

The root Torque distribution packages all ten import namespaces. The base install requires PyYAML. The optional `meeting` extra adds Pillow for frame operations. The `browser` extra adds Playwright for scripted browsers and saved sessions. Signing in a host tab needs no Playwright. Most core/advisory/revert/memory/probe code otherwise uses the standard library. Browser binaries, Salesforce CLI, ffmpeg, and Gemini are external dependencies for specific tasks. Installing Torque does not authenticate, install global hooks, or invoke providers.

Required installed data:

- `jsc_qa/data/*.yaml`
- `jsc_browser_tests/config/*.yaml`
- `jsc_advisory/data/*.json`
- `jsc_ai_prompt_regression/fixtures/**/*.{json,txt}`
- Attribution files from `packages/licenses/`

Fixtures are local format demonstrations. The browser source self-test reports unavailable when omitted from a wheel; it cannot succeed on an empty installed test directory. Source-tree import fallbacks remain in some inherited helpers for compatibility, while real delegated subprocesses use installed namespace imports and the active interpreter.

## Offline validation and limits

The port's focused validation used a private temporary `JSC_ROOT`, no `TORQUE_WORKSPACE` except isolation-specific tests, bytecode disabled, and PATH sentinels replacing `sf`, `sfdx`, `gemini`, `claude`, and `codex`. Sentinel invocations exercise unavailable-tool/failure paths; no real Salesforce or model command ran. Client-isolation tests explicitly switch `TORQUE_WORKSPACE` A → B, seed stale CWD lessons and legacy variables, and verify no cross-client state is selected. Concurrency tests retain four real independent worker processes with bounded timeouts.

Port checkpoint results:

| Validation | Result |
| --- | --- |
| Focused pytest: common + continuation regressions, browser matrix/scoring/cleanup, all memory tests, revert restore-path seam | 155 passed |
| Generalized QA standalone fixture harness | 96 passed |
| Revert CLI integration standalone harness | 33 passed |
| Revert extended wrappers/polling standalone harness | 124 passed |
| Parent final integrated pytest validation | 329 pytest tests + 76 subtests passed |
| Parent final standalone validation | All 12 standalone suites passed; source-specific managed-class examples remain excluded |
| Parent installed CLI smoke | 49 recipes, nine delegate commands, private initialization and two-client isolation passed |

The parent repository's `scripts/test-offline.py` runs pytest-compatible suites and imperative source harnesses separately. Use the final root test output for release-level counts; the table above records observed checkpoints, not a substitute for the final wheel run. Focused port command was `python3 work/package-validation/run-focused.py` in the task workspace; individual repaired harnesses ran as `python3 packages/<root>/tests/<name>.py` with the same private environment and blocked PATH. Exact commands and outputs are retained in the task work directory.

Not established by these tests: authenticated org changes, deploy/revert against a real sandbox, effective user access, real Login As/CDP identity, client-specific flow coverage, actual cleanup of client records, model-provider execution, video-provider performance, or acceptance by a specific firm. These are runtime/pilot validation tasks, not reasons to remove the preserved implementations. a11y and visual regression remain deferred; TAA/Hostile-QA include manual agent workflows rather than an automatic finished pipeline. The public tool preserves those distinctions.
