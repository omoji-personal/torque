# Requirements, observations and a useful handoff

Use a change record when work spans sessions or will be handed to someone else.
It is optional. Keep ordinary conversation and existing delivery tools; let the
assistant maintain the useful decisions and evidence during the work.

The following example creates local records only. Replace paths/client names with
an initialized private workspace. The shell variable stores the returned change
ID, avoiding a made-up ID in later commands.

```sh
change_id=$(torque change create --workspace ../torque-private --client sample   --title "Record contact preference"   --outcome "Service staff can find and use the requester's preferred contact method"   --criterion "An intended staff user can save Phone or Email"   --criterion "The value remains after reopening the record"   --criterion "A user without the intended access cannot edit the field"   --org sample-sandbox --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
torque change note "$change_id" --workspace ../torque-private --client sample   --kind decision --text "Keep the field optional; confirm the intended staff role during discovery"
torque change note "$change_id" --workspace ../torque-private --client sample   --kind next_step --text "Confirm page placement and run the intended-user acceptance cases"
torque change show "$change_id" --workspace ../torque-private --client sample
```

The first line is POSIX shell. In Windows PowerShell, capture the ID this way; the other
lines then run as written:

```powershell
$change_id = (torque change create --workspace ../torque-private --client sample --title "Record contact preference" --outcome "Service staff can find and use the requester's preferred contact method" --criterion "An intended staff user can save Phone or Email" --criterion "The value remains after reopening the record" --criterion "A user without the intended access cannot edit the field" --org sample-sandbox --json | ConvertFrom-Json).id
```

`change create` records a planned org without contacting it. There is no lockstep
state machine, approval token, automatic deployment or forced task completion.
The stable ID selects one change inside one client. `change list` discovers IDs.

## Clients and initiatives

For an internal initiative like "Acme Plan" (slug `acme-plan`), use
`torque initiative add NAME --workspace PATH`, then pass `--initiative SLUG` in place
of `--client` to `context`, `session`, `handoff` and every `change` command.
Initiatives never get client-only powers: `--org` on `change create`,
`change verify-deploy`, consent, approvals and connected mode are refused for them.
An archived initiative refuses new sessions, changes, notes and checks until
`torque initiative set-state NAME active --workspace PATH` reopens it.
`torque engagement list --workspace PATH` shows clients and initiatives together.

A client needs no org alias (`torque client add NAME --workspace PATH` without `--org`).
`torque client set-org --workspace PATH --client NAME --target-org ALIAS` sets or changes
it: the registration (`client.json`) keeps the earlier alias in `org_history`, and the
change is recorded as a session record, so `context` and `handoff` show it. An alias is a
name for an org, not the org: no org is called, and the consent record, which binds approved
aliases to org Ids for connected mode, is never changed by this command. The output names
what depended on the old alias: whether consent approves the new one (connected mode refuses
an unapproved alias until the owner records consent), and each change whose planned org is the
old alias. In connected mode the gate reads the command as an org write, so it needs the
owner's approval like any command that names an org with `--target-org`.

## Session records

Run `torque session add` from the workspace root. Use an existing evidence file.
Each command adds one record with the basis for your check.

```sh
torque session add --workspace . --client sample --status verified \
  --summary "Staff can save the preferred contact method" \
  --check rendered --as-user "staff user" --in-org sample-sandbox --not-covered "mobile layout" \
  --evidence clients/sample/artifacts/run-1.txt
```

| Option | Field | Meaning |
|---|---|---|
| `--check KIND` (repeatable) | `check.kinds` | `read-back` (what was sent, read back), `scripted` (a script or test), `rendered` (a page rendered and looked at), `live` (the real entry point used), `reviewed` |
| `--as-user TEXT` | `check.as_user` | as whom: admin, a named persona, a guest, an integration user; a role is enough |
| `--in-org ALIAS` | `check.org`, `check.org_type` | the org; the type (sandbox, developer, scratch, production) is added when the client's consent record names that alias. No org call |
| `--not-covered TEXT` | `check.not_covered` | what the check did not cover |
| `--accepted-by TEXT` | `accepted_by` | who, as you report, accepted the work; required with `--status accepted`; shown as "(reported)", never as Torque's confirmation |
| `--corrects SESSION_ID` | `corrects` | an earlier record of the same client or initiative that this one corrects |
| `--resolves SESSION_ID` | `resolves` | an earlier incomplete item of this client or initiative that the new record reports finished |
| `--evidence FILE` (repeatable) | `evidence` | each file referenced and hashed, in order |
| `--input FILE` or `-` | | the same fields as a JSON or YAML mapping (keys are the option names, `learned` included); an option on the command line wins over the file |

`--status verified` without all of `--check`, `--as-user`, `--in-org` and `--not-covered`
still saves and prints one hint naming each part still unstated (`hints` in `--json` output).
Context, session history and handoffs derive the same hint when reading older records.
For offline work with no org, use `--in-org n/a`. This skips the org type lookup. The
status `accepted` means a named other party said yes; Torque never sets it on its own.
`--corrects` refuses an ID that is not a readable record of the same engagement and names
no other record. Only an earlier record can be corrected: a link (written by hand) to the record itself or a later
one is named as a problem and not followed, so there is no cycle. The earlier record is never rewritten: `context`, `handoff` and
`session list` show it as corrected (`corrected_by` in JSON), derived when records are read.

Use `--resolves ID` for later completion. Choose `--corrects` or `--resolves` for one ID, not both.
The original file keeps its status. Readers derive `resolved_by` and drop that item from
open counts even outside the displayed window. Correcting the resolution reopens the item
unless another record resolves it. A new incomplete record stays open in its own right.
Earlier versions ignore resolution links and can still show the original item as open.

Schema note. Records keep `"schema": "torque.session/1"`, `status_basis: user_reported` and
`independently_verified: false`; every new field is optional and appears only when given.
One evidence file is stored as an object, exactly as earlier versions wrote it; two or more
as an ordered list of such objects. Readers return `evidence_items` (location, recorded
SHA-256, integrity of each) and keep `evidence_integrity` and `evidence_location` (the
first file's; with several, the integrity is the first that does not match). Torque 2.0.0a21
and earlier read every record except one with several evidence files or the status
`accepted`: it skips that record and names it as unreadable, never silently.

## Record what actually happened

Choose an active ID from `change show`. For `change check`, give `--criterion AC1`
using that ID, `--result` (`pass`, `fail`, `unknown` or `not_run`) and `--summary`
with who checked what and any limits. `--evidence FILE` saves a private copy with SHA-256.

A captured file preserves its bytes if the original later changes. Handoffs report
missing or changed copies. Hashes do not authenticate an author, verify the content
of a screenshot, or turn a manual assertion into an independent result. Records
remain editable local data, not signed attestations.

To observe one exact Salesforce metadata job, use:

```sh
torque change verify-deploy "$change_id" --workspace ../torque-private --client sample   --org sample-sandbox --job-id ACTUAL_JOB_ID   --component CustomField:ACTUAL_OBJECT.ACTUAL_FIELD
```

Replace the job and component with actual values from the operation; the command
is a live, read-only report, not a deploy. Repeat `--component` for the intended
scope or supply `--manifest package.xml`. It retains the technical observation,
requested scope and private raw report. A validation job is distinguished from a
deployment. Metadata success never marks the business criteria passed.

A change can grow. `torque change criterion add CHANGE_ID --text TEXT` adds a criterion
with the next ID (`AC3` after `AC2`), so a draft created without criteria can mature;
`torque change criterion retire CHANGE_ID AC2 --reason TEXT` retires one. IDs are stable:
a retired criterion keeps its ID (never reused) and its earlier checks, is no longer counted
as open, and cannot be checked again. `torque session add ... --change CHANGE_ID` links a
session to a change in the same engagement. `change show` and `change handoff` list
linked records (`linked_sessions` in JSON). Sessions can also stand alone.

A failed check remains in history when a later check passes. The criterion table
shows the latest reported check; the evidence history retains both. Decisions and
next steps are append-only notes, so supersede stale instructions with a clear new
note rather than assuming the software inferred that work was completed.

## Resume and hand over

```sh
torque context --workspace ../torque-private --client sample --json
torque change handoff "$change_id" --workspace ../torque-private --client sample
torque handoff --workspace ../torque-private --client sample
```

`torque context` starts with where things stand: the latest record with its basis, the
open records (marked `incomplete` without a correction or resolution), open acceptance criteria per change,
and corrections. Records marked `incomplete` that fall outside the window are counted in
one line with the command that shows them, so open work does not drop out of sight. Then
come the lessons, the notes and the changes, and the history last. It shows the 20 newest
session records (`--limit N`, `--since DATE`, `--all` for every one) and says how many
there are (`sessions_total`, `sessions_returned`, `sessions_truncated` and `more_command`
in JSON). The text prints at most 40,000 characters (`--max-chars N`, at least 2,000):
where things stand and lessons come first. The final line names cuts, including long
summaries and notes lists. Use `--all --json` for every session. JSON includes up to
65,536 characters per notes file unless you bound the notes with `--max-chars`. Even
with `--all`, changes show the latest five decisions, metadata observations and next
steps apiece. Use each `show_command` for its full history. A
corrected record is shown with the records that correct it; a correction of a record
outside the window is listed with that record's date, and older corrections are counted.

Use `change show --json` for the full change. A focused `change handoff` includes the
outcome, criteria, decisions, metadata observations, evidence and next actions.

`torque handoff` opens with the latest record, open items, criteria and corrections.
Lessons, notes, changes and session history follow. It includes the newest 20 records
and up to 24,000 characters of notes by default. Set the window with `--since DATE` or
`--limit N`. Use `--all` for the full journal and up to 65,536 characters per notes file.
`--change ID` filters changes and linked sessions. Engagement notes and lessons remain.

Review before sharing. Workspace evidence uses relative paths. External evidence can
show the author's full folder path. Markdown includes decisions and observations that
the `--format json` change summaries (`torque.handoff/1`) omit.

`--output FILE` writes the document. Run again with the same file, it replaces the file it
wrote last time (through a temporary file and a rename) and keeps the previous content as
`FILE.bak`. A file that was edited since Torque wrote it, or that Torque did not write, is
kept. Torque writes `FILE.new` or stops if that exists too. `--force` replaces the original
and keeps `FILE.bak`. Torque records each main file's hash in the
engagement's `state/exports.json`. `change handoff --output` works the same way. Review
private references before sending a report to a client; saving it does not send anything.

Session evidence is a reference to the original file, while `change check
--evidence` captures a private copy. Session resumption and handoffs recheck the
recorded hash and report changed, missing or unavailable files. An unchanged hash
establishes byte consistency only; the session's result remains user-reported.
These checks leave the original journal untouched. `torque doctor --workspace
PATH --client NAME` inspects all of that client's sessions and change records,
including older entries outside the recent context summary.

A reference to a file inside the workspace is also recorded relative to the workspace,
so it still resolves after the workspace moves or is copied to another machine, Windows
to macOS or Linux included, and handoffs show that relative path rather than the
author's folders. A file outside the workspace is recorded as an external reference
(`"scope": "external"`) and read only at its absolute path: if it is gone, it is missing,
even when a copy exists inside the workspace. A reference from an earlier version, which
could not say which it was, is looked for in the client's own folder when its absolute
path no longer opens.

History views skip and name damaged records, stray files and sync conflicts.
`change show` and `handoff --change` stop if the selected change itself is damaged.
Move unreadable files aside before rerunning doctor. Torque leaves their contents intact.

If a session evidence file becomes a symlink, the history can show it as unavailable.
A linked record, a record naming another engagement, evidence in another engagement,
or a path escaping its required folder can stop the read. Approvals and recovery
require readable change history. For a missing workspace, client, initiative or
change, Torque prints the command to list or create it.

Local JSON files live under `clients/CLIENT/changes/CHANGE_ID/` (or
`initiatives/SLUG/changes/CHANGE_ID/`). Each event is
published atomically as a separate private file, preserving concurrent writers.
This is local continuity, not a multi-user server or distributed transaction
system. Symlink escapes and evidence references across clients or initiatives are
refused. Initiative lifecycle updates serialize the complete read, history append and
replacement, so concurrent updates retain both entries.

## Errors

Torque's own commands (everything except the packages reached through `deploy`, `data`,
`org`, `recover`, `advisory`, `qa`, `logs`, `browser`, `meeting`, `lesson`, `probes`, which
keep their own parsers) report a failure on stderr as `torque: MESSAGE` and exit non-zero:
2 for an argument or input error, 3 for a refusal, 4 when `session add` saved the record but
not a lesson. An argument error names the subcommand and prints its usage
(`usage: torque client add ...`), not the top-level list.

With `--json`, the same failure is also one JSON object on stdout:

```json
{"schema": "torque.error/1", "ok": false, "code": "unknown_client",
 "message": "no client \"acm\" in this workspace (...); clients: acme, beta. ...",
 "next_command": "torque client list --workspace ...", "exit_code": 2}
```

`code` is one of `usage` (with `usage`, the subcommand's usage line), `not_a_workspace`,
`unknown_client`, `no_client_selected`, `outside_engagement`, `os_error`, `refused` (with
`reason_class`) or `invalid_input`. A folder inside a workspace is named as such, with the
nearest workspace (`this folder is not a Torque workspace ...; the nearest one is PATH`). An
unknown client lists the workspace's own client slugs in full mode; in build-only and
connected mode, where a session works for one client, it names none and gives the
`client list` command. An operating-system error is said in words with its path; on Windows
a path past the 260-character limit says so.

## Maintenance

Creating `.torque/maintenance` refuses new core record/configuration writes and new
package commands dispatched through `torque`, except help. Direct revert wrappers check
the flag before their approval and dry-run shortcuts, in full, build-only and connected
workspaces. Removing the flag resumes admission. Core reads, context, handoffs and the
workflow updater remain available; package dispatch is conservatively paused even for
commands that may only read.

The flag is an admission check, not cancellation or a lock on every package storage API.
Other direct package entry points and arbitrary file writes are outside this coverage.
Operations already past a check may finish and write package snapshots, results and
cleanup outcomes. Wait for them to finish before changing workspace files. A connected
post-tool change-record append can be refused while maintenance is active; retain its
reported error and package outcomes, then reconcile the change record after maintenance.
Do not treat a missing execution record as proof that no org operation occurred.
