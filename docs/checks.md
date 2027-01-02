# Checks: before and after a deploy

These three commands leave org data and source files unchanged. When `check metadata`
displays lessons, it can record `shown` events in the selected workspace.

| Command | Reads | Calls an org |
|---|---|---|
| `torque check metadata [PATH ...]` | the metadata files about to be deployed | no |
| `torque check result RESULT.json` | a saved `sf project deploy start\|validate\|report --json` result | no |
| `torque check deployed --target-org ALIAS ...` | what a deploy left in the org | yes, read-only, through the Salesforce CLI |

## The route

```sh
sf project deploy start --source-dir force-app --target-org ALIAS --dry-run --json > dry-run.json
torque check result dry-run.json                       # did the validation pass, and why not
torque check metadata force-app --changed-from dry-run.json
```

Review the validation and findings. Exit 0 from `check result` means the file was read.
Check for `reported_success` and `check_only: true` with `torque check result dry-run.json --counts-only`.
Fix issues and validate again. Deploy only after confirming the target and scope.

```sh
sf project deploy start --source-dir force-app --target-org ALIAS --json > deploy.json
torque check result deploy.json --counts-only
```

Check for `reported_success` and `check_only: false` before comparing. The comparison
also accepts validation files.

```sh
torque check deployed --target-org ALIAS --changed-from deploy.json
```

Save JSON directly. A pipe can hide failure.

## `torque check metadata`

A static check of Salesforce source format (`*.field-meta.xml`, `*.object-meta.xml`, `*.flow-meta.xml`,
`*.validationRule-meta.xml`, `*.permissionset-meta.xml`, `*.permissionsetgroup-meta.xml`,
`*.recordType-meta.xml`, `*.customPermission-meta.xml`, `*.profile-meta.xml`, `*.flexipage-meta.xml`,
`*.layout-meta.xml`, custom metadata records, settings and credential files, `*.cls`, `*.trigger`) and of
Metadata API format where it is cheap (`objects/X.object` with its fields, validation rules and record
types, `flows/X.flow`, `permissionsets/X.permissionset`, ...). The check runs locally. It uses
PyYAML for `torque-check.yml` and can run Code Analyzer. Malformed XML in a component it
reads gives `file.unreadable`. This includes an unreadable Apex companion such as
`Acme.cls-meta.xml`. Empty or invalid UTF-8 Apex source and a companion with the
wrong type or no valid API version also give `file.unreadable`. A missing companion
still leaves status and API version unchecked.

```
torque check metadata [PATH ...] [--changed-from RESULT.json | --baseline DIR | --only Type:Name ...]
                      [--analyzer auto|off|required] [--ignore RULE ...] [--fail-on never|error|warning] [--json]
```

### Scope: say what the change is

A retrieved folder is mostly baseline (in the field record, 2,497 components sat in the deployed folders
against 257 the agent authored), so the check needs to know which components are the change.
Give each of `--baseline`, `--changed-from` and `--source-dir` a single nonempty path
when you use it. Both metadata checks stop if they find a damaged `sfdx-project.json`.
Fix the named file and retry. A project file is optional.

| Option | In scope | Notes |
|---|---|---|
| `--changed-from RESULT.json` | components the result reports as Created, Changed or Failed | Recommended. Unchanged and Deleted are counted, not checked. Result entries with no file under PATH are listed. Read with the same tolerant reader as `torque check result`. |
| `--baseline DIR` | new and changed components, by comparison with a copy retrieved before the change | When Torque can tell, a finding on a changed component says `inherited` or `new in this change`. Standalone Code Analyzer findings have `inherited: null`. Flow descriptions count only new elements. A baseline is needed for `page.sections-lost` and for an apiVersion that the change lowers. |
| `--only Type:Name` (repeatable) | the named components | Names not found are listed. |
| a PATH that is a file (with or without folders) | every file and folder given | The project folder around them is read for context (field definitions, grants elsewhere). |
| none | everything under PATH | The first line says so, with the counts and the three options above. |

Field access is looked up in the permission sets and profiles that ship with the change: those in the
result (excluding Failed and Deleted), those named with `--only` or given as files, or all of them under PATH for
`--baseline` and for no scope. A grant in a permission set under PATH that is not in the change is named in
the action.

### Output

Text: a first line with the scope and counts; findings grouped by component, most severe first, each with
rule id, file, line, the problem and `Do:` the action; lessons from earlier work when the lessons package
offers them. After the Code Analyzer summary, "Look at this first" names up to three rule
and component pairs with errors or warnings not marked inherited. Totals and the limits
of the check follow, then a line that counts the change ([below](#not-checked)). If the check is not
complete, or Code Analyzer is not installed, the last line says so.

`--json` prints the same as one object, schema version 1: [`check-metadata.schema.json`](check-metadata.schema.json).
Every finding has `rule`, `severity` (`error`, `warning`, `note`), `source` (`torque` or `code-analyzer`),
`component` (`type`, `name`, `status`: `new`, `changed`, `failed`, `unknown`), `file` (relative to `base`
when possible, otherwise absolute),
`line`, `message`, `action`, `inherited` (`true`, `false`, or `null` when it cannot be told) and
`confirmed_by` (the analyzer rules that reported the same problem).

Exit 0 means the check is complete, whatever it found. Exit 1 means `--fail-on` matched
a finding that was not marked inherited. Exit 2 means unusable input, such as a missing path,
unreadable result, a deploy that is not finished, a `--baseline` folder without metadata, bad
`--only`, unknown Torque rule or bad config. Torque accepts `code-analyzer:` rule names without
validating them.

Exit 3 means that something you asked for was not looked at. The report shows what the other
rules found, and its last line names each gap, the reason and what to do. In the JSON,
`complete` is `false` and `gaps` lists them (`name`, `why`, `do`). These are gaps:

- a file in scope that cannot be read, or one whose original in the baseline cannot be read, so
  a lost grant could not be seen
- a component named with `--only` or in the deploy result that has no file under PATH
- no metadata file at all under PATH
- Code Analyzer, or one of its engines, that did not run on files it applies to ([below](#code-analyzer))

If `--fail-on` matches as well, the exit is 1, or 3 with `--analyzer required`. Types without
rules, deleted and unchanged components and ignored paths are no gaps. If nothing else is in the
change, the exit is 0 and the report says "Nothing was checked".

### Rules

| Rule | Severity | Inspects | Known limits |
|---|---|---|---|
| `file.unreadable` | error | a file that is not well-formed XML, holds a DOCTYPE, or cannot be read | no other rule runs on that file |
| `access.field-without-grant` | error with `--changed-from` or `--baseline`; warning with no scope (the field may not be new) or with `--only` or files; note when a permission set elsewhere in the project grants it and `--only` or the files did not name it | a new custom field that takes field-level security (not required, not master-detail, not on a custom metadata type, platform event or custom setting) with no readable or editable `fieldPermissions` entry in a permission set in the change | grants made in Setup or as data records are invisible; a custom setting is recognised only when its object file is read; with no scope every field counts as possibly new |
| `access.grant-only-in-profile` | warning | the same field granted only by a profile in the change | |
| `access.formula-field-editable` | error | edit without read, or edit on a formula, roll-up summary or auto-number field (including Activity via Task and Event) | Only the field type check needs the definition. |
| `access.profile-in-change` | warning | a profile file in the change | |
| `access.permission-set-removes-grants` | warning, error for losing more than half of the baseline grants, or note | A permission set deploy replaces the set. With `--baseline`, each missing grant counts even if the total rises. With `--changed-from`, a Changed set gets a note to retrieve and compare first. | Counts entries by section and name. A Created set or a check without either option gets no finding. |
| `access.powerful-permission` | warning | Modify All Data, View All Data, Manage Users, Author Apex, Customize Application, Modify Metadata, Manage Profiles and Permission Sets, Assign Permission Sets; View All, Modify All or View All Fields on an object; in a permission set (one finding each) or a profile (one finding listing them) | |
| `doc.description-missing` | warning | an empty or missing description on a custom field, custom object, flow, validation rule, permission set or group, record type or custom permission | presence only, not whether the text is right; standard and managed components are skipped |
| `doc.description-placeholder` | note | a description that repeats the label or API name, or is TODO, TBD, test, ... | |
| `doc.too-long` | error | field description over 1,000 or help text over 510 characters; permission set or validation rule description over 255 | other types' limits are not checked |
| `doc.help-text-missing` | note | a custom field a user fills in (not formula, roll-up, auto-number, external Id, custom metadata, platform event, big object or custom setting) without help text | a field on no page layout is still reported |
| `doc.flow-elements-undescribed` | note | one finding per flow: elements without a description; with a baseline, only elements new in this change | resources (variables, formulas) are not counted; Code Analyzer's MissingDescription covers them |
| `doc.description-names-version` | note | a flow description that names a version number ("v2", "version 3"; not "API version 62.0") | |
| `doc.apex-header-missing` | note | a non-test Apex class or a trigger with no comment above its declaration | method-level ApexDoc is Code Analyzer's (pmd ApexDoc) |
| `flow.no-fault-path` | warning | Create, Update, Delete Records, actions and Apex plug-ins without a fault connector (an empty one counts as none); note for Get Records and Subflow | before-save flows are skipped (they have no fault paths); an element that runs only on another element's fault path (the handler) is not asked for its own |
| `flow.work-in-loop` | error | Get, Create, Update, Delete Records, actions or subflows inside a loop body | an element is inside a loop when it can be reached from the loop's next-value connector without passing through the loop, and the loop can be reached again from it (every connector followed, fault connectors included). An element on a path that leaves the loop for good runs at most once and is not reported; Code Analyzer's DbInLoop does report it, so both can appear |
| `flow.no-entry-conditions` | warning | a record-triggered flow with no filters and no filter formula in its Start element | |
| `flow.reruns-on-every-update` | warning | an update-triggered flow with entry conditions, no change check at Start and a scheduled path or reachable Create Records, action, Apex plug-in or subflow | The rule follows default paths. It looks for the change-to-meet setting, Is Changed set to true and references to ISCHANGED, PRIORVALUE, ISNEW or `$Record__Prior`. In filters and decision outcomes it checks AND, OR and numbered groups. An optional change test leaves that path open. A formula reference is a hint. Torque does not evaluate the formula. |
| `flow.after-save-same-record` | note | an after-save flow whose only data change updates the triggering record | |
| `flow.hard-coded-id` | warning | a possible record Id in a flow string value, formula, filter formula or text template. It needs a zero in position six, at least three digits and a valid case checksum for 18 characters. | The message shows the key prefix only. A 15-character match must start with a digit, `a`, `m0`, `kA` or `ka`. All-digit strings, `000` prefixes and timestamp patterns are skipped. |
| `flow.api-version-behind` | note | apiVersion below the project's `sourceApiVersion`; error when the change lowers it below its baseline | another flow being newer is not a reason: a flow's version may be held back on purpose |
| `flow.screen-action-without-trigger` | warning | a screen action no trigger in its screen runs and no screen component names (it deploys and never runs); note for a trigger event name other than `flow__screeninit` or `flow__screenfieldattributechange` | event names other than those two were not observed and may be valid |
| `flow.default-names` | note | default or copied names and labels (Copy_1_of_..., Decision_1, myDecision, New Outcome) | |
| `flow.active-in-source` | note | a flow file asks for Active (a sandbox activates on deploy; production only with "Deploy processes and flows as active"); once per report, on the first such flow | a Draft or Obsolete file gets no note |
| `flow.system-mode-without-sharing` | note | `runInMode` SystemModeWithoutSharing and the description does not mention sharing, system mode or system context | |
| `flow.choice-compared-to-literal` | warning | a formula that compares a choice screen field to a text literal (a formula reads the choice's label, not its value) | decisions are not inspected |
| `flow.lookup-missing-first-record-only` | warning | Get Records that stores output automatically without `getFirstRecordOnly` (the deploy fails) | |
| `rule.hard-coded-id` | warning | a record Id in a validation rule formula | |
| `rule.profile-or-user-literal` | note | a formula comparing `$Profile.Name` or selected user or role fields to a literal | With the field on the left, the rule checks user name, email, profile Id, Id, alias, first and last name, and role name or developer name. `OwnerId <> $User.Id` is not reported. |
| `rule.no-error-message` | warning | a validation rule without an error message | |
| `page.sections-lost` | warning | a Lightning page (labelled field sections and tabs) or layout (labelled sections) with fewer labels than its baseline | needs `--baseline` |
| `name.case-collision` | warning | two components of one type, or two names inside a flow, that differ only by case | |
| `managed.component-in-change` | warning | a component whose own name carries a namespace other than the project's | a field you added to a managed object is not reported |
| `code.no-sharing-declaration` | note | a non-test Apex class without `with`, `without` or `inherited sharing` | |
| `code.test-without-assert` | warning | an Apex test class with test methods and no assertion | assertions in a helper class are not seen; ignore the rule for that class |
| `code.see-all-data` | warning | an Apex test with `SeeAllData=true` | |
| `secret.looks-like-secret` | warning | in custom metadata records, settings, named and external credentials: a value that has a known secret shape, or that sits under a key named like a secret and looks like one | reports the file and key name only, never the value |

Left out, because they cannot be computed honestly from the files: a literal threshold that a decision says
must be configurable (a number in a filter may be right), and acceptance criteria that have no component.
Those belong to review against the change record.

### Code Analyzer

`--analyzer auto` (the default) runs `sf code-analyzer run` through the bundled adapter
(`jsc_loganalyzer.code_analyzer`) on the in-scope flow, Apex and Lightning component files, in the project
folder so a `code-analyzer.yml` there applies, with `--rule-selector Recommended --rule-selector flow`: the
flow engine's MissingFaultHandler, MissingDescription, UnreachableElement and UnusedResource rules are not
tagged Recommended and a default run skips them. `SF_DISABLE_TELEMETRY=true` is set for the run unless
you set it otherwise. If you run the adapter directly, give `--output-file` a new
filename because it leaves an existing report alone and exits 2.

Its findings are merged under their own ids (`code-analyzer:ENGINE:RULE`, severity 1 to 2 error, 3 warning,
4 to 5 note). Where a Torque rule reports the same problem on the same file and element, it is reported once,
as Torque's finding with the analyzer in `confirmed_by`, at the higher of the two severities (`confirmed_by`
then says "severity N, so error"), and `--fail-on` reads that severity:

| Code Analyzer rule | Torque rule |
|---|---|
| flow MissingFaultHandler | `flow.no-fault-path` |
| flow HardcodedId | `flow.hard-coded-id` |
| flow DbInLoop | `flow.work-in-loop` |
| flow TriggerEntryCriteria | `flow.no-entry-conditions` |
| flow DefaultCopy | `flow.default-names` |
| flow SameRecordUpdate | `flow.after-save-same-record` |
| flow MissingDescription | `doc.description-missing`, `doc.flow-elements-undescribed` |
| regex AvoidOldSalesforceApiVersions | `flow.api-version-behind` |
| pmd ApexSharingViolations, ApexUnitTestClassShouldHaveAsserts, ApexUnitTestShouldNotUseSeeAllDataTrue | `code.no-sharing-declaration`, `code.test-without-assert`, `code.see-all-data` |

Ignoring a Torque rule also drops its analyzer twin. The analyzer is optional. When it is not installed the
report says how to install it (`sf plugins install code-analyzer`; the flow engine needs Python 3.10+) and ends
with "Torque's own rules only, Code Analyzer is not installed." The exit stays 0, or is 3 with
`--analyzer required`.

When the analyzer is installed but does not run, or one of its engines does not start or breaks off, the exit
is 3. The findings of the other engines stay, and the report names the engine and the reason. Without
Java 11 or newer these are pmd, cpd and sfge, so most Apex rules; without Python it is flow. Install what is
missing, or switch the engines off in the project's `code-analyzer.yml`, which makes the run complete again:

```yaml
engines:
  pmd:
    disable_engine: true
  cpd:
    disable_engine: true
  sfge:
    disable_engine: true
```

The report's Code Analyzer line names the engines that ran. Rules of an engine that is not named there were not checked.

`--analyzer off` leaves the analyzer out on purpose. The report then lists its rules under "Not checked", and the exit is 0.

### `torque-check.yml`

Optional, in the project folder (found from the first PATH up to the folder holding `sfdx-project.json`).
Every entry needs a reason. Give each field once. To ignore two paths, use two entries.
An explicit field can override a shared YAML default.

```yaml
ignore:
  - rule: doc.help-text-missing
    reason: help text is maintained on the page layouts
  - path: force-app/main/default/classes/legacy/*
    reason: legacy code outside this engagement
  - rule: code.test-without-assert
    path: "*/AssertHelperTest.cls"
    reason: assertions live in the helper
```

### Not checked

The `Coverage` line counts the change and says how many components were checked. It shows
up to 10 names per reason for skipping a component. This includes missing files, types
without rules, deletions, unreadable files, Lightning components without Code Analyzer
and pages or layouts without a baseline. `check deployed` also lists gaps in activation
or access checks. Use `--json` on either metadata check for the full list under
`coverage.not_checked`. Components found only in the baseline are counted separately.
`torque qa run` ends with a similar count of checks and prints a text report.

The `Not checked` line comes just before coverage. In JSON, use `not_checked`. This list
always includes grants made in Setup or as data records, assignments, actual user access,
flow activation and the quality of descriptions and help text. It can also include
unchanged components, missing files and types with no rules here (with
the number of files, for a folder as for a deploy result; with `--baseline`, the new and changed files),
lost page sections without a baseline, inherited problems without a baseline, and Code Analyzer's rules
when it did not run.

## `torque check result`

```
torque check result RESULT.json [--json] [--counts-only]
```

The report shows the status, deploy ID, target org and whether the job was check-only
or real, when the file gives them. It counts components created, changed, unchanged,
deleted and failed. It lists reported component failures (type, name, problem, line),
test failures (class, method, message) and coverage warnings.

The next step depends on the result. Fix reported validation failures and validate again.
After a successful validation, run `torque check metadata --changed-from RESULT.json`
and review the findings before deploying. For a queued job, save
`sf project deploy report --job-id ID --target-org ALIAS --json` to a file.
If a successful real deploy lists only unchanged or deleted components, confirm each
deletion in the org. There is nothing to compare.

The file can also be `deploy-report.json` or `underlying-result.json` from the folder of a deploy that ran
through `torque deploy`. `check deployed --changed-from` reads the same files.

For a local assessment without free text, run `torque check result RESULT.json --counts-only`.
It emits JSON with counts and flags. It omits the filename, job ID, org, component
names and diagnostics, including on a read error. Use only where the material and
these counts are permitted. The same `assessment` field appears in full `--json`.
Only `reported_success` indicates a consistent success report. For a validation,
also require `check_only: true`. Exit 0 means the reader ran successfully.
Confirm the target and intended scope outside this file check. These fields
cannot establish authority, live state or correct behavior.

Guidance to proceed requires a job ID, `Succeeded`, positive `done` and `success` flags,
an explicit check-only or real deployment type, and component detail consistent with the
reported total. The total is compared with the server's own component list when the file has one;
manifest entries (`package.xml`, `destructiveChanges*.xml`) are not components. A CLI error or reported component or test failures take precedence over
success flags. JSON includes `test_errors` even when the individual failures were omitted.
If the file is inconclusive, save the full report and check the intended org and scope.

For `ambiguous_json`, identify the intended job separately. The counts-only view
withholds numbers and flags that might belong to another job. For
`conflicting_components`, the component names or change states disagree or are uncertain.
With `success: true` and a nonempty server list, every local change must appear there.
A failed job can list only some changes.
An unchanged local parent can be extra. A missing server flag alone cannot cancel an
explicit change. An escaped name (`A%2FB`) and the plain one (`A/B`) are the same component, in
every list and in the org's answer; if one of them failed, the component failed. A matching path
cannot replace a different component identity. Automatic scope rejects ambiguous JSON,
unreadable component rows, conflicting components, multiple local definitions for a
reported component and conflicting counts. Repeated entries with the same name and state
can count once. An empty test result (`null`) is accepted when the total and completed
test counts are both zero. Torque compares test totals even when the job ID or
deployment type is missing. For a saved command, a failed
exit or a mismatch between the requested and returned job IDs rules out a success report.

It reads what saved results look like in practice: a UTF-8 byte-order mark, UTF-16 from a Windows PowerShell
redirect, CLI warning lines before the JSON (stderr merged into the file), text after it, and the result with
or without the CLI's `{"status": ..., "result": ...}` envelope. If a file has only totals,
look for `declared` in `--json`. Unknown counts are `null`. Save the full component list
with `sf project deploy report` before using `--changed-from`. Without a list that option
normally gives exit 2. An explicit zero total with no deployments or failures can give zero
counts and an empty scope for `check metadata`.

`check result` exits 0 when it reads the file, whatever the deploy outcome. It exits 2
for a missing or empty file, human-readable output, a CLI error without a deploy result
or unrelated JSON. It makes no org call.

## `torque check deployed`

Status: proven against a stubbed CLI and a mutation corpus. One live run on a Developer Edition org
(2026-11), then a re-run on 2026-11-14 of the current rules for the positive case and four negative cases
(a changed formula, a revoked grant, a permission set entry removed by a deploy, a grant in the org that
the file does not name); not yet run against a sandbox or a production org.

```
torque check deployed --target-org ALIAS (--changed-from RESULT.json | --source-dir DIR | --only Type:Name ...)
                      [--source-dir DIR] [--as-permission-set NAME ...] [--json]
```

After a deploy, read-only:

- **Same as submitted?** Retrieves the Created and Changed components of the result (or those named, or
  everything under `--source-dir`) with `sf project retrieve start --target-metadata-dir TMP --unzip` into a
  fresh private temporary folder, removed afterwards, and compares each with the submitted source. Types
  compared: custom objects, fields, validation rules, record types, flows, permission sets and groups, custom
  permissions, profiles, Lightning pages, layouts, custom metadata records, Apex classes and triggers. See
  [What the comparison establishes](#what-the-comparison-establishes).
- **Flows:** Torque checks activation with `torque advisory flow`'s two sources, Tooling
  `FlowDefinition` and standard `FlowDefinitionView`. Torque names the latest version
  as active only when the name matches regardless of case, the active and latest
  version IDs and numbers agree, and both sources confirm activation.
- **New and changed fields** that Torque checks for field-level security list permission sets
  and profiles granting read or edit (`FieldPermissions`), each `--as-permission-set` and
  any such field without grants. Required and master-detail fields are among those skipped.
- **Validation rules:** active or not (Tooling `ValidationRule`).

Every call goes through Torque's launcher with an argument list (`sf.cmd` on Windows), names `--target-org`,
and only retrieves or queries. It never calls `sf org display`. Exit 0 means everything this
command compares was read, whatever the comparison found. Exit 2 indicates unusable input, a
deploy that is not finished or no comparable scope.
When no read was attempted, JSON includes `read_attempted: false` and `org_reached: null`.
Exit 3 indicates that no successful read was confirmed after trying, or that something in the
change could not be read: a component the retrieve did not return, a flow's active version,
field access, a validation rule's state, or a component with no local file. The last line names
each one, the reason and what to do; in the JSON, `complete` is `false` and `gaps` lists them.
A difference, a component the org does not have and a type this command does not compare are
answers, so they do not change the exit. Check the retrieval errors.
Each CLI batch has its own temporary folder. Only a completed, successful response supplies
files for comparison, and only for the members requested in that batch. A partial report
can have successful reads and gaps. Check scope, errors and per-component results.
If Torque cannot remove the temporary folder, the report names its location.
This check cannot establish user access, permission assignments or business acceptance.

### What the comparison establishes

| Status | Establishes | Does not establish |
|---|---|---|
| `same` | everything the file specifies is in the org unchanged, and the org copy has nothing else except default values, the properties Salesforce is known to add on save, or, for a profile, access entries the file does not name | byte equality; that the component works; who can use it; a profile's entries about components outside the retrieve |
| `unexplained-additions` | everything the file specifies is in the org unchanged; the org copy also has top-level properties Torque cannot explain (listed: look at them) | whether those properties are harmless server defaults or someone's change |
| `different` | something submitted is missing or changed; or the org has content where a deploy replaces the definition; or the file revokes access the org still grants | which side is right |
| `partly-compared` | what could be compared is as submitted, but some access entries of a profile could not be (their components were not in the retrieve; the count is shown) | that those entries are in the org |
| `could-not-compare`, `not-in-org` | the pair could not be read, or the org reports no such component; for a flow whose latest version is not the active one, the retrieve's copy may be either version, so no verdict is given (what that copy showed is in the reason) | anything about its content |

The text summary counts `unexplained-additions` apart, never with `same`; so does `--json`
(`totals.unexplained-additions`, and per component `unexplained_additions`, `known_server_additions`,
`other_org_entries`).

Rules:

1. Replace by default. A deploy of a flow, field, rule, class, trigger, layout or page replaces its
   definition. In a flow, content only the org has is always a difference (a retained decision outcome
   means the latest version is not what was submitted). In other types, content only the org has inside an
   element the file has, or an extra member of a collection the file lists, is a difference; a top-level
   property the file does not have at all is `unexplained-additions` unless rule 2 explains it.
2. Known server additions, one table in `src/torque/checks/compare.py` (`SERVER_ADDITIONS`), each entry with
   the value and the retrieve it was seen in. Today: a custom object's action overrides of type Default,
   `compactLayoutAssignment` SYSTEM, the activity, bulk, feed, history, licensing, report, search, sharing and
   streaming switches, `externalSharingModel` Private, `deploymentStatus` Deployed, an empty `searchLayouts`
   and `visibility` Public, as the live run of 2026-11-14 returned them. A value not seen there is not
   explained.
3. Access entries. A permission set deploy replaces the set: an entry the file does not name is disabled
   (Metadata API 40.0 and later, and seen live on 2026-11-14: an entry deleted from the file and deployed was
   gone from the org). So in a permission set, an org entry that grants something and that the file does not
   name is `different` ("only in org: a permission set deploy replaces the set, so this entry was added after
   the deploy, or the file is not what was deployed"). A profile deploy changes only the entries the file
   names, so for a profile such entries are expected (counted, shown as information). An entry the file names with every
   flag false (or a tab set to None or Hidden) is a revoke: met when the org has no such entry or an all-false
   one; `different` ("source revokes it; the org still grants ...") when the org entry grants anything. This
   covers field, object, class, tab, record type, custom permission and user permission entries. A
   permission set retrieve returns all the set's entries, whatever else is in the request (API 40.0 and
   later; seen live on 2026-11-14 with the set alone in the request), so every entry of a permission set is
   compared. When the project's `sourceApiVersion` is below 40.0 the output says that entries only the org
   has may not be seen. The check requests the components named in a profile (a Task
   or Event field as the Activity field). It compares only entries whose components were
   in the same successful request as the profile. An entry split across requests or absent
   from the request contributes to the untested count. Otherwise matching profiles with
   such entries report `partly-compared`.
4. Code (classes, triggers) must match after normalizing line endings and trimming trailing
   whitespace. Include the `-meta.xml` file for status and API version. Without it, code alone
   can match an inactive trigger. The baseline uses the same text comparison for Apex and Lightning.
5. Order: the Metadata API writes top-level elements in its own order, so that order is not compared; the
   order of same-tag siblings below it (picklist values, decision outcomes) is.

Torque ignores a default leaf (false, 0 or empty) present on only one side, or an element
holding only such leaves. It also ignores trailing decimal zeros (`0` and `0.0`, `62` and
`62.0`, but `007` and `7` stay different). `stringValue` keeps literal text, even `0` or
`false`. Torque ignores case in API name keys and decodes record type picklist value
names. It trims XML values, so `" Approved "` and `"Approved"` compare equal. On a layout,
the order of sections and related lists counts.
An exception is a custom metadata value explicitly typed as a string. Torque keeps its
spaces and numeric spelling, distinguishes a null from an empty string and reports a
difference without printing either value.
For standard and custom objects in source format, name fields, record types and validation rules separately.

Read `compared_version` for each flow. An older active version gives `could-not-compare`.
If the IDs and numbers disagree or a version is missing from an otherwise successful
activation check, `latest_is_active` is unknown and the report explains the gap.
If version information is unavailable, even `same` describes only the retrieved copy.
When the latest is active or none is active, Torque compares the latest. The version-number
query uses the project's namespace (`NamespacePrefix = null` without one). The activation
lookups match by name alone. If several definitions share a name, check the version IDs
and namespace separately before relying on the result.

The mutation corpus (`tests/test_check_mutations.py`, 71 pairs, the same pairs through the baseline scope),
in short:

| Mutation | Flow | Object | Field | Rule | Permission set or profile | Class |
|---|---|---|---|---|---|---|
| removed in the file, the org keeps it | different | unexplained-additions | different (picklist value); unexplained-additions (property) | unexplained-additions | different when it was a grant the file now revokes | different |
| added in the org only | different | unexplained-additions; different inside an element | different | unexplained-additions | different for a permission set (it is replaced); same for a profile (other entries); different inside a named entry | different |
| a literal changed | different | different | different | different | different | different |
| whitespace inside a string | different | | different | different (formula) | | different |
| two outcomes or values reordered | different | same (top level) | different | same (top level) | same (top level) | |
| revoked in the file, the org keeps the grant | | | | | different | |
| revoked in the file, the org dropped it | | | | | same | |
| the server's defaults on a new object | | same | same | | | |
| an unknown property on an object | | unexplained-additions | | | | |
| line endings and trailing whitespace only | | | | | | same |

Layouts: a layout item or a section only the org has, and reordered sections, are `different`. A record type
picklist value only the org has is `different`. Numbers written `0` and `0.0`, and API names in another
case, are `same`.

What none of this establishes: a grant entry in a permission set is not a user's effective access
(assignments, groups, muting, license and sharing decide that: test as that user), and the comparison does
not show that the change does what the requirement asks.

## Build-only mode

In a build-only workspace the gate allows `torque check metadata` and `torque check result`, which read
local files only, when:

- the check is the whole command (nothing chained, piped, redirected or wrapped);
- it uses only its own options (no `--client`, `--initiative`, `--workspace` or org option, no option cut
  short, no `--`);
- every path is written out (no variable, glob or `~`) and stays out of `clients/`: each PATH (at least one named,
  such as `project/force-app`; the default, the current folder, is not accepted there), `--changed-from`,
  `--baseline`; none of them may be or hold a whole initiative folder;
- it runs from a folder outside `clients/`;
- for `check metadata`, the project folder around the paths (the nearest `sfdx-project.json` at or above the
  first PATH), which it reads when given files and where it runs Code Analyzer, does not hold `clients/`;
  with the analyzer on, that project folder holds every PATH (otherwise the analyzer runs in whatever folder
  the files share), and its `code-analyzer.yml` or `.yaml`, which the analyzer reads on its own, is readable
  YAML whose strings name no absolute path, `..`, `~` or variable and nothing that reaches `clients/`; with
  `--analyzer off` and folders as paths none of this is read (`torque-check.yml` is looked for from the first
  PATH up to the project folder, never below it);
- for `check metadata`, `TORQUE_WORKSPACE` is unset or names the workspace itself (the lessons it shows come
  from the engagement that variable selects).

Code Analyzer is started as `sf code-analyzer run --output-file TMP/code-analyzer.json --view detail
--workspace ROOT --rule-selector Recommended --rule-selector flow --target FILE ...` in ROOT, with no org
option. `torque check deployed` reaches an org and stays blocked; run it in full or connected mode, or
yourself. `--help` passes for every form.

## Connected mode

`check metadata` and `check result` are local work. `check deployed --target-org ORG` is a read of that org,
bound to the client's consent like every other read: it retrieves (a metadata read) and runs `sf data query`
on FieldPermissions, FlowDefinition, FlowDefinitionView and ValidationRule, which connected mode reads as
record reads, so the consent must cover record data for that org, as it would for those queries run on
their own. It never asks for a write approval. Its retrieve goes to a fresh temporary folder outside the
workspace, removed afterwards; a component it cannot read or compare is reported as such, never as the same.

What the three read on disk is checked as for `sf code-analyzer run`: a path, `--baseline`, `--changed-from`,
`--source-dir` (default: the current folder), the working folder, the Salesforce project folder and Code
Analyzer's folder (and its `code-analyzer.yml`) must not reach another client's folder or an initiative.
From the workspace root, name a path inside the bound client's folder.
