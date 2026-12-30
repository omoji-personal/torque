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
Use the registered name or the listed slug. If typing an accent selects a different
name, Torque stops. Copy the slug from the list to select the intended folder.

When adding either kind, Torque checks the resulting folder name on every system.
Windows reserves `con`, `prn`, `aux`, `nul`, `com1` through `com9` and `lpt1` through
`lpt9`. Use a longer name such as `Acme Plan`. Older registrations keep working on
systems that can store those names.

A client needs no org alias (`torque client add NAME --workspace PATH` without `--org`).
`torque client set-org --workspace PATH --client NAME --target-org ALIAS` sets or changes
it: the registration (`client.json`) keeps the earlier alias in `org_history`, and the
change is recorded as a session record, so `context` and `handoff` show it. An alias is a
name for an org, not the org: no org is called, and the consent record, which binds approved
aliases to org Ids for connected mode, is never changed by this command. If there is a
readable consent record, the output says whether it approves the new alias. When the alias
changes, Torque also lists readable changes that planned to use the old alias.
In connected mode the gate reads the command as an org write, so it needs the
owner's approval like any command that names an org with `--target-org`.

`torque client consent sign-off` and `torque client consent show` check the saved
agreement copy against its recorded hash and check the recording time. Both
list problems with `--json`. `torque doctor --workspace PATH --client NAME` also
reports a missing, changed or unreadable copy. The account running the check
needs read access to the private copy. These warnings leave connected access
unchanged. Inspect the original agreement before relying on the record.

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
| `--evidence FILE` (repeatable) | `evidence` | one reference and hash per distinct resolved path, in order |
| `--input FILE` or `-` | | JSON or YAML session fields, including `learned`, up to 1,000,000 characters. Use option names without `--` (`as-user` or `as_user`). Pass the workspace and client or initiative separately. Command-line values replace file values. |

Give each field once in the draft. Two spellings of one field count as a duplicate.
An explicit field can override a shared YAML default with the same spelling.
Keep the draft, evidence and any exported handoff out of other client and initiative
folders, including those in a second workspace.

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
One distinct evidence path is stored as an object, as in earlier versions. Two or more are stored
as an ordered list of such objects. Readers return `evidence_items` (location, recorded
SHA-256, integrity of each) and keep `evidence_integrity` and `evidence_location` (the
first file's; with several, the integrity is the first that does not match). Torque 2.0.0a21
and earlier read every record except one with several evidence files or the status
`accepted`: it skips that record and names it as unreadable, never silently.
Current readers also understand a single `check.kind` from an earlier build.
They display it in `check.kinds` and leave the original file alone.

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
scope or supply `--manifest package.xml`. Torque saves the observation and requested
scope, plus a private raw report when available. It distinguishes validation from
deployment. Metadata success never marks the business criteria passed.

From the workspace root, `torque change criterion add CHANGE_ID --workspace . --client sample --text TEXT`
adds a criterion with the next ID (`AC3` after `AC2`), even if the draft started with none.
`torque change criterion retire CHANGE_ID AC2 --workspace . --client sample --reason TEXT` retires one.
A retired criterion keeps its ID (never reused) and its earlier checks, is no longer counted
as open, and cannot be checked again. `torque session add ... --change CHANGE_ID` links a
session to a change in the same engagement. `change show` and `change handoff` list
linked records (`linked_sessions` in JSON). Sessions can also stand alone.

A failed check remains in history when a later check passes. The criterion table
shows the latest reported check and the evidence history retains both. If a later
check is damaged, Torque can show `unknown` in place of an earlier pass.
Decisions and next steps are append-only notes, so supersede stale instructions with a clear new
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
session records by default. `--limit N` sets the count and `--since DATE` filters by date.
`--all` removes the count limit but keeps `--since` if given. The output says how many
there are (`sessions_total`, `sessions_returned`, `sessions_truncated` and `more_command`
in JSON). The text prints at most 40,000 characters (`--max-chars N`, at least 2,000):
where things stand and lessons come first. The final line names cuts, including long
summaries and notes lists. Use `--all --json` for every session. JSON includes up to
65,536 characters per notes file unless you bound the notes with `--max-chars`. Even
with `--all`, changes show the latest five decisions, metadata observations and next
steps apiece. Use each `show_command` for its full history. A
corrected record is shown with the records that correct it; a correction of a record
outside the window is listed with that record's date, and older corrections are counted.

For session history, context and handoffs, a date such as `--since 2026-11-01`
starts at local midnight. A time without an offset is also local. To distinguish
the two occurrences of 1:30 a.m. when daylight saving time ends, include the
offset, as in `2026-11-01T01:30:00-04:00` or `2026-11-01T01:30:00-05:00`.
Use `Z` for UTC. The filter includes records at the specified instant.

Within an engagement's `context/` folder, Torque reads Markdown files in
case-sensitive filename order on every system. Both `.md` and `.MD` work.
A UTF-8 byte order mark at the start of a note takes no space in the text budget.

Use `change show --json` for the full change. A focused `change handoff` includes the
outcome, criteria, decisions, metadata observations, evidence and next actions.

`torque handoff` opens with the latest record, open items, criteria and corrections.
Lessons, notes, changes and session history follow. It includes the newest 20 records
and up to 24,000 characters of notes by default. Set the window with `--since DATE` or
`--limit N`. Here `--all` ignores `--since` and includes up to 65,536 characters per notes file.
`--change ID` filters changes and linked sessions even with `--all`. The heading names the change.
Leave off `--change` for the full journal. Engagement notes and lessons remain.

Review before sharing. Workspace evidence uses relative paths. External evidence can
show the author's full folder path. Markdown includes decisions and observations that
the `--format json` change summaries (`torque.handoff/1`) omit.

`--output FILE` writes the document. For `torque handoff`, use `--format json` for a JSON
file. With `--output`, `--json` reports where the file was saved. A repeat export replaces
an unchanged file through a temporary file and a rename and keeps the replaced text in
`FILE.bak`. The next export replaces that backup. If `FILE.bak` holds anything else, Torque
first saves it as `FILE.bak.1`, `FILE.bak.2` or the next free name.
A file edited since Torque wrote it, or that Torque did not write, is
kept. Torque writes `FILE.new` or stops if that exists too. `--force` replaces the original
and keeps `FILE.bak`. Even with `--force`, if Torque detects an edit during export,
it writes the new text to `FILE.new` or the next free numbered copy.
Finish editing first because a save between the last check and replacement can still be lost.
Torque records each main file's hash in the
engagement's `state/exports.json`. `change handoff --output` uses the same backup rules.
For that command `--json` also sets the file format. Exports for one engagement take
turns updating the file list. A damaged list stops the export. If saving the list
fails after the document was written, check the named file before retrying.
Review private references before sending a report to a client. Saving it does not send anything.

Session evidence is a reference to the original file, while `change check
--evidence` captures a private copy. Context and `torque handoff` recheck session evidence
in their window. `change handoff` checks the change's copies and lists session summaries.
For linked session evidence, use `torque handoff` with `--change ID`. Torque reports changed,
missing or unavailable files. A matching hash confirms only the bytes. The result remains user-reported.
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

When a Unix filename cannot be represented on Windows, the session stays
readable and the evidence is unavailable there. This includes a trailing dot
or space, a colon, and device names such as `con.txt`. Use the original
system to check the file.

History views name damaged records they skip. They look for `*.json` session and change event
files with a lower-case extension even on Windows, and for change folders named like change IDs.
Other stray files may go unmentioned.
With `--json`, check stderr for warnings from `session show`, `session list` and
`change list`. A skipped entry might have corrected the entry you are reading.
If a later check is unreadable, the summary shows `unknown` for the affected criterion
until there is a readable later check. Review the skipped record before relying on an old pass.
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

The main parser reports argument and input errors on stderr and exits 2. Argument
errors name the subcommand and print its usage (`usage: torque client add ...`).
For session records and handoffs, blank or conflicting values for options such as
`--workspace`, `--client`, `--input` or `--output` also stop the command.
With `--json`, these errors also produce a `torque.error/1` object on stdout.

Check the individual command before interpreting other nonzero exits. For example,
`check result` can report bad input on stderr alone. `change verify-deploy` exits 3
for a recorded result other than pass. A delegated refusal exits 3 and with `--json`
can report only on stdout. Exit 4 from `session add` means the record was saved but
at least one lesson was not. Retry just the lesson.

`deploy`, `data`, `org`, `recover`, `revert`, `advisory`, `qa`, `logs`, `browser`, `meeting`,
`lesson`, `probes` and `ai-regression` use their own package parsers.

An unknown client can give this error with `--json`.

```json
{"schema": "torque.error/1", "ok": false, "code": "unknown_client",
 "message": "no client \"acm\" in this workspace (...); clients: acme, beta. ...",
 "next_command": "torque client list --workspace ...", "exit_code": 2}
```

Codes include `usage` (with the subcommand's usage line), `not_a_workspace`, `folder_not_empty`,
`unknown_client`, `no_client_selected`, `outside_engagement`, `os_error`, `refused` (with
`reason_class`) and `invalid_input`. A folder inside a workspace is named as such, with the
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
