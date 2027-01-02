# Changelog

## 2.0.0a31 - a check that did not fully run no longer ends as success, 2027-01-01 (not published to a package index)

A small version for one kind of fault: `torque check metadata` and `torque check deployed` could end with exit 0
although a part of the check had not run. Nothing else changes. If a script of yours takes every exit but 0 for a
failure, it can stop now where it went on before.

- **Code Analyzer without Java or Python.** When one of its engines could not start, 2.0.0a30 threw away what the other
  engines had found, could say "No findings in scope" and ended with 0. Without Java 11 that concerned pmd, cpd and sfge,
  without Python the flow engine. Now the findings stay, the report names each engine with the reason, and the exit is 3.
  Install what is missing, or switch the engines off in `code-analyzer.yml`. An installed analyzer that breaks off or
  writes no usable report also ended with 0 and now gives 3. The report names the engines that ran.
- **Code Analyzer stays optional.** When it is not installed the exit is as before, and the last line says that only
  Torque's own rules ran. `--analyzer required` gives exit 3, `--analyzer off` leaves it out on purpose.
- **`check metadata` ends with 3** also when a file in scope or its original in the `--baseline` cannot be read, when a
  component named with `--only` or in the deploy result has no file, and when there is no metadata under the path.
  With a broken original a lost grant went unnoticed before.
- **`check deployed` ends with 3** when the org answered but something in the change could not be read: a component the
  retrieve did not return, a flow's active version, field access, a validation rule's state, or a component with no
  local file. Differences and components the org does not have are answers and do not change the exit.
- **Unusable input, exit 2:** for both checks the report of a deploy that is not finished, for `check metadata` a
  `--baseline` folder without any metadata.
- **The report says what is missing.** The last line names each gap, the reason and what to do. The JSON has `complete`
  and `gaps`. When nothing was in the change the report says "Nothing was checked" instead of "No findings".
- **Known, repaired in the next version:** `torque logs` can give 100/100 for a log that was cut off, and reads at most
  ten logs even with a higher `--limit`, without saying so. The browser test `smoke_login` can pass on an error page, or
  when the user of the page could not be confirmed. Look at the page and the log yourself until then.

## 2.0.0a30 - backups, partial undo and checks before and after a deploy, 2026-12-31 (not published to a package index)

- **Deploys.** With `--metadata`, production deploys stop (exit 10) if the backup reports a problem, omits a
  named component or lists it as both present and absent. A confirmed absence is fine. In a sandbox Torque can
  warn, deploy and return 11 on success. When copying source, it refuses links and files that would collide.
  Backups match types regardless of case and read URL-encoded names. Quick deploy warns if it lacks the component list.
- **New components.** In 2.0.0a29 a new component alone could cause exit 30 after a successful deploy. With
  complete checks before and after, `torque deploy --metadata` now returns 0. A failed read afterwards gives 30.
- **Which components.** Undo now also knows list views, compact layouts, web links and custom permissions. For a kind
  it does not know, such as a report, the deploy works but ends with 30, and Torque says that there is no undo.
  [Package migration](docs/package-migration.md#recovery-and-local-state-safety) lists the kinds.
  Undo leaves alone what the deploy did not send. If the deploy report does not say, or if the deploy sent
  something undo does not cover, such as a new label in the label file, undo names it and returns 21.
- **Undo after deploying new and existing components together.** With complete records before and after,
  undo restores the old versions, names the new components it leaves in Salesforce and returns 21 on success.
  A later edit to either group stops undo (exit 50). `--force` can overwrite edits to existing components,
  but a missing or unreadable component still stops this restore. Mixed deploys made with 2.0.0a29 need
  manual recovery from `metadata-before/`. If all components were new, there is nothing to restore (exit 51).
- **Record backups.** If Torque cannot verify an old value, it stops updates and upserts in production and
  single upserts in any org (exit 10). In a bulk upsert, two possible keys differing only in case make the
  backup incomplete unless one matches exactly. Sandbox updates and bulk upserts can proceed with a warning.
  Even in a sandbox, deletes need more than IDs in the backup. Bulk delete must know which fields are hidden.
  Unsupported `--operation-type` values and repeated JSON keys in a single upsert now give exit 2.
- **Record undo.** If Torque sees a later edit to a record it created or cannot tell, it names the record and
  stops (exit 50). `--force` can delete later edits but needs two matching reads. Conflicting IDs or update fields
  can stop undo (exit 51). Undo Tooling API deletes by hand. An interrupted restore can give exit 30.
- **Imports.** Bulk loads reject empty files, blank or repeated headers and rows of the wrong length (exit 10
  for bulk import). Torque warns if it skips literal `#N/A` text in `replay.csv`. Restore it from `before.json`.
  Tree imports use saved copies, stop for missing files (exit 10) and check the ID count, including children.
- **Check the org before retrying.** Exit 30 can mean a file error or an unclear reply to a record change,
  permission set or license assignment, package change or Apex run. A write can also succeed with exit 30 if
  an upsert reply omits whether it created a record or a bulk import or upsert lacks verifiable result IDs.
- **Jobs.** `torque revert deploy-abort` returns 0 for confirmed cancellation and 20 if the deploy already succeeded.
  A wrong job ID or conflicting counts can give 30. A bulk load, update or delete that processes only some rows can
  give 21 even with no reported failures. Polling retains damaged entries and warns. `recover show` flags
  unreadable snapshots (exit 1 if none are readable). `recover discard` refuses duplicate IDs and busy orgs (exit 1).
- **Approvals.** An approval counts as used as soon as its command has claimed it, also when the log cannot be written
  afterwards. You then need a new one. A folder that holds other clients can no longer be approved as the files of a
  command. One damaged line in the log no longer blocks later approvals. An approval appears once in the log. Lists show
  the good records and name the bad files.
- **Consent.** `torque client consent suspend` works while another account holds the lock.
- **Connected mode** knows `sf` and `torque` by their own names. Started from another folder, also from
  `node_modules`, or after a variable that can choose the program, they are asked about, and a write to an org is
  refused even with an approval. Call them by name, with nothing before them. A web request whose Salesforce address
  stands in a variable is asked about like one that writes it out. Search tools and tool servers stay out of the
  folders in which the Salesforce CLI keeps its logins, as commands did already.
- **Start of a connected session.** `torque launch` also refuses a hook entry that the AI program would not run or not
  wait for. The setup command `torque approval permissions --write --with-hooks` repairs it.
- **Build-only mode** stays out of the Salesforce CLI's stored logins, and reads more spellings of what it already
  stops. It no longer stops a script that asks another web address and mentions an org only in a longer text that it
  prints, keeps as a note or writes to a file.
- **Browser.** `torque browser login --storage-state` checks the session marker and any saved checksum before
  replacing a file (exit 2 on mismatch). Incomplete session data gives exit 9. If the page username differs from
  the alias's username, the test stops in every mode. A picture check marked as blocked in production counts as
  skipped. Suites reject reused run folders, shared report paths and conflicting org IDs in test-user files.
- **QA.** Change type IDs can use any letter case. An unknown `--change-type` or a repeated field in the QA
  rules stops the run (exit 2). Give one whole browser flow name. QA checks the steps, user, org and profile.
  Prompt checks reject conflicting settings and multiple JSON answers. Replay needs valid model IDs and a positive
  timeout. `torque probes` finds `.CLS` too and rejects name clashes with other drafts or known production classes.
- **Logs and checks.** `torque logs` exits 2 if you give both a file and an org, a parser fails or even one log
  has no events. Torque's Code Analyzer tool keeps existing reports (exit 2). A deploy report can now pass with
  a null test result if both test counts are zero. Bad rows, conflicting baselines or invalid settings can stop
  checks. Reports flag empty Apex files, hide differing custom metadata values and keep the case of tab names.
- **Flows and access.** Flow names can differ in case. An optional change condition can trigger a warning about
  repeated runs. Conflicting versions or incomplete access results can give an unknown answer. A permission set
  marked Failed no longer counts as a grant. A field on another object makes `advisory receipt --strict` exit 3.
- **Doctor and the start check** name a hook that is damaged, that Claude Code would not wait for, or that a start
  option leaves out, each by its own reason.
  `torque doctor` without `--workspace`, started inside a workspace, now says that it did not check that workspace
  and prints the command that does.
- **Records.** Blank or conflicting options and repeated session fields can give exit 2. Other clients' files can
  stop sessions, masking or meetings. Session and change events need lower-case `.json`. A damaged later check can
  turn a pass into `unknown`. Torque reads older single-check records, `.MD` notes and more files with a UTF-8 mark.
- **Files.** Exports and handoffs replace their own unchanged backup and number other copies. Torque writes a
  separate file if it sees an edit. A last-second save can still be lost. The demo appears only when ready.
  Overlay upgrades stop for conflicting edits to both copies. Rollback rejects links and repeated or unrelated paths.
- **Windows and Linux.** Torque refuses reserved names for new clients and initiatives and handles more long
  paths and folder links. It retries some saves on Windows and prints more reports on older consoles. On Unix,
  new workspace folders block group writes. More backup and polling files are readable only by their owner.
- **Lessons and Apex.** Use UTF-8 for lesson text on standard input and for the file `torque revert apex run`
  copies and submits. The MCP capture tool reads UTF-8 JSON and returns 1 for partial capture. Torque refuses
  oversized lesson files, duplicate keys and private replacements for shared lessons. Edits can stop promotion.
- **Meetings.** Torque checks previous output before sampling. Bad sampling settings give exit 2. A missing or
  unreadable transcript or an end time earlier than its start can stop the run (exit 1).
- **Masking.** Restore keeps prefixes and separates neighbouring placeholders. New lists treat extra digits as
  part of the number. Recognised record IDs that differ only in case stay distinct even inside a web address.
  Repeated first and last names are masked even when the text stores accents separately from the letters.

## 2.0.0a29 - repairs from a review of the whole code: backups, undo, upgrades, reports, 2026-12-28 (not published to a package index)

This version adds no new command. Torque's code, tests and guides were read from beginning to end by AI reviewers. Their
notes were tested one by one, and most of what was wrong is repaired here. Two faults are left open;
[the record of this version](docs/validation-alpha29.md#remaining-acceptance) names them. We know of no case where one
of these faults did harm in a client's org.

- **Backups and undo.** A bulk load or delete now uses one and the same copy of your file for the backup and for the
  load, also when you save the original while the job runs. Torque now notices more backups that are incomplete, which
  it took for complete before. It then stops a bulk delete in every org. In a production org it also stops a bulk
  update, an upsert and a deploy with `--metadata`; in a sandbox it warns, and a bulk update, a bulk upsert and such a
  deploy go on. A deploy that names a folder or a manifest still saves no earlier state. Undo checks the saved files
  first, names fields that are missing, and looks whether a restored record is really back. Its preview prints every
  step for undoing the undo.
- **After an interruption.** When creating, changing or deleting a record stops halfway, also because you pressed
  Ctrl+C, Torque tells you to look in the org before you try again. An upsert warns when it changed a record that has no
  matching backup. Two windows can no longer take over the same abandoned lock on an org. Package changes that are still
  running are reported as running, with exit code 22, and an answer Torque cannot read no longer counts as success.
- **Upgrades of a workspace.** Going back to an earlier state keeps your copies when one of them is damaged, when the
  order of the upgrades is not certain, or when another upgrade is still running. A preview and `--diff` refuse options
  they would otherwise ignore. A handoff or export made twice no longer writes over a draft you edited.
- **Checks before and after a deploy.** `torque check metadata` now lists the powerful rights that a change adds to a
  profile before those the profile already had, in one message. `torque check deployed` sees a missing page layout
  assignment, a different Flow version, and a changed text value in a Flow that looks like a number; it took some of
  these for equal. `torque check result` and `torque check deployed` read the report that `torque deploy` saves.
- **Browser checks** wait until the record form is visible, tell a missing field from an empty one, and keep to the
  chosen org until they have cleaned up. `torque guarded test-records remove` has a new option, `--target-org`, for a
  record ID that exists in two orgs, as after a sandbox copy. It takes the alias or the org ID.
- **Masking** keeps the difference between record IDs that differ only in upper and lower case, also when a model takes
  them for something else, as long as the ID stands by itself and not inside a longer address. It no longer replaces
  every "the" because of one wrong guess, and covers a listed word also when the words around it look like a label.
  Restoring no longer takes the placeholder of an IP address for that of a street address.
- **Reports** more often tell a missing result from zero. `torque advisory receipt --strict` can now pass with
  statements a person made: it counts them as settled and names each one. When the pictures of a screen recording cannot
  be compared, the meeting tool goes on, warns, and says how many it could not compare. Without any usable picture it
  stops.
- **Build-only mode** knows more programs under their other names, and reads more of what a line of code does by
  itself: a request to a Salesforce address, a sign-in to an org, a walk through a whole folder, the deletion of the
  whole workspace. It also stops opening a page of an org in your browser. A program under another name now gets the
  answer its plain name gets, so some lines pass that were stopped only because the name was unknown. Two harmless
  kinds of line that it stopped now pass as well: a `case` with a pattern for everything else, and an HTTPie request
  with the method PATCH, which is now decided like a POST. The guide says
  [what it still cannot see](docs/ai-access.md#what-it-cannot-stop).
- **Connected mode** follows build-only mode in this. A PATCH with HTTPie is decided like a POST there too, so it can
  send a file of the session's own client without a question. A program it now knows under another spelling is decided
  like the plain name, so reading from the client's own approved org, or a check-only deploy to it, may need no
  question there either. Apart from that and those two kinds of line it lets nothing pass that 2.0.0a28 stopped or
  asked about.
- **Connected mode now refuses to start without a working safety check. This can stop a start that worked before.**
  `torque launch` first runs the hook of the AI program it starts, Claude Code or Antigravity, on two made-up calls.
  When the hook is missing, does not cover every call or does not answer as it should, nothing starts and the message
  says how to repair it. An option that turns Claude Code's hooks off, such as `--bare`, stops the start too, and the
  message says what to leave out. Build-only mode and work without a connection start as before. `torque approval
  permissions --write --with-hooks` now writes the hook of both programs.
- **Antigravity: a correction.** Our guides said that a hook that crashes blocks the call. That was true for the first
  versions we saw; later ones run the call. Torque's hook there now answers "deny" itself when it cannot start.
  `torque workspace upgrade` renews the entry in a workspace you already have. Every call a working hook let through
  before still passes.
- The guide for a separate approver account now lists every file to lock, Antigravity's hook file among them.
- A consent record or a hook file that was damaged by hand is now reported as damaged. `torque client consent show` and
  `torque doctor` ended with an error message from Python. A stored consent does not count as usable when its date does
  not exist, such as 30 February, when an org in it is blank or contradicts another, or when it names no kind of data.
  `torque client consent show` says what is wrong; record the consent again.
- Lessons keep more of your quoted keys and examples as you wrote them, and are found again for a command with quoted or
  attached paths. Torque says so when it saved a change but could not log the feedback.
- The guides now match the commands. Among others corrected: handoffs, approvals, checks, recovery, masking, browser
  sign-in, and what the hook does in each mode.

## 2.0.0a28 - build-only mode reads a command to the end or stops it, 2026-12-26 (not published to a package index)

- **If you use build-only or connected mode, update.** In every published version up to 2.0.0a27, the check of
  build-only mode could miss an org command, a change or a deletion included, when it was handed to another program as
  text or its options were written in an unusual way. Torque then said nothing. The command ran if your AI program
  allowed it and the Salesforce CLI on that computer was signed in to the org. We found this in our own review and
  know of no case where it happened. Connected mode refused these org changes or asked first, with the few exceptions
  named below.
- **Connected mode asks about one more thing.** A web request that can change data (`curl`, `wget`, HTTPie) now gets a
  question when the command does not show the address it goes to, for example because it is in a variable. Until now it
  ran without one, and could change an org if the session held an access token. The
  [guide](docs/ai-access.md#what-it-cannot-stop) says what the gate still cannot see. A token in the session's
  environment is the real key: start the session without one.
- **Check which version your workspace runs.** The workspace's hook names the Python it runs with, so a new version
  installed in another place does not change it. `torque doctor --workspace PATH` and `torque workspace upgrade` now say
  when the hook still runs another version, and `torque workspace upgrade PATH --move-hook` points it at the one you are using
  ([guide](docs/workspace-upgrades.md#when-the-gate-still-runs-an-older-torque)).
- Build-only mode now reads a command handed over as text as the command it is, for every shell, for programs it does
  not know, in code given to an interpreter and in a line for `crontab`. An option counts the same however it is
  written. This also closes ways to read or write `clients/` and Torque's own files that the check missed.
- What it cannot read completely, it stops: a program whose name is only known when the line runs, a download sent
  into a shell, a deletion or a move with an unknown target, a web request that can change data at an address the
  command does not show. Deleting or moving the whole workspace is stopped too. The guide shows
  [how to write such a line](docs/ai-access.md#when-a-harmless-command-is-stopped).
- It also stops CumulusCI and other command-line tools that reach an org on their own, and a web request with `curl`
  and similar programs to a Salesforce address.
- Ordinary work passes as before, and some of it that was stopped by mistake now passes: long commands, commit
  messages and searches that mention an org command, and cleaning up named folders under `project/`.
- Connected mode refuses two more kinds of command that it let through without a question until now: a deploy that only
  looked like a trial run, and a REST call that only looked like a read.
- Build-only mode is still a best-effort check, not a sandbox ([what it cannot stop](docs/ai-access.md#what-it-cannot-stop)).
  It reads the command that starts a file, not the file. The safest place for it is an account that holds no sign-in
  to a client's org.

## 2.0.0a27 - what to do when the line drops during a deploy, fewer stops on a busy computer, a corrected comparison page, 2026-12-25 (not published to a package index)

- When the line drops while `torque deploy` waits, the warning now names the job and the command that asks the org
  about it (`torque revert post-deploy poll`), and says not to deploy again to find out. This happened in a real
  org on 24 December 2026: the deploy had gone through, and that command recorded it.
- Undo and the commands that change something wait up to 60 seconds for each answer that confirms the org, not 10. On a
  busy computer they stopped, with nothing changed, although the org was there.
- When the Salesforce CLI gives no usable answer about the org, undo and the commands that change something say so,
  say that nothing was changed, and that the same line can be run again. It read like a wrong alias or a lost sign-in.
  Resuming or cancelling a deploy says instead that the earlier deploy may still be running.
- `torque recover preview` names `torque recover run`, the command the guides use, where it still said
  `jsc revert exec`, and reminds you of `--workspace` and `--client`.
- The [comparison page](docs/competitive-landscape.md) was read against every maker's own pages again. Gearset, Copado,
  Elements.cloud and Salto now work with your own coding assistant, and three tools for the same kind of work as
  Torque are new on it: SF Compound Engineering, mtdt and sf-preflight.
- Corrected on that page: Salesforce's rule that AI agents register depends on when a customer buys or renews. The text
  in 2.0.0a26 gave 8 March 2027 without saying which customers that date applies to. The page also says now that
  Salesforce's plugin stops raw data writes in Claude Code only, says more exactly what Torque's own check and undo
  cover, and is fairer to Gearset, SF Compound Engineering, mtdt and sf-preflight.
- The [test record](docs/validation.md) has the first run of undo and of the checks after a deploy in a real org.

## 2.0.0a26 - an easier start, one-line install, a copy without personal details, an upgrade without a merge, 2026-12-24 (not published to a package index)

- `torque check metadata` ends with one line that says what to look at first and that nothing was deployed; its
  permission set finding now says what deploying the file *would* remove. Installing from source no longer prints
  hundreds of lines of packaging warnings; the installed files are the same.
- The first ten minutes, walked by an AI assistant in the role of someone new: the [first-run guide](docs/first-run.md)
  now starts with uv, which brings its own Python, and shows one box at a time with what you should see. `torque demo` prints the next
  two lines to type, and its `START-HERE.md` uses the command that started it, `torque` or `python -m torque`.
- The optional screenshot check and prompt replay now try `gemini-4-hydrogen` then `gemini-4-neon` and explain how to trust the folder if Gemini refuses it.
- New and optional: `torque mask copy` writes a copy of a text with names, numbers and other personal details
  replaced, on your own computer, and `torque mask restore` puts them back into an answer. Two free language
  models find the details; without them it writes nothing. The screen shows only counts, and every run says that
  a person has to read the copy before an AI does. Nobody else gets a new package or a download
  ([guide](docs/masking.md)).
- New and optional, `torque workspace upgrade W --overlay [--dry-run]`: an upgrade without the per-file merge, beside the usual one, which stays. Shipped files are build output, kept pristine in `.torque/build/`; an unmodified one is replaced; an edited one is copied to `overlay/` (one report line) and applied back at its host path, so a local rule keeps its effect on every host. A file Torque no longer ships is removed when unchanged and kept in the overlay when edited; an edited Torque block in `AGENTS.md` is kept and copied to `overlay/floor/`. Every run saves the previous bytes of what it writes; `--overlay-rollback` restores them and removes what the run created. Hooks are reported, not written. See `docs/workspace-upgrades.md#upgrade-without-a-merge-optional`.
- Install in one line: `pipx install` or `uv tool install` with the address of the released wheel, first in the
  README, the first-run guide and the installation page. The demo can also be tried with `uvx`, without
  installing. CI installs its own wheel with pipx on every system and runs the demo from it.
- `torque logs`, `torque probes` and the browser test report now end with the same closing line as the metadata and
  deploy checks: how many items there were, how many were looked at, and the names of the rest with the reason.
  `logs` names each log it could not fetch or judge (with `--json` under `coverage`). `probes` names test classes,
  classes in subfolders and public methods that got no draft; the last two were left out without a word.
- The [comparison page](docs/competitive-landscape.md) says what Torque adds to Salesforce's own free skills and
  plugin, and names Salesforce's rule that AI agents register (customers have until 8 March 2027).
- More tests for what could have broken unnoticed: owner-only rights on new client and initiative folders,
  wrong values in an initiative's records, what a check names as outside its scope, and the folder and
  messages of Salesforce Code Analyzer.

## 2.0.0a25 - undo that checks itself, access checks that miss less, shorter instructions, a first review to try, 2026-12-22 (not published to a package index)

- The [first-run guide](docs/first-run.md) covers Mac and Windows setup from
  a source ZIP and a practice handoff with Codex, Claude Code or Antigravity.
- `torque demo` now includes three synthetic permission sets in `training/`.
  Check a proposal and a revision against the same baseline. The new files
  stay outside the sample project and leave all live acceptance tests open.
  The installed-wheel smoke test exercises both comparisons and the handoff.
- Fix: `/prep-changeset` said that an entry left out of a permission set file keeps its access. It is removed.
  To remove one grant, set its flags to false in the full retrieved file.
- Fix: `torque check metadata` and `torque check deployed` did not see four kinds of access: custom metadata
  types, custom settings, external credential principals and external data sources. A permission set deploy
  that removed one passed without a word. They are now compared like field and object access. For a kind of
  access Salesforce adds later, `check metadata` reports the loss and `check deployed` shows it as an
  unexplained addition.
- Fix: undoing a record update could write wrong values and report success. A value with a double quote (`6"
  pipe`) lost it or swallowed the next field, a no-break space split the value, and the text `true` or JSON
  text changed type. Such values are now quoted, checked against how the Salesforce CLI reads them, and left
  for a manual restore when it cannot take them; the preview and the refusal name those fields. After the undo
  the record is read again: if a field does not hold its old value, or was blank before and still holds the new
  one, the command says which one and ends with exit 21.
- Fix: a metadata undo stopped with a source conflict on every org that tracks source changes (most sandboxes
  and scratch orgs), because the change being undone counts as the conflict. The undo now passes
  `--ignore-conflicts`; its own check for later changes by someone else still runs first and still stops it.
  `revert preview` now shows the `revert exec` command, which runs that check, before the line it starts.
- Fix: browser tests as another user failed on orgs with "Force relogin after Login-As-User", where Logout As
  ends the admin session too. Torque now signs its own browser in once more, only after a completed Logout
  As and only for the same org, and still has to see the original user. An attached browser is never signed
  in again.
- Security fix: `torque revert post-deploy poll` now builds its status command itself, from the job ID and the org.
  In connected mode it names its org with the new `--target-org`, needs the consent for record data, and touches
  only that org's jobs; `daemon` is for the consultant.
- Security fix: an approval in connected mode now covers every file an approved write sends, also those that
  `sfdx-project.json` names; a change to one of them after the review needs a new approval. What a request
  covers and what it refuses is in [connected mode](docs/connected-approval.md). `--files a.json,b.json` can now
  be approved, and a list with spaces, a type in lower case (`-m customlabel:Name`) and a `.forceignore` above
  the project are read as the Salesforce CLI reads them.
- Fix, gate: build-only and connected mode no longer refuse everyday commands because of one word in them, such as
  `git commit -m patch`, `npm install tar`, `mkdir project/tree` or `gh api -X PATCH`, and an approved
  `sf api request rest --method PATCH` can run. The rules for such programs apply where the word is the program
  that runs. A program found at run time, such as `$(which sf) org display`, is now refused in build-only mode.
- Fix, gate: connected mode refuses a delegated command with a `--` before its words (`torque revert -- ...`).
- Undoing a record update now reads the record first. If a field it would write back was changed after the
  update, the undo stops (exit 50) and names the field; `--force` overwrites the newer value. An undo of a
  snapshot marked failed or abandoned is refused unless forced. The preview shows both, and names a field that
  was blank before and stays filled. An update whose answer was lost is no longer marked failed when the record
  shows it may have been written.
- Fix, undo: a snapshot is found by its org, also after the org's alias was changed; `revert show`, `preview`
  and `exec` said there was none.
- Fix, logs: a file without debug-log events, and an org log without any, gets no score and exit 2 instead of
  100/100. A log Salesforce cut at its size limit is named as cut off (QA then asks for a manual check
  instead of a pass), the query row and DML row limits count, and a log saved by Windows PowerShell is read.
- Fix, context and handoff: a notes file that is not UTF-8 is named and skipped. One such file stopped both
  commands for every client.
- Fix, connected launch: changing the computer's time zone no longer ends a running session's tie to its
  client. A session started before this version has to be launched again after the upgrade.
- Security fix, gate: the protection of a client's consent, approval and control records in `full` mode now also
  covers file-writing connectors (MCP servers), and on Linux too it matches names in any letter case. Reads and
  ordinary files stay open.
- Fix: `torque check deployed` compares the status and API version in the settings file next to an Apex class
  or trigger. A trigger that is Inactive in the org was reported as "same".
- Fix: `torque check metadata` on a folder, on files or with `--baseline` names the component types it has no
  rules for, as it already did for a deploy result; a `torque qa` run names the optional checks it did not
  run, after its verdict.
- Fix: `torque lesson review` lists the lessons shipped with Torque that are past their review date. All 50
  fell due on 14 February 2027 and no command said so; their dates are now spread over seven weeks, by
  subject.
- Fix, gate: a check that runs out of time always ends in a block.
- `torque check result` reads more results correctly and says more precisely what to do next. It asks for the full job report when a result is missing, contradictory or gives failure counts without details. A failure whose only stated reason is test coverage says to raise the coverage, and a canceled job says to find out why and run it again. A successful deploy with a deletion manifest (`destructiveChanges.xml`, or its Pre and Post forms) counts as successful. The declared totals are compared with the server's own component list.
- `torque check result --counts-only` prints a JSON assessment and counts without IDs, paths, names or error text. It also runs in build-only mode.
- `torque check metadata` and `check deployed` with `--changed-from` refuse a result file that holds more than one job, disagrees about a deletion, or has an empty component list without a consistent zero total.
- `torque workflows show --host claude|codex|agy` prints a recipe for that assistant's workspace layout. `TORQUE_WORKFLOW_HOST` sets the choice for a session; empty means not set, and an unknown value stops only `workflows show`. Connected launch and hook identity are unchanged.
- `torque session add --resolves ID` records that an incomplete item was finished later, separately from a correction. Handoffs flag missing verification details. Offline checks can use `--in-org n/a`.
- Two sessions that add criteria to the same change at the same moment no longer get the same number.
- `TORQUE_EXTERNAL_AI=off` turns off the optional Gemini calls for replay, browser vision and meeting analysis. QA then asks for a manual review before it looks for screenshots or prompts. `ai-regression check-output SPEC RESPONSE` checks a saved JSON response from any model locally. Meeting metadata reports how many frames the model actually analyzed.
- Browser vision removes its temporary copy of a screenshot after every run, also when the model call fails, and copies left by earlier versions expire after an hour. The model provider's own error text is no longer shown.
- Windows: browser QA shortens long artifact folder names, keeps their hashes and finds its own evidence in them. The offline test runner uses the Git for Windows shell that preserves its isolated tool path.
- Commands with many path words spend less time on repeated filesystem lookups in the gate. Each word still gets a fresh check.
- Fix: `torque check deployed` reads each batch of 100 components into its own folder and compares an access
  entry only with components of the same request. Before, a profile with more than 100 items in the change
  could read "same" although the org still granted access the change removes, and fields of one object could
  go missing between batches.
- `torque check deployed` lists what it could not check (not found in the source, deleted, unsupported,
  unchanged) and exits 2 when nothing could be compared, for example after a misspelled `--only` name, which
  used to print zeros and exit 0. A retrieve that did not finish or succeed no longer counts as a read (exit 3).
- Fix: `torque check result` and `--changed-from` treat the escaped and the plain spelling of a name (`A%2FB`,
  `A/B`) as one component, so the order of two rows cannot hide a failed layout. A flow listed as deleted
  and as unchanged is a contradiction, and totals that disagree stop the scope even without a job ID.
- Fix: only regular files are opened for an approval, and a file over the size limit is not read first.

- An assistant starts with less to read. The five standing rule files repeated most of the Torque block in
  `AGENTS.md`; they now hold what it does not say (5,200 characters, from 10,800), so Claude Code and Antigravity
  start with about a sixth less Torque text. The few lines that protect credentials and orgs stand in both, for a
  workspace whose own `CLAUDE.md` does not load `AGENTS.md`. Every text gives the same check before a production deploy
  (`sf project deploy validate`, then `deploy quick --job-id` after the owner's go), no recipe says any more that there is no approval
  step, and a recipe asks for lessons only when the task has none yet.
- The block (version 2) names the six main recipes with their use, for assistants that show only a skill's name, and
  says to search inside the client's folder: from the top of a workspace, whose `.gitignore` holds `*`, a search can
  find nothing without saying so. `torque workspace upgrade` brings both into an existing workspace; a rule file you
  edited is kept and reported.

- `torque doctor` no longer warns about two things that need nothing. It asks the Salesforce CLI with
  `sf version --json`: `sf --version` prints plain text whatever follows it, so the JSON output was called "NOT
  clean" on every machine. And in full mode it asks for the record protection hook only when a client has a consent
  or approval record to protect.
- `torque context` counts a lesson as shown once a day. Before, every call added up to five lines to the lessons'
  log, so reading the context changed files.

- `torque check metadata`, `torque check deployed` and `torque qa run` end with one line that says how many items the
  change holds, how many were checked and the names of the rest, each with the reason: `Coverage: 4 components in
  this change, 3 checked. Not checked: Report:Sales/Monthly (no rules for this type).` A Lightning component while
  Code Analyzer did not run, a page or layout without `--baseline`, and a deployed item whose activation or access
  could not be read are named there too. With `--json` the two checks carry the same under `coverage`.
- The Gemini models that the screenshot check and the prompt replay ask come from one place,
  `jsc_common/models.py`, and `TORQUE_GEMINI_MODELS` (names with commas) replaces them for a run: Google retired some
  of the default names in 2026. A result from a later model in the list says which ones gave no answer. The default
  list itself is unchanged.
- The Torque block's org check also asks for the organization type, which tells a Developer Edition org from
  production; it looks for the mode rule in `.agents/rules/` too and names one more NPSP namespace. `/small-change`
  says how to deploy in connected mode, and four old command names have shorter texts.
- Four old command names (`/qa-token-grant`, `/qa-token-show`, `/qa-token-revoke`, `/update-jsc`) still open when
  typed, but Claude Code no longer reads their descriptions at the start of every session.
- The [getting started guide](docs/getting-started.md) can be followed from an empty folder: it now makes the
  Salesforce project and shows the field and the permission set it deploys. Before, step 4 deployed a folder that no
  step had created. A test walks the page against a stand-in Salesforce CLI, all but two commands that have their
  own tests (`torque deploy` and `torque browser login`).
- The README says in its first lines what Torque is and for whom, and its proof link opens
  [one current page](docs/validation.md): what ran in a real org, what ran with a real assistant and what is not
  tested yet. The September record that stood there is now `docs/validation-alpha9.md`.
- `SECURITY.md` and the README no longer say that a new workspace blocks nothing: it refuses an assistant's change
  to a client's consent, approval and control records.
- After this release the source on `main` has its own version number (such as 2.0.0a26.dev0), so `torque --version`
  tells it from the release.

## 2.0.0a24 - recipes from one source, command reference in --help, a shorter recipe list, 2026-11-16 (not published to a package index)

The 54 recipes keep their names, descriptions and routing; what each one carries, and what an agent reads
before it opens one, is smaller.

- One source per recipe and one drift check: `scripts/sync-workflows.py` now renders `.claude/commands/` from `workflows/*.md` and the catalogue and builds `src/torque/data/` from that rendering. `--check` fails on a copy edited by hand, a missing copy and a stray one (before, a stray adapter passed both checks and was bundled), on a catalogue entry without a recipe file or a recipe file without an entry, and on a recipe whose heading, description or interface line differs from the catalogue. `workflows/sync_adapters.py` is removed; CI runs the one check. `tests/test_recipe_sources.py`.
- Shared recipe text written once: the lesson preamble twenty recipes repeated (`workflows/shared/lessons.md`), the test-record rule of eight (`test-records.md`) and the legacy QA token text of three (`qa-token.md`). A source pulls one in with `{{lessons --task T}}` or `{{test-records}}`; each rendered recipe still carries the full text, since a host opens one recipe at a time, and the drift check covers it.
- Command reference moved from the recipes into each command's `--help`, the recipes keeping when to use it, what not to infer and what to report: `torque advisory`, `lesson` (with `lesson helpful` and `lesson stale`), `recover` and each subcommand, `qa token-grant`, `token-show` and `token-revoke`, `browser sanitize-replay`, `probes`, `logs`, `meeting`, `context`, `session`, `session add`, `handoff` and `workflows`. The context and session-resume recipes no longer say `--json` is complete: `torque context --json` still follows `--limit`, `--since` and `--all` for records, as its help now says. Help text only; no option or behavior changed. `tests/test_recipe_help.py` checks each moved fact against the real help.
- `torque workflows list` prints each recipe with a short use-when line (the catalogue's new `use_when`, at most 80 characters) instead of its kind and full description: 66 lines and 6,060 characters, from 67 and 11,742. `list --json` keeps every field and adds `use_when`.

## 2.0.0a23 - gate reads unknown expansions in a path, Antigravity 1.5.9 live, 2026-11-15 (not published to a package index)

- Fix, gate on Windows: build-only mode let a session read a client file through a path that names this machine's files without the drive path: an administrative share (`cat //localhost/c$/.../clients/acme/notes.md`, also `\\127.0.0.1\c$` and the machine's own name), a device path (`//?/C:/...`, `\\?\UNC\localhost\c$\...`, a volume name `\\?\Volume{...}\...`), with the shell, PowerShell and the file tools alike. Each is now read as the drive path it names: an administrative share as that drive whichever host it names, a share this machine offers as its folder (from the registry, readable without elevation), a device path as what follows its prefix. Full mode already kept a record named that way. A network path that names no share here is compared as text and never looked up, listed or opened, where before the gate asked the network for it (a host that did not answer held the gate for over a second, a `cd` into it nearly three). `tests/test_gate_windows_share_paths.py` holds 19 cases; 17 fail on the previous gate.
- Fix, gate: a path built with a parameter expansion the gate cannot know could hide a client folder or a record. Build-only mode let through `cat ${A}clients/acme/notes.md` (an unset `A` makes it a read of a client file), `cat $A/$A/clients/...` (with `A=.`), `cat "$A"clients/...` and `$A''clients` (the quote joined `$A` to the next word as one variable), and `cat $A/${B}clients/...` (values that differ); full mode let through `rm ${A}clients/acme/consent.json` and `rm -rf ${D}clients`. An unknown expansion is now read as each folder from the current directory up to the workspace root, as before, and also as nothing, `.` and `..`, all expansions alike and each in turn with the others empty; an unbraced `$NAME` is read as unknown before the words are split; a removal whose word has literal text besides its expansions is checked on what they could stand for. A path that is absolute only because an expansion in front of it is empty is compared as text and never resolved or listed, so the gate touches no other drive, network share or drive root for it. Found by the live Antigravity check and an independent review; `tests/test_gate_unknown_expansions.py` holds 32 cases, 21 of which the previous gate fails.
- Gate: a word holding more than 64 variable expansions is refused with its own reason (put the text in a file, such as `awk -f`, or split the word); full mode refuses it only when the command names a record, also with its expansions taken out. Expanding every one put a folder path into the word for each, and resolving the 174,160-character results ran past the gate's time budget on macOS runners; each variant now holds at most one folder path per expansion.
- Antigravity: the gate hook was called by a live Antigravity CLI 1.5.9 session for the first time (Windows, made-up workspaces): build-only refused a client read, a client write and an org query, full mode refused a write to a client's consent record, and the session loaded the build-only rule and opened a skill the always-loaded block names. `docs/hosts.md` records what was seen and what was not (connected mode, `edit_file`, connector and browser tools, macOS and Linux). `tests/test_gate_antigravity.py` replays the 1.5.9 shapes: `read_file` with `StartLine` and `EndLine`, `write_file` with `Overwrite`, and the hook input's new `cwd`.
- The advisory catalogue's text is ASCII: its long dashes reached an Antigravity session on Windows as replacement characters, since Antigravity decodes a command's output in its own way.
- Validation record for alpha 22: the gate timing test that ran past its budget on macOS did so three times (Python 3.10 twice, 3.12 once on `main`), not once; listed as a known limit.

## 2.0.0a22 - practice: browser sign-in, checks, skills, lessons, daily records, 2026-11-14 (not published to a package index)

The agent builds the way a careful admin would and checks its own work: a browser it can sign in without a
password, checks before and after a deploy, eight Salesforce practice skills, lessons that come back at the moment
they are needed, session records that say what a check rested on, and one always-loaded block that every host
reads. From the 2026-11-14 practice audit. The October fix round follows below.

### Browser sign-in

- New, `torque browser login --target-org ALIAS --workspace W --client NAME`: signs a browser tab in through the Salesforce front door with the CLI's existing authorization, with no password. The command prints only a local address (`http://127.0.0.1:PORT/CODE`) and waits; when the tab opens it, the single-use Salesforce address is asked for at that moment and answered as a redirect. That address is never printed, logged, written to disk or put in an error. One valid request, then the listener closes; it also closes at `--timeout` (default 180 s), one absolute deadline that a slow client cannot stretch. `--path`, `--api-version` and `--json` (one object per line). See `docs/browser-sign-in.md`. Run live once in a host browser tab (Claude Code, Windows, a Developer Edition org); the pages after sign-in and the other modes are not yet run live (`docs/validation-alpha22.md`).
- `torque browser login` says what it knows: the tab was sent to the org (event `sent`, `session_verified: false`), not that it is signed in, and gives the next step in `check_in_page`: wait for the org's page and check which user it shows; a login page means the sign-in failed, and "Change Your Password" or a device check needs the consultant. It prints the org ID, username, User Id and edition only when each has the shape it should have (otherwise `(unreadable)`).
- `torque browser login` checks the org before it prints anything: the alias is read with the Organization query (never `sf org display`) and compared with the org ID the selected client already records for it (consent record, test-user seed). Another org stops the command with exit 5; with no record it says "org not checked against the client record". The org is compared again at the moment of the redirect.
- `torque browser login --as-alias USER_ALIAS` signs in as a test user the Salesforce CLI is separately authorized for, after checking it is the same org as `--target-org`; a role name from the test-user seed with a `cli_alias` works too. `--as-user USERNAME_OR_ID` lands the admin's tab on that user's page in Setup and prints the next steps (click Login, confirm the "Logged in as" banner, do not click "Log out as"), and refuses first, with what to do, a user who is inactive, frozen, API only, an Experience Cloud or portal user, or the site guest; `--direct` sends the tab straight to Login As and is labelled unproven.
- `torque browser login --storage-state PATH` signs Torque's own headless browser in, checks that the page's user is the alias's user (`session_verified: true`) and writes a Playwright session file only its owner can read, with a private marker beside it. A path inside a git work tree is refused unless git ignores it, and so is a path in another client's or an initiative's folder. `torque browser logout --storage-state PATH` deletes only a file that login wrote. Without Playwright or its browser the mode stops with exit 8 and says what to install.
- `torque browser login` exits with a distinct code and a one-line reason for each failure: 1 nobody opened the address in time, 3 alias not authorized or expired (the consultant runs `sf org login web` themselves), 4 Salesforce CLI missing, 5 another org or user than recorded, 6 refused by the workspace's mode, 7 no local port, 8 Playwright or its browser missing, 9 the sign-in failed. The CLI's own error text is shown only redacted and shortened.
- `torque browser login` is refused in build-only and connected workspaces (exit 6), reading the mode as the gate does: connected mode allows only Torque's own guarded browser, and build-only mode has no org access.
- The sign-in relay's every answer carries `Cache-Control: no-store`, `Referrer-Policy: no-referrer` and `X-Content-Type-Options: nosniff`.
- Doctor: `torque doctor --for browser` needs a browser Playwright downloaded (or an attached one through `TORQUE_BROWSER_CDP`), not only the module. New `torque doctor --for browser-login` reports signing a host browser tab in, which needs only the Salesforce CLI.
- `torque qa run` browser guidance is host-neutral: it names `torque browser browser|multiprofile ... --workspace W --client NAME`, and for a journey without a flow gives the host-tab steps with `torque browser login`. The bundled router data no longer carries vendor install commands, private tool names or the names of retired hooks.
- Test-user seed (`clients/NAME/config/test-users.json`): its format is documented in `docs/browser-sign-in.md`; a role may name a `cli_alias`; role names such as `inside_sales` or `president` are no longer read as credential field names.

### Checks around a deploy

- New, `torque check metadata [PATH ...]`: a static check of the Salesforce metadata about to be deployed, files only (no org, no network). 36 rules, each with a stable id, a severity and an action: a new custom field that no permission set in the change grants (the commonest miss in the field record), grants only through a profile, editable grants on formula, roll-up and auto-number fields, profiles and powerful permissions, missing or placeholder descriptions, missing help text, undescribed flow elements, descriptions over the deploy limit, flow elements without a fault path, data elements inside a loop, record-triggered flows without entry conditions or that rerun on every update, hard-coded Ids, flow API versions behind the project, screen actions without a trigger, choice fields compared to a literal, Get Records missing `getFirstRecordOnly`, validation rules that single out a profile or user, lost page sections, names that differ only by case, managed-package components, Apex without sharing, header comment or test assertions, and secret-looking values (by key only). See [checks](docs/checks.md).
- `torque check metadata` checks only the change when told what it is: `--changed-from RESULT.json` (a saved dry-run, validate or deploy result: Created, Changed and Failed components), `--baseline DIR` (each finding on a changed component labelled inherited or new), `--only Type:Name` or file and folder paths, all in scope. With none of these the first line says the whole folder is checked. `access.field-without-grant` is an error only when the change is known; otherwise it is a warning, or a note when a permission set elsewhere in the project grants the field.
- `torque check metadata` runs Salesforce Code Analyzer when it is installed, with the `flow` rule selector added to `Recommended` so the missing-fault-path and missing-description flow rules run; a problem both report is shown once, at the higher severity. When the analyzer is not installed the report says so and continues; `--analyzer required` exits 3, `--analyzer off` skips it.
- `torque check metadata --json` prints one object, schema version 1 (`docs/check-metadata.schema.json`). Exit 0 when the report completes, whatever it found; `--fail-on error|warning` exits 1 for a finding that is not inherited; exit 2 for unusable input. `--ignore RULE` and an optional `torque-check.yml` (rules or paths, each with a reason) drop findings.
- New, `torque check result RESULT.json`: one screen from a saved `sf project deploy start|validate|report --json` result: status, deploy id, check-only or real, component counts, each component failure with its line, each test failure, coverage warnings and the next step. It reads a byte-order mark, UTF-16 from a PowerShell redirect, CLI warning lines before the JSON, and the result with or without the CLI envelope; a result with totals but no per-component list prints the totals and the command that saves the full list.
- New, `torque check deployed --target-org ALIAS`: after a deploy, read-only, retrieves the same components into a fresh private folder and compares each with the submitted source: `same` (everything the file specifies is in the org: containment under documented rules, not byte equality), `different` (with the element), `unexplained-additions` (as submitted, plus content only the org has), `partly-compared`, `could-not-compare` or not in the org; which flow version was compared and whether the latest is active; which permission sets grant each new or changed field in the org (`--as-permission-set` for the one users get); whether each validation rule is active. `--json` carries what each status means. A grant entry is not a user's access. Proven against a stubbed CLI and one live run on a Developer Edition org before the comparison rules changed; not yet re-run against a real org.
- Build-only mode runs `torque check metadata PATH ...` and `torque check result RESULT.json` as a command of their own, from a folder outside `clients/`, with literal paths that do not reach `clients/` (nor does the project folder or Code Analyzer's configuration); `torque check deployed` stays blocked there and says which two forms run. `sf code-analyzer run -o ALIAS` is read as reaching an org, as the analyzer reads `-o`.
- Connected mode routes `torque check deployed --target-org ORG` as a read of that org, held to record-data consent, instead of asking for a write approval; `check metadata` and `check result` are local, and any of them is refused when a folder it reads reaches another client's folder.
- Code Analyzer adapter (`jsc_loganalyzer.code_analyzer`): `run_code_analyzer` takes targets, rule selectors, a working folder and an environment, and raises `NotInstalled` with how to install.

### Salesforce practice skills

- New skill `salesforce-flow`: read before building, changing, reviewing or debugging any flow. Fifteen rules with a check each (before or after save, entry conditions and trigger order, what else fires, nothing in loops, fault paths including subflows, no hard-coded Ids, running context, descriptions, naming, API version, tests, reading the active version back after a deploy) and references for the build checklist, versions, activation and deploy, gotchas and reviewing someone else's flow.
- New skill `salesforce-build`: the standard for every configuration or code change, twelve rules with a check each: reuse what exists, the simplest option first with the reason recorded when stepping up, a description on every component and help text on every field a user fills in, the org's naming, access shipped with every new field by permission set in the same deploy (which fields need a grant matches `access.field-without-grant`), placement on the page users open, configuration instead of hard-coded values, managed-package boundaries, retrieve first and a check-only deploy before every real one, proof as the intended user. References: choosing the tool, documentation and naming, data model, access and sharing, pages and reports, Apex and Lightning web components, integration, gotchas.
- New skill `salesforce-delivery`: the work around the build as eleven phases (what matters most, the artifact, the human sign-off), seven rules that hold in every phase, and references for assess and discover, design and estimate, environments and release, testing and UAT (as-user testing by method, from a written persona), data migration, hand-over and support, the costly failure modes, and working practice, including what a record marked "verified" has to state. Approved work is carried through, and its authorization holds until its scope changes.
- `salesforce-architecture-review` is no longer a stub: a review method, the five Well-Architected pillars as questions, what to report, when to stop and ask, and references of rules by phase, anti-patterns with how to detect each, and decision methods.
- `salesforce-soql-review` is no longer a stub: describe before the first query on an object and never guess a name twice, which API serves which entity, the restrictions that look like syntax errors, reading the whole error, what to check before a result is quoted, and a reference of query and command-line traps.
- `salesforce-code-analyzer-review` describes Salesforce Code Analyzer version 5 from the installed plugin's help: one invocation (`--rule-selector Recommended --rule-selector flow --output-file`), the severity scale 1 Critical to 5 Info, the flow rules outside `Recommended`, scoping to changed files, what no analyzer covers, and the existing tools to reuse.
- `salesforce-npsp` and `salesforce-nonprofit-cloud`: general flow and access lessons moved to the new skills; NPSP is no longer preconfigured in new production orgs since December 2025; opening NPSP Settings can write and is left closed in a read-only study; a failing detection query means "not checked"; field lessons added to the gotchas.
- Every skill description says when to use the skill; every skill file ends with its sources and states the release it describes (Winter '27, API 68.0). A statement not confirmed in a fetched primary source is marked "verify", a lesson from client work "field-reported", and a rule `torque check metadata` tests is tagged with that rule's id (`[check: access.field-without-grant]`); `tests/test_skills.py` fails on a bare tag or an unknown rule id.
- The hostile QA auditor role reviews declarative changes as closely as code, asks what each "verified" rested on, and writes its findings to the report path when the brief names one.
- `torque workspace init` and `upgrade` install the eight skills with their reference files; [skills](docs/skills.md) lists them. `torque workflows` ends with the eight skills, one line each, and `torque workflows show NAME` prints a skill's `SKILL.md` (`NAME/REFERENCE` prints one of its references), with or without `--workspace`; the selected workspace's copy is read first. The recipe catalogue and its `--json` are unchanged.

### Lessons

- Lessons are rebuilt as a working loop: saved with the session record, found again at the point of use, judged, reviewed and promoted. Guide: `docs/lessons.md`.
- A lesson is one Markdown file with a small YAML front matter (`when`, `do`, `because`, what it applies to, its evidence, source and dates). Counters are derived from an events log and never stored in the file; a damaged events row is skipped and counted.
- Scopes are folders: `clients/<slug>/lessons/`, `initiatives/<slug>/lessons/`, `<workspace>/lessons/` (firm), and platform lessons shipped with Torque. A command reads the selected client or initiative, the firm and the platform, and never another client's lessons, events or files, also through a path option, a link or a harvest started above the clients.
- `torque session add --learned TEXT` (repeatable; `--learned-scope client|firm`, `--learned-from consultant|agent`) saves what a session taught as lessons linked to the record. The record is written first; a lesson that cannot be saved exits 4 with the exact retry command.
- `torque lesson add` (still `capture`) takes `--when`, `--do`, `--because`, `--title`, `--scope`, `--kind`, `--task`, `--type`, `--command`, `--keyword`, `--error`, `--evidence TYPE[:REF]`, `--source consultant|agent|doc`, `--body-file`, `--from-file`, `--session` and free text; `When: ... Do: ... Because: ...` is read as those parts. Applicability that is not given is inferred and printed.
- A lesson from the consultant, or with `reproduced`, `official-doc` or `second-occurrence` evidence (another session on another day), is saved active; anything else is a candidate. A lesson marked active by hand without such a basis counts as a candidate. The same lesson captured again is a second occurrence, not a second file.
- Lessons are scrubbed when captured and when shown in a review: a credential-looking value is refused in every scope, a value after an explicit secret label and an `Authorization:` header value included; email addresses, phone numbers and Salesforce Ids are masked; a firm lesson that names a client or initiative of the workspace, an org Id or an org host name is refused. A refusal names the class found, never the value.
- `torque lesson for [TOPIC ...] [--task] [--type] [--command] [--error] [--path] [--limit] [--json]` (also `recall`) returns the lessons that match: a topic word the vocabulary knows is asked as its task or type, other words match whole words in a lesson's title, `when` and keywords. Matches are ordered by strength with a modest bonus for the client's and the firm's own, then evidence, then recency. Up to two of the client's candidates follow, marked `candidate, not reviewed: a hint, check it`, with the `torque lesson verify ID --evidence reproduced` line to admit one that worked. When nothing matches, it says how to save a lesson.
- A lesson can name the errors it answers (`applies.errors`); `torque lesson for --error "<first line>"` finds what fixed an error before.
- `torque context` and `torque handoff` show the selected client's best active lessons, then the firm's, the counts for the platform and the candidates waiting for review. `torque deploy`, `torque data` and `torque check metadata` print a lesson on stderr only when it is about a component type the step touches or an option the command names; they never block.
- `torque advisory notes --json` is the list of notes; `--with-lessons` gives an object with `platform_notes` and `scoped_lessons`. Every advisory catalogue note carries a hand-written `applies` object (`tasks`, `types`, optional `errors`), shows as `catalogue note, practitioner, updated DATE`, and three notes show by default.
- Torque ships 49 platform lessons, derived from real delivery work (query, deploy, retrieve, Apex script, Flow XML, browser test, sign-in, data load and sandbox traps), each with a trigger, an action, a reason and a check; 23 answer an error text.
- `torque lesson helpful ID [--note]`, `stale ID --reason TEXT [--superseded-by ID]`, `verify ID [--evidence]`, `retire ID --reason`, `restore ID`, `edit ID --set key=value`, `show ID`, `list`, `search TERMS`. One stale mark takes a lesson out of recall at once. New ids carry eight random characters; every command takes the part of an id after its date or a unique start of it.
- `torque lesson review` reports candidates waiting, likely duplicates, lessons to re-check, stale marks, lessons worth promoting and client lessons that could serve every client, and changes nothing. `torque lesson promote ID --to firm|platform|rule|skill|recipe|check` writes a proposal; `--apply` performs a client-to-firm promotion, leaving unknown front-matter keys out and listing custom names to confirm.
- `torque lesson harvest --host claude|codex|antigravity` lists the files the host's own memory changed and copies nothing (it names Codex's database file and the places Antigravity's `/learn` writes); `torque lesson add --from-file PATH` brings one in.
- `torque lesson stats` counts what was captured, shown and judged; `torque doctor` reports lessons by state, unreadable files, the last capture and showing, and the result of `torque lesson selfcheck`. `torque lesson migrate` imports the earlier JSON lessons once.
- Lessons work for an internal initiative (`--initiative NAME`). Build-only mode allows `torque lesson for [WORDS] --workspace .` (firm and shipped lessons, never a client's, no candidates) and `--help`.
- Every `torque lesson` command takes `--json`, never prompts and exits with a distinct code: 0 done, 1 no such lesson, 2 not understood, 3 ambiguous id, 4 refused by the scrub, 5 read-only, 6 a check failed, 7 busy.
- Removed: the hook-driven session spool, trigger synthesis, ranker, index and injector of `jsc_memory`, which no command or hook called. `packages/provenance.json` keeps their source hashes under `removed_files`.

### Daily records

- `torque session add` says what a check rested on: `--check read-back|scripted|rendered|live|reviewed` (repeatable), `--as-user TEXT`, `--in-org ALIAS` (with the org type when the consent record names it) and `--not-covered TEXT`. `--status verified` with part of this unstated still saves and prints one hint naming each unstated part.
- New session status `accepted`, which needs `--accepted-by TEXT`; acceptance is always shown as reported. `--corrects SESSION_ID` links a correction to an earlier record without rewriting it, and `--change CHANGE_ID` links a record to a change.
- `torque session add --evidence FILE` is repeatable (every file referenced and hashed, in order), and `--input FILE` (or `-`) takes the fields as JSON or YAML, so a long summary needs no shell quoting.
- `torque context` leads with where things stand (latest record and its basis, open records, open criteria, corrections), says how many records it left out and the command for the rest (`--limit N`, `--since DATE`, `--all`), and prints at most 40,000 characters (`--max-chars N`), naming every cut source.
- `torque handoff` is written for the task in hand: current state first, history newest first, the 20 newest records by default, with `--since`, `--limit`, `--change ID`, `--format markdown|json` and `--all`. `--output FILE` replaces the file Torque wrote last time (keeping `FILE.bak`); a file edited since is left alone and the render goes to `FILE.new` unless `--force`.
- `torque change criterion add|retire` adds a criterion with the next stable ID or retires one, keeping its checks. `torque client set-org --client NAME --target-org ALIAS` changes a client's org alias, records the change and names what depended on the old alias; consent is never changed.
- With `--json`, every failure of Torque's own commands is one `torque.error/1` object on stdout (`code`, `message`, `next_command`, `usage`); an argument error names the subcommand and prints its usage. A folder inside a workspace is named as such, an unknown client lists the workspace's clients, `torque deploy` errors say "deploy", and an operating-system error is said in words.
- `torque workspace init` prints three next steps and asks for `--force` before writing into a folder that holds other files; `torque --help` groups the commands under headings.

### The always-loaded block and the recipes

- The workspace `AGENTS.md` now carries the Torque block: at most 60 lines, the same on Claude Code, Codex and Antigravity, with where to start and how to record, the standing rules, the Salesforce build practice (including that a permission set deploy replaces the whole set, so an entry the file leaves out is removed in the org), the skill file to read for each kind of work, and the command for each step around a deploy, a failure and a browser sign-in. Its one source is `floor/AGENTS-floor.md`; a test keeps it within 60 lines, 7,500 characters and 200 characters a line, and checks every command and skill it names.
- `torque workspace upgrade` adds or replaces the Torque block between its markers and never changes text outside them; a file without markers gets the block at the end, with one line that the file's own instructions now sit beside it; an unchanged `AGENTS.md` from an earlier init is replaced whole; damaged markers are left alone with one line naming the problem. `--check` reports the same without writing.
- `torque doctor --workspace PATH` reports the Torque block's version, whether it is the packaged one, whether `CLAUDE.md` imports `AGENTS.md`, whether `AGENTS.md` fits Codex's 32 KiB, and when the file holds instructions of its own beside the block.
- The standing rules say what the lessons loop does, what "verified" rests on and how a record is corrected, that a grant is not a user's access, and name `torque browser login` as the way to sign a browser in. The build-only and connected rules say which `torque check` and `torque lesson for` forms run there.
- Antigravity: a rule scoped with `paths:` gets a `trigger: glob` copy with its globs (braces expanded) instead of no copy; one with an exclusion stays always on with a note saying why.
- New `docs/getting-started.md` takes one made-up ticket from `init` to a checked deploy and a session record; the README opens with what Torque gives a consultant and the first three commands.
- Recipes: every recipe this round touched opens with what it does and when to use it, gives its steps with commands that exist, names the skill that holds the practice, and drops text that only repeated an always-loaded rule.
- Recipes, deploy chain: `/validate-change` validates to a JSON file (never through a pipe), then runs `torque check result` and `torque check metadata --changed-from`; `/prep-changeset` ships every new field with the permission set that grants it and no profile file; `/verify-change` starts with `torque check deployed`, says what to do for each status, and tests as the intended user with `torque browser login --as-alias`.
- Recipes: new `/small-change` for the commonest job (a new or changed field or validation rule, a report, "a user cannot see X"), from context and lessons to the session record; 54 recipes. `/retrieve-current` shows the form that works outside a DX project (`--target-metadata-dir DIR --unzip`).
- Recipes: `/qa-browser` and `/qa-multiprofile` sign the host's tab in with `torque browser login`, wait for the org's page and confirm the user; `/gift-payments` designs a before-save flow; `/flow-analyzer` starts from skill `salesforce-flow` and `torque check metadata`; `/requirements-to-build` resolves every name with a describe and writes the native baseline before any alternative.
- Recipes, lessons and records: `/lesson` holds every lesson command and the four other lesson recipes point to it; 20 work recipes start with `torque lesson for`, and `/diagnose`, `/triage-alert` and `/logs` start with `torque lesson for --error` and end by saving the fix; `/session-save` asks two questions, saves the answers with `--learned` and records what a check rested on.
- Tests: `tests/test_recipe_commands.py` checks every `torque ...` command in the recipes, the standing rules, the block and the getting-started page against Torque's own parser, and that every skill, recipe and repository file they cite exists; `tests/test_small_change_journey.py` runs the `small-change` commands against a stubbed CLI.
- Docs and package text: Snowfakery (archived) is no longer suggested; the retired Salesforce DX MCP server is marked retired; QA and browser messages no longer cite files that are not in the repository and name `torque qa run`, `torque probes`, `torque logs` and `torque ai-regression` instead of the predecessor's forms.

### Fixes

- Fix, browser and QA packages: they no longer run `sf org display`; one `sf org open --url-only --json` answer carries what they need, and `torque qa token-grant` resolves the org with the Organization query.
- Fix, replay scan and redaction: `torque browser sanitize-replay` flags the single-use sign-in address the CLI issues today (`frontdoor.jsp?otp=...`, also URL-encoded, also after up to four rounds of percent-decoding) and the endpoint that issues it (`/services/oauth2/singleaccess`, removed whole), and says it is a scan of the text, which cannot prove that code which builds an address at run time holds none; `cshc` and `frontdoor_uri` values are removed by name.
- Fix, browser package: the sign-in address no longer shows in the repr of `AdminAuth`, `BrowserSession` or `FlowCtx`, and scripted runners ask for it only just before the browser is sent to it. Playwright's `DEBUG`, `DEBUG_FILE` and `PWDEBUG`, which print that address, are refused before a signing-in run in every mode.
- Fix, Login As: a browser that stays on the Login As address, a refused request and an aborted navigation are reported as "Login As did not switch user", with the settings to check, instead of going on as the admin. Logout As finds the Lightning banner by its text; a verified restore no longer stops the run.
- Fix, browser evidence and steps: each cell of a browser run gets its own folder, so a later variation no longer overwrites an earlier screenshot; a spinner that never goes away and a toast still visible after close fail their step; a Vision answer without a valid status or findings list is a parse failure, not a clean review.
- Fix, `torque check deployed`: Apex is compared exactly after line endings and trailing whitespace (all whitespace used to be removed); a permission entry whose flags are all false is a revoke, met only when the org does not grant it; content only the org has is no longer "same"; `0` against `0.0`, an API name in another case and default-only elements are no longer "different"; standard objects are compared.
- Fix, `torque check metadata`: `flow.reruns-on-every-update` counts only the elements that decide whether the side effect runs; `flow.active-in-source` is said once per report and `flow.status-not-active` is gone; `flow.no-fault-path` does not ask a fault handler for its own fault path; an 18-character Id counts only with its case checksum; `--ignore` of a Torque flow rule no longer drops the analyzer's finding on an Apex file.
- Fix, lessons: `helpful` and `stale` acted on the first lesson whose id started with the argument, an empty one included; an id now resolves exactly or by a unique start, and anything else changes nothing and exits 3.
- Fix, lessons: one unreadable lesson file made listing, feedback and capture fail; it is now skipped, named in the output and in `torque doctor`, and never rewritten.
- Fix, lessons: whitespace-only text was saved as a lesson, and `capture` with no text waited on standard input; both now exit 2 at once.
- Fix, lessons: on Windows a lesson lock held elsewhere failed with "Resource deadlock avoided", and elsewhere the command waited without limit; every system now waits up to 20 seconds and exits 7.
- Fix, lessons: the `jsc-memory` script and `python -m jsc_memory.cli` failed outside UTF-8 mode; they now run the same commands as `torque lesson`.
- Fix, lessons: `lesson for report dashboard` returned lessons that merely said "reports success"; `--task sandbox-refresh` was widened to every sandbox lesson; an org alias in a command was read as a topic. Each now matches as described above.
- Fix, advisory catalogue: `tooling-api-refuses-permission-objects` no longer says `FieldDefinition` and `EntityDefinition` exist only in the Tooling API; `deploy-order` gives one order for Apex and permission sets; `governor-limits-core` states the Winter '27 heap (10 MB synchronous, 25 MB asynchronous). The flow-on-record-page lesson keeps an intended access restriction instead of clearing it.

### The October fix round (2026-10-28 audit)

The record protection holds in every mode and is wired by default, upgrades stop reporting false
conflicts, recovery captures what it promises, QA verdicts mean what they say, and the hosts' current
file and command names are read. From the 2026-10-28 audit's fix round; not released.

- Fix, Antigravity hook: Antigravity CLI 1.4.9 sends its file tools as `read_file`, `write_file` and `edit_file` (each naming its file in `Path`), names the hook did not know. In a 1.4.9 session a build-only or connected workspace refused every such call, with a hint naming tools that no longer exist, and in `full` mode a write or edit of a client's consent, approval or control record, an engagement's binding or the approval key was handed to Antigravity's own flow instead of refused. The hook now reads the 1.4.9 names beside the 1.3.1 ones, so both versions are gated, and its hint names the 1.4.9 tools. A `list_dir` that names its folder in `Path` is checked for that folder.
- Antigravity hook: a connector tool 1.4.9 sends as a tool of its own, `mcp_SERVER_TOOL`, gets the decision the same `call_mcp_tool` call gets when its name has one underscore after `mcp_`. A name that splits two ways (`mcp_notes_add_note`) stays a tool the hook does not know, which build-only and connected mode refuse.
- Antigravity hook: a tool the hook does not know or cannot read is refused in every mode when an argument names a client's consent, approval or control record, an engagement's binding or the approval key, the records the gate already keeps from the tools it knows. `full` mode used to hand such a call to Antigravity's own flow, so a tool Antigravity adds or renames later could change them. Claude Code's calls are decided as before.
- Doctor: an Antigravity hook whose matcher misses the 1.4.9 tool names is reported as not seeing every tool.
- Worker roles under `.agents/agents/` keep the tool names seen working, which 1.4.9 still lists when a session starts. The 1.4.9 shapes were seen with another hook on 2026-10-28 and replayed into Torque's hook; it has not been called by a live 1.4.9 session.
- Fix, workspace: `torque client add` creates `clients/` when it is missing, as `torque workspace init` does.
  A fresh clone of a private workspace has none (the folder is git-ignored), and the first client add failed
  with "The system cannot find the path specified" on Windows.
- The build-only gate now runs the Salesforce CLI's local commands the same way connected mode does: `sf template generate` and its aliases (`sf static-resource generate`, `sf visualforce generate`, `sf analytics generate`), `sf schema generate`, `sf cmdt generate` (except `fromorg`), `sf project list ignored`, `sf which`, `sf info`, and `code-analyzer`'s `-o`/`-v` short flags no longer hit a false "can reach a Salesforce org" block.
- A command's `--help` or `-h` and `sf --version` pass in both modes, even with an org flag on the line or from the workspace root, because the CLI shows help or its version and runs nothing; connected mode still refuses a credential command such as `sf org display` whatever its flags, and a command's own `--version` value (`sf package1 version create --version 1.0`) is still treated as the command it is.
- `which sf`, `command -v sf`, `rg sfdx`, `npm ls @salesforce/cli` and other commands that only look up, search or print `sf` as an argument are no longer read as org calls; an `sf` call behind a runner (`cmd /c`, `Start-Process`, `node .../run.js`, `env`, `time`, `sudo`, `xargs`, `find -exec`) is still blocked.
- Build-only closes the client-folder listing gaps the docs promise: a root-less recursive listing (`find -name`, `tree -L 2`, `Get-ChildItem -Recurse -Filter *.md`, `-Depth`, a wildcard path with `-Recurse`) now defaults to the current directory, so it is blocked from the workspace root and allowed when narrowed to `project/`; `find -H project` and `find -L project` stay rooted at `project/`.
- An absolute `Glob` pattern with a brace group, nested or not (`<W>/{clients,x}/**/*.md`, `<W>/{x,cl{i,j}ents}/**/*.md`), is read as reaching `clients/`, also when the workspace or client folder name holds a space.
- The build-only and connected ANSI-C (`$'...'`) decoders are one Bash-compatible function: a crafted word ending in an invalid escape after a NUL no longer slips a `clients/` path past the build-only gate, and the per-run deprecation warnings are gone.
- Connected mode anchors variable-built paths and the tracked-client git check at the real workspace root, so in a client-bound session another client's file reached through `$R/clients/<other>/...` from a subfolder is blocked, and the tracked-index deny holds even without an `initiatives/` folder.
- Consent, approval and control records are now protected in every mode against nested and Windows commands: `bash -c`, `sh -c`, `eval`, a variable-built path, a `${NAME:-path}` default, every PowerShell form (a plain `Remove-Item`, `Set-Content`, `-Command`, `-EncodedCommand`), `powershell`/`pwsh` started from the Bash tool, and inline interpreter code (`python -c`, `node -e`, `perl -e`, `ruby -e`, `php -r`) that names a record are read by the one build-only command reader and refused, in full mode too; a command the reader cannot read stays refused when it names a record. Full mode stays as open as before for ordinary commands, inline code that names no record included.
- Connected mode no longer treats `sf doctor --command X` as local (it is judged as the command X, so `sf doctor --command "sf data query ... --target-org ALIAS"` needs the same consent as the bare query) or `sf agent generate` as local (it reaches the configured org and is refused without consent), matching build-only.
- When the full-mode record check cannot finish, it now blocks only a command whose own text names a record or a records-holding folder, instead of always failing open.
- Edits are much faster: the gate no longer resolves a file's new contents word by word as paths (a 15 KB Edit dropped from about 0.2-0.8 s to a few ms), and a large `MultiEdit` is no longer refused in a full workspace.
- A workspace with many client folders no longer slows or false-blocks routine git commands in connected mode: the git-index check runs once per call instead of once per client folder (42 clients: 164 git processes and over the time budget, down to 2).
- A workspace that is build-only only because its `workspace.json` is malformed, names an unknown `ai_access` value, or is missing beside a workspace marker now says so in the block message, with the owner's one-line fix.
- Fail-closed messages carry a next step: when the gate cannot load, the hook says to run `torque doctor` in the consultant's own terminal; git missing or erroring is distinguished from tracked client files (different fix); an unreadable `.claude/worktrees/` names the folder; and a scope block (narrow the path) no longer also tells the assistant to stop, with the doubled period removed.
- Workspace upgrades no longer report line-ending-only differences as conflicts: a managed file that Git (core.autocrlf) or a Windows editor saved with CRLF is current, and an untouched one still takes packaged updates (written with LF).
- A local edit of a file whose packaged text has not changed since it was recorded is `customized` (kept, not a conflict); only a file edited here whose packaged text also changed is a conflict.
- `torque workspace upgrade PATH --diff FILE` compares a managed file with its packaged text, and `--accept FILE` (or a folder) keeps your version, recording the packaged text it was compared with, until that text changes again.
- `torque workspace upgrade` prints a short summary with the next command for each file that needs one; `--json` keeps the complete report.
- The generated `CLAUDE.md` imports `AGENTS.md` (`@AGENTS.md`), so Claude Code loads the workspace instructions in every session; an upgrade replaces the unchanged `CLAUDE.md` of earlier versions and says when an edited one lacks the import.
- The help, context, status, security-review and undo recipes install for Claude Code as `/torque-help`, `/torque-context`, `/torque-status`, `/torque-security-review` and `/torque-undo`, so Claude Code's own commands keep working and `/undo` can no longer run a checkpoint rewind in place of the org undo recipe; an upgrade moves older copies and keeps your edits.
- `torque workflows show NAME --workspace W` shows the copy the workspace's host runs, your edits included: an Antigravity workspace gets its `.agents/skills` copy with Antigravity's command names, and a recipe missing locally is shown as that host would have it.
- Session evidence inside the workspace is recorded relative to it, so it still matches after the workspace moves or is copied from Windows to macOS or Linux; older absolute references are found under the client's folder, and handoffs show workspace-relative paths.
- Session evidence outside the workspace is recorded as external and read only at its own path: when that file is gone it is reported missing, never matched with a copy inside the workspace.
- A metadata report path is recorded with forward slashes, and one an earlier version wrote on Windows reads on macOS and Linux, where it stopped `torque context` for that client.
- A stray, copied or damaged record, a field of the wrong type included, no longer stops `context`, `handoff`, `session list` or `change show`: it is skipped and named at the top, doctor reports the client not ready, and nothing is rewritten; a record or evidence from another client, and an evidence path that leads out of the workspace or a change's evidence folder, still stop the read, and approval and recovery code refuse a damaged record with an error instead of crashing.
- A missing workspace, client, initiative or change is named as missing, with the command that lists or creates it, instead of "cannot read valid local configuration".
- `torque workspace ai-access build-only` wires the gate hook for Claude Code and Antigravity, `ai-access full` and `workspace init` wire Claude Code's, and an upgrade of a build-only workspace adds a missing one; existing settings are kept, and `--no-hook` skips the wiring.
- Returning a workspace to full mode with `torque workspace ai-access full` takes out the Antigravity gate entry Torque added for build-only mode, so no gate answers `ask` there for every command and file change an Antigravity session makes; an entry you added or edited, your other hooks and other settings stay.
- The gate hook entries Torque writes set `"onFailure": "block"`, so a hook whose interpreter moved or vanished blocks the call instead of letting it run (Claude Code 2.1.295 and later); the connected setup repoints an older gate entry to the interpreter it is given.
- Doctor reads Claude Code's managed settings where current versions read them (`C:\Program Files\ClaudeCode`, the `managed-settings.d` drop-ins, the Windows registry policy), applies the documented precedence for `disableAllHooks`, and reports the legacy `C:\ProgramData` file as not read.
- Doctor says plainly whether record protection is in force in full mode, probes an ordinary call so a hook that blocks everything is caught, advises `"onFailure": "block"`, and warns when the workspace or Torque's interpreter is in a OneDrive, iCloud Drive, Dropbox or Google Drive folder.
- The gate hook Torque writes for Claude Code is in exec form (the interpreter as `command`, its arguments as `args`), which Claude Code starts with no shell: Windows needs no Git Bash, and an interpreter path with spaces or an apostrophe needs no quoting.
- `torque workspace upgrade`, `ai-access` and the connected setup convert a shell-form gate entry that Torque wrote to exec form for the same interpreter; an entry you wrote yourself is never changed.
- Doctor reads and probes gate entries in either form, suggests the conversion for a shell-form entry on Windows, and warns when the installed Claude Code is older than 2.1.295, which ignores `"onFailure": "block"`.
- Connected mode: a session can check which org an alias points to under metadata-only consent: the org identity query `sf data query --query "SELECT Id, Name, IsSandbox, OrganizationType FROM Organization" --target-org ALIAS` (a SELECT of `Id`, `Name`, `IsSandbox`, `OrganizationType` or `InstanceName` from `Organization`, nothing else, plain text, no option but the query, the org and the output format) is its own class that metadata or record-data consent covers. Any other query of Organization still needs `records`; an explicit org is still required.
- Connected mode: the refusal of a credential command names the identity query only where the bound client's consent lets the session run it, and otherwise says to ask the consultant; it no longer points to `torque guarded org` or to a query the gate then refused.
- Connected mode: `sf org auth show-access-token`, `show-sfdx-auth-url` and `show-user-password` are refused when shortened too (`sf show-access-token`), as every other refused command already was. The full forms were already refused as `org auth` subcommands.
- Advice everywhere names the identity query instead of `sf org display`: consent recording, `torque qa token-grant`, `jsc revert-token grant`, two advisory catalogue entries, the `/status`, `/connect-org` and `/preflight-org` recipes, the tools-and-artifacts rule and the connected rule. Docs say `sf org display` printed the access token only before Salesforce CLI 2.136.8, and name the commands that print secrets now.
- An expired or unanswered login during an approval request or grant now reads "not authenticated, or no answer in time".
- `torque approval request` prints the grant command with the workspace's full path, so it runs from the consultant's terminal in any folder, and quotes it so Windows PowerShell and cmd.exe (a POSIX shell elsewhere) keep every word: a workspace path with an apostrophe used to print unquoted and fail to parse in PowerShell. The same quoting now applies to `show_command` in `torque context` and the commands doctor prints. It starts the Salesforce CLI once per request instead of twice.
- A tier 2 grant from the wrong account stops before the live org read, the review screen and the typed code.
- The connected rule's browser-window example, the gate's two approval hints, its consent hint and Torque's browser refusal without a window are complete commands that parse (`--workspace W --client NAME --change ID --org ALIAS`); before, the rule's form failed with missing required arguments. The hints name the workspace's own path, quoted for the shell the session uses, so they run from a project folder below the workspace, where a deploy runs. Torque's browser also says "not authenticated, or no answer in time" when it cannot resolve the org.
- Recovery recipes, the catalogue, the live-acceptance guide and the workflow-continuity guide use `torque recover show|preview|run|discard` and `torque deploy`; the legacy `torque revert revert ...` spelling still works.
- Windows: the install guide installs the reviewed checkout (`python.exe -m pip install .`, not editable), says what to do when Smart App Control blocks `torque.exe` (`.venv\Scripts\python.exe -m torque ...`), and points to the alpha 21 and alpha 20 records; the engagement-records example has a PowerShell form and the upgrade guide's `python -c` line keeps its quotes in Windows PowerShell.
- Docs: `torque initiative set-state` and `torque engagement list` are shown with their required `--workspace`.
- Hosts: `docs/hosts.md` and the README have a table of what Claude Code, Antigravity and Codex load from a workspace. Codex (from its documentation, not run with Torque) reads `AGENTS.md` and `.agents/skills`, gets no rules and no gate: do not use it in a build-only or connected workspace.
- Docs: the landscape review notes that the Salesforce DX MCP server reaches end of life on November 2, 2026.
- Bulk update/upsert captures read BOM and case-varied headers, nested relationship values and mixed blank-key inserts; private replay files use explicit LF and null markers, identify malformed update IDs by row, and explain relationship and automation limits.
- Wrapped deploys preserve test options, submit asynchronously and save the job ID before an exact-job wait; completed waits capture after-state, while delayed completion or failed capture records unknown recovery readiness and a manual recovery path.
- Permission-set and license assignment preserve repeated names and users, handle name-valued CLI results and retain only newly observed assignment IDs; anonymous Apex warns in every org kind without stdin and prints saved failure details.
- Production before-state coverage recognizes narrow source folders, object children, rule containers and common standalone metadata through shared layout mappings.
- Delivery and migration recipes explain supported recovery bundles, manual baselines, staged loads, readback and exact rollback IDs; quick-promotion advice uses --target-metadata-dir for a private baseline outside the project.
- Interrupted deploy waits retain queued exact job IDs; recovery-child timeouts cover upload and report waiting, and short private staged projects remain available until terminal cleanup.
- Relationship recovery bundles retain parent IDs so a missing external ID cannot be mistaken for a missing parent; manual lookup restoration uses that evidence.
- Assignment capture reuses the resolved default username and leaves alias capture unknown without reading machine-wide aliases or persisting credential-bearing display output.
- Deploy guidance preserves missing-before-state reasons, identifies conditional readiness before writes, and unzips explicitly retrieved quick-deploy baselines.
- QA no longer reports "FAILURES detected" for an org with no debug logs: Side-Eff is MANUAL_REQUIRED with the next step (trace flag for the intended user, reproduce, rerun), and `torque logs --target-org` exits 0 with `logs_analyzed: 0` and `analysis_scope: no_logs_found`; a failed ApexLog query or log retrieval still exits 2, now with its reason.
- `torque logs --target-org` counts listed logs it could not fetch (failed fetch, empty body, timeout or OSError, and the logs not attempted after a timeout) as `logs_unread`, still analyzes the logs it read and exits 2, so a partly unreadable window no longer reads as a clean result.
- The QA verdict says FAILURES only when a check failed; checks that could not run, with none failed, read "INCOMPLETE. N checks could not run and none failed" and exit 2 (was 1), as does a `torque qa run` that cannot start (no router, no matching change type).
- The log parsers read each line's event and that event's own fields first, so a USER_DEBUG message that quotes `|FATAL_ERROR|`, a code unit's start or finish line, a callout, a query or limit figures no longer changes a finding or a verdict.
- `torque logs` and Side-Eff read trigger code units in the format Salesforce documents (`<Trigger> on <Object> trigger event <Event>|__sfdc_trigger/[namespace/]<Trigger>`), so trigger recursion and validation failures inside triggers are found in real logs.
- Trigger recursion is measured by nesting (a trigger starting again for the same event while still running), so 200-record batches of one large DML are no longer counted as recursion.
- A validation rule is reported when it rejects DML a trigger performed; rules that pass inside a trigger are no longer flagged.
- An uncaught exception (FATAL_ERROR) is reported once as `unhandled-exception` (P0) whatever follows it; the `fatal-swallowed` guess, which also hid real fatal errors followed by normal termination lines, is gone.
- The `dml-managed-no-bypass` rule, tied to one org's `Bypass_Trigger_Settings__c` convention, is removed.
- `torque logs` text output labels each finding P0/P1/P2 to match its totals (a P0 printed as `[P1]` before).
- Plain `pytest` (such as `pytest tests/test_cli.py`) now runs inside the offline runner's environment: the checkout ahead of an installed Torque, stubs for live tools, the environment allowlist with a temporary home and client folder, and the network and executable guard; it stops with the runner commands only when that environment cannot be set up. The standalone fixture suites stay runner-only, and the meeting processor's no longer runs or exits during collection.
- `scripts/test-offline.py --workers N` runs the pytest tests in N processes (pytest-xdist, now a development dependency) while the standalone suites stay serial, and CI uses four: on a loaded Windows laptop the pytest phase took 25.6 minutes instead of 67.3 (2.6 to 2.9 times faster across the measured pairs).
- The offline runner starts each tmp_path from a short folder in its scratch space (32 characters shorter, 22 with workers) and, on Windows with long paths off, says when the temporary folder is deep enough for tests to pass the 260-character limit.
- The README quick start checks out the release tag (`git checkout --detach v2.0.0a21`) and keeps `git rev-parse HEAD` as the check; reviewed SHAs remain the option for firms that review commits.
- CI writes `SHA256SUMS` for the candidate wheel and source archive into the uploaded artifact and its log; the installation guide shows how to verify a release wheel when a release lists checksums, and CONTRIBUTING says to put them in the release notes (publishing them and attestation remain maintainer steps).
- SECURITY.md links GitHub private vulnerability reporting, to use when the repository offers it, and keeps the request for a private maintainer contact as the fallback.
- Antigravity sessions: a call the gate itself asks about (for example a command it cannot check in connected mode) is now refused in every session, because `agy --dangerously-skip-permissions` would run an ask. The reason names the exact command and tells the consultant to read it and run it in their own terminal.
- Antigravity in full mode: `torque workspace init` and `torque workspace ai-access full` now add the `.agents/hooks.json` gate entry, so a consent, approval or control record is protected there too. Full-mode doctor reports "Record protection (Antigravity)" and probes the hook with a synthetic write to a consent record.
- Changing the mode no longer removes the Antigravity entry, and Torque no longer writes `.torque/hooks.json`.
- Test, probe, QA and migration-rehearsal recipes (`/qa`, `/qa-browser`, `/qa-multiprofile`, `/probes`, `/prep-migration`, `/undo`) now tell the assistant to save each created record's Id at creation, delete only those Ids on cleanup (for example `sf data delete bulk --file ids.csv`), never delete from a name, title, creator or date match, and stop and ask if the Id list is lost or incomplete. Guidance only; no new refusal or approval step.
- Offline test runner on Windows: stub programs (sf, claude, codex, curl and the rest) are now `.cmd` shims for the trusted interpreter instead of freshly written unsigned `.exe` launchers, so Smart App Control no longer fails runs at random with WinError 4551. POSIX is unchanged.
- Offline test runner on Windows: Python callers get the stub's real command (interpreter or local tool) with their arguments unchanged, so quotes, `%`, `^`, `&` and trailing backslashes arrive exactly as given.
- Test suite: the offline harness tests no longer build their own unsigned `.exe` sentinels on Windows.
- Windows connected mode: the approval key, grants, consent records, consent evidence copies and before-state files are created with you as owner and an access list for you, SYSTEM and Administrators only, set at creation so no earlier handle can read them.
- Windows connected mode: the gate and `torque doctor` refuse an approval key or grant that you do not own (Administrators ownership does not count), that has no access list, or that lets any other account read or change it. The message gives the PowerShell repair: delete the file with `Remove-Item -LiteralPath ...`; the next grant creates a new key.
- Windows: ordinary workspace files (templates, rules, workspace.json) keep the folder's inherited access, as before.
- New `jsc_common.winacl` module (ctypes only); the revert package's private-file helper now uses it.
Changelog lines for gate3 (add to the gate group's lines; none of theirs is amended).
- `python -c "print('clients')"`, `node -e "console.log('clients')"`, `python -c "print(open('clients/acme/notes.md').read())"` and `echo python -c clients` run again in full mode: inline interpreter code is refused only when a literal path in it names a consent, approval, control or binding record or the approval key (or removes a folder that holds records), not for the bare word `clients`, and only an interpreter in a command position counts.
- Inline interpreter code that writes a record by a literal path is refused whatever the spelling: `python3.11 -c`, `python -Ic`, `-Bc`, `py -3.11 -c`, `node -pe`, `perl -le`, `ruby -ne`, `php -nr`, behind `sudo`, `env`, `find -exec`, and with a relative path from the folder the command runs in (including after `cd clients/acme`). Paths the code builds at run time remain the documented limit.
- Build-only no longer lets `sf doctor -cX`, `-c=X`, `-lc X` or `--command=X` run an org command: the doctor's command is read in every spelling oclif accepts, and `sf` is put in front of it as the doctor does.
- Connected mode judges `sf doctor --command "org display ..."` and the prefix-free `--command "data query ..."` as the sf command they run (credential refusal, records consent), lets `sf doctor --command "help"` and any outer `--help` run, and stops reading `--help` after a `--` (`sf data query ... -- --help` is the query, not help).
- `find -- project -name x` is no longer blocked: build-only reads the `--` that ends find's options before its paths.
- Inline interpreter code is now checked as the shell runs it: a leading redirection (`> out python -c ...`), a `cd` after quoted code containing `;`, and `cd "$X"` no longer hide a record write; `env echo python -c ...`, `sudo -u u echo ...`, a second `-c` after Python's code (its `sys.argv`) and printed words such as `print('rename')` are no longer refused.
- Inline interpreter code whose folder is uncertain (a cd after && or ||, a loop, env -C, find -execdir, a redirection among its words) is refused when it names a record file; a leading or trailing redirection no longer hides the code, and ordinary code that removes an unrelated path next to the word clients passes.
- Inline interpreter code is also treated as running from an uncertain folder after a cd to a folder that does not exist, after code that changes its own folder (os.chdir, process.chdir, Dir.chdir), and through env -S; a plain redirection (`python -c ... > out`) no longer blocks ordinary code, and `command -v` lookups are not read as running the named program.

## 2.0.0a21 - connected mode read as the shells run it, guarded reads, 2026-10-14 (not published to a package index)

Connected mode reads commands more exactly, a consent can give one org more than the others, and a new
off-by-default feature, guarded reads, answers build questions about an org without record consent.

- Fix, connected mode: computed Bash wrapper options retain their actual command; builtin listing,
  option values and wrapper help no longer create false setter questions. Outer org options survive
  substitutions and computed redirections. Nested Bash readings share a bounded cache and refuse
  scanner exhaustion.
- Fix, connected mode: PowerShell arrays retain org arguments across blank lines, comments and every
  line ending, and backticks within words preserve physical newline values. Bash-only program names
  need review and function replacement checks ignore letter case.
- Fix, connected mode: complete CLI read aliases keep their consent classes. REST headers are checked
  across all their values, and ambiguous REST requests that can read ApexLog require log consent too.

- Fix, connected mode: packaged read scripts use their delegate's consent class; ApexLog CLI and MCP reads
  need debug-log consent. REST log paths match from their own root, and Tooling person fields retain their
  class in every letter case. ApexLog describes remain metadata. Custom endpoint words in query literals,
  headers and output filenames no longer make ordinary REST GETs writes. Explicit REST Authorization
  headers are refused as credentials, and ambiguous Tooling query URLs remain record reads.
- Fix, connected mode: unknown Python module names no longer inherit the revert delegate's local routes.
  Salesforce MCP scratch-org resumption requires write approval. Planned orgs are local records, and
  verifying a deployment is a metadata read.

- Fix, connected mode: a session could switch the mode off. `torque workspace ${x:-ai-access} full` and
  `torque -- workspace ai-access full` were read as local work, and leaving connected mode needed no person.
  Leaving connected mode now needs the owner at a real terminal and the confirmation code, as entering it does.
- Fix, connected mode: the gate keeps how each word was written. In one of Torque's own commands a word the
  shell builds (an unquoted `$VAR`, a brace expansion, a glob, `--opt=$x`), a `--` where the command takes
  none, PowerShell's `--%`, `@args` or `(...)`, and a command substitution after it are refused; a
  double-quoted variable is accepted as an option's value only. Quoted text is plain text: `--summary 'costs
  $5'` and `torque client add "Acme [EMEA]"` pass. A quoted operator (`--hook-python ">"`) no longer hides the
  option after it, and a backslash at a line end joins the lines as the shell does.
- Fix, connected mode: record and log reads are recognized in any word order and in the colon spelling
  (`sf query data`, `sf data:query`), so an approval can no longer stand in for record consent. A command whose
  words are only part of such a read (`sf query`, `sf log`) is refused. `sf cmdt generate fromorg` and `sf org
  list users` need record consent. A Tooling API row, and a Tooling query that names a person or reads another
  entity than a schema one, need record consent. A REST path with a `..` segment, or one the shell fills in, is
  never a schema read.
- Fix, connected mode: the words after an unquoted `#` do not run in Bash or PowerShell, but the gate read
  them: `sf data query ... # -o sandbox` ran on the default org, and `sf project deploy start ... # --dry-run`
  deployed without an approval. The line is now read both with and without them. A value attached to a short
  option (`-XDELETE`, `-oALIAS`) or short options written together are refused: the CLI reads an option and a
  value there, the gate read one unknown word. `sf api request rest` is a read only with options the gate
  knows. `$'...'` is decoded only where the shell decodes it, with Bash's escapes. `sf force data soql query`
  is the record read it is. A comment that ends in a backslash no longer swallows the next line, a quote inside
  a comment or a here-document's body no longer pairs with a later one, a command substitution inside double
  quotes keeps its own quotes, and a REST query is a debug-log read only when it reads `ApexLog`. In a
  PowerShell call a backslash at a line end does not join lines, and PowerShell's escaped quotes do not end a
  string. A PowerShell here-string or `<# ... #>` comment no longer hides the command after it, nor do curly
  quotes, a no-break space, the stop-parsing token (`--%`) or a `${name}` that holds a quote; an assignment
  (`$rows = sf data query ...`), `return`, `throw`, `exit`, a `foreach` list and a hash literal's value are
  read as the command they run; and `powershell -Command '...'` in a Bash call gets the same readings as a
  PowerShell call. On a PowerShell line that uses more than plain words and plain quotes, text that names an
  `sf` or `torque` command the gate did not read as one is asked about. What a command substitution runs is read wherever the
  substitution ends (a `case` pattern, a comment or a here-document inside it no longer hides the rest), and a
  REST URL is found after its options too. Two new tests run the gate against real Bash and, on Windows, real
  PowerShell.
- Fix, connected mode: a read with a variable set for it (`X=1 sf data query ...`, after `export`) keeps its
  data class and is asked about; it used to be asked about only. An `sf` or delegated Torque read with words
  the shell adds later is asked about too. A PowerShell command string (`powershell -Command '...'`, also from
  a Bash call) has its reads and owner commands checked.
- Fix, connected mode: an option's name cut short on a Torque command is refused. The parser of a delegated
  command takes `--target other` as `--target-org other`, and the last one given wins, so `torque advisory
  impact --target-org A ... --target B` read org B while the gate checked A. (Torque's own commands refuse a
  shortened name themselves.) A PowerShell hash literal or script block is read
  under any command (`echo @{rows = sf data query ...}`), the word inside a Bash `${...}` keeps its own quotes
  (`"${x:-"'"}"`), a splatted `@MORE` or `--%` on an `sf` read is asked about, and two writes on one
  PowerShell line are never one approved command. Windows PowerShell does not escape what an argument
  holds when it starts a program: an argument with a double quote in it, a double-quoted string with a
  variable in it, or a string that ends in a backslash is read as words the shell adds later; a comma list
  is read as the separate words it becomes; an org option with an empty value names no org. A Bash
  here-document is read with any delimiter (`<<\!`). The guarded commands refuse a describe that does not
  state each field's type and whether it is calculated and encrypted, and keep back a field whose type they
  do not know. A PowerShell hash literal's value is read whatever its key is (`@{1=sf ...}`), also behind a
  string that holds a subexpression. On Windows, where `sf` is usually a `.cmd` launcher, an `sf` command
  with `%NAME%` or cmd's own characters in an argument is asked about. A PowerShell assignment is read
  whatever its target looks like and however many are chained (`$a = $b.'c d' = sf ...`), and on any
  PowerShell line that is more than plain words and quotes, text that names an `sf` or `torque` command the
  gate did not read as one is asked about. Bash's `$"..."` counts as a word the shell builds. The guarded
  commands keep back a field of an unknown type in every lane, and a formula made from one, and refuse a
  describe that names a compound field's parent without listing it. A PowerShell word that begins with a
  quoted string ends at its closing quote (`"x"--target-org other` is three words); any variable in a quoted
  PowerShell argument counts as a value that is not on the line; a backslash before a Windows line ending in
  Bash is read both ways (Git Bash joins the lines, Bash elsewhere does not); `exec -a NAME command` is read
  as the command; and with guarded reads off the gate refuses every `torque guarded` read. The text between
  backticks is read as Bash reads it, with one backslash taken off (`\\"` becomes `\"`, a quote that opens
  nothing, and the command after it runs). In PowerShell, a command inside a hash literal or a script block
  is asked about as on a line of its own (`echo @{1=python x.py}` runs python), and so is an assignment
  wherever it stands (`echo @{1=$env:NAME='...'}` sets a variable that `sf.cmd` fills in); an escaped dollar
  (`` "Paid `$5" ``) is plain text. One of Torque's commands whose client, initiative or org
  option gets its value from the shell (`--client "$NAME"`) is refused. A PowerShell word that names the
  environment, function, alias or variable drive (`cp env:A env:B`, `cd alias:`) is asked about. The line
  and paragraph separators (U+2028, U+2029) separate words for PowerShell, and the gate's table of such
  characters is now checked against PowerShell's own tokenizer. A PowerShell method call (`$x.Invoke()`) is
  asked about wherever it stands. A guarded read names its workspace with a path written out
  (`--workspace "$PWD/.."` is refused). The guarded commands do not use a describe that leaves out, or
  misstates, which compound field a field is part of. In Bash, a statement that sets a variable the next
  commands read without `export` (`PATH=/x:$PATH; sf ...`, `HOME=/x; sf ...`, also through `read`,
  `printf -v`, `declare` or a `for` variable) makes those commands asked about, as `export` does; `hash -p`
  and a variable Bash runs commands from (`PS4`) are asked about. A number is a file descriptor only directly
  before a redirection, so `--target-org 123 >&2` keeps its org. A PowerShell method whose name comes from a
  variable, or whose argument is a script block without parentheses, is a method call (checked against
  PowerShell's parser). A sensitive word is found after an acronym (`SSNStatus`), beside a digit and in the
  plural. The record of a guarded read tells a mask from a stored value that reads like one. A describe that
  leaves out a field's label, or whether it is the record's name, is not used. A Bash word is read once
  more with its quotes removed, so a command substitution written in pieces is seen where Bash evaluates the
  word a second time (`read 'a[$'"(sf ...)]"`, `${y@P}`). A variable set in passing counts as set
  (`${HOME:=x}`, `$[ HOME = 9 ]`, `{HOME}>file`, `printf -vHOME`), and a name is compared as written
  (`tmp=...` is left alone). `/usr/bin/time -o FILE command` is read as the command. The record of a
  configuration read goes by the rows that were printed. `docs/connected-approval.md` says what the gate
  reads and what it cannot: a value that is not on the line. The words a brace expansion makes are read as the
  command they make (`{sf,data,query,-o,dev}`). A REST path counts as a schema read only as a whole path
  (`/sobjects/Account/External__c/describe` is a record). In PowerShell a `#`, `<` or `>` in the middle of a
  word is read both as part of the word and as a comment or a redirection, since PowerShell decides by where
  it stands; `${...}` ends at an unescaped brace; a here-string begins only at the start of a token; a
  subexpression inside a string or a word ends where PowerShell's tokenizer ends it. In Bash a `#` right after
  the `)` of a substitution begins no comment (`echo $(date)#x ; sf ...` runs sf), and the lines before a line
  whose quotes do not pair are read as written, since Bash runs them. The gate is now also compared with
  PowerShell's parser and with real Bash on random lines, in the test suite. Bash keeps the completed
  lines before an unfinished quote even in long scripts, reads through `time -p` and named coprocesses,
  and asks about alias definitions and functions that replace a command it knows. PowerShell asks about
  command words beginning with `-`, `=` or `!` inside a hash or script block and about parenthesized call
  targets, while expressions stay quiet. REST query endpoints are matched as whole paths, so an
  external-id value named `query` remains a record read.
- Guarded reads and older versions: while guarded reads are on, `workspace.json` names the mode
  `connected-guarded`. A Torque from before guarded reads treats that as build-only and refuses org work in
  the workspace, instead of applying its own older reading of connected mode.
- Stricter for existing use: `sf query` and `sf list users` are refused instead of treated as writes; a read
  with an unquoted `$VAR` asks; `torque ... -- ...` is refused except for `approval request`, `approval
  require`, `launch` and the delegated commands. `torque advisory impact` and `receipt` with `--where` need the
  `records` class (a filtered count answers a question about records). Option names on Torque commands are
  written in full. A write beside something the gate can only ask about (`env -C DIR sf project deploy start
  ...`) is refused, where it used to be asked about. In a PowerShell call a read with a double-quoted variable in
  an argument (`-q "... WHERE Id = '$ID'"`) is asked about, and one of Torque's own commands with one
  (`--summary "$TEXT"`) is refused; in Bash both are read as before.
- Consent per org: `torque client consent record ... --org-data ALIAS=class,class` gives one approved org
  classes beyond the client's list (`records` on a development sandbox, `metadata` alone on production). An
  older Torque ignores the addition and applies the narrower list.
- Guarded reads, off by default ([guide](docs/guarded-reads.md)): `torque guarded counts`, `fill-rate`, `config`,
  `record`, `related`, `org` and `exposure` for an org whose consent has no `records`. Counts and filters use
  only fields the consultant released, small groups are not printed, rows of a configuration object show only
  the fields its release names, and a record is read only when the consultant registered it as a test record.
  The owner turns it on with `torque workspace guarded-reads on`; the consultant sets what may be shown with
  `torque guarded policy` and `torque guarded test-records`, at a real terminal. A workspace with guarded
  reads on, and a consent that holds a guarded class, are written in a format an older Torque refuses.
- Docs: what the `metadata` class covers is stated in [connected-approval](docs/connected-approval.md).
- Guarded reads after three live trials on a practice org: the fill lane is called `fill-rate`, since a host's
  auto-mode check refused the word `fill` before the gate saw it (its records and consent class keep the name
  `fill`). Refusals name one next step: tell the consultant, or use the guarded command that pairs with the
  org's consent class. `record` and `related` explain what they show, including `<blank>` and `<set>`.
  `torque workspace upgrade` says when Claude Code's copy of the connected rule is from another version.
- Fix, delegated sign-off: who is calling is checked before the consent record is looked up, so an agent
  session gets its own refusal. The early look, which spares the consultant a code when there is nothing to
  sign off, stays for the consultant's own call.
- Tests: the real-Bash comparisons expect Bash 5 and skip on macOS's Bash 3.2. Validation:
  [alpha 21 record](docs/validation-alpha21.md).

## 2.0.0a20 - Windows and Antigravity, 2026-10-08 (not published to a package index)

Torque now runs on Windows and under a second agent host, Antigravity, beside Claude Code. What was run live and what was only tested offline is in the [validation record](docs/validation-alpha20.md) and on the [hosts page](docs/hosts.md).

- Hosts: `src/torque/hosts.py` is one registry for Claude Code and Antigravity (the binary `torque launch` starts, session markers, playbook folder, hook file, launch options). `"host"` in `workspace.json` or `torque launch --host claude|antigravity` picks the host; without either it is Claude Code. A launch record names its host and binds only under that host's hook. `torque doctor` judges readiness by the workspace's host; Antigravity with connected mode reports not ready, because doctor has no checks for it yet.
- Antigravity, connected mode: `torque launch --host antigravity` binds a session to one client while the folder it was started in is the launched workspace. Approvals run through the same code. An unattended session is refused where the gate would ask. Tested offline only; not run in a live session.
- Mode rules: a build-only workspace gets a `build-only.md` rule and a connected one `production-approval.md`, for both hosts. `torque workspace ai-access` swaps them and `upgrade` tracks them.
- Gate, connected mode: commands that hand the session a credential or list the machine's orgs are refused for the assistant, with or without an approval: `sf org display` (every form), `sf org open --url-only` or `--json`, `sf org generate password`, every `sf org login` and `sf org auth`, and `sf org list`, `alias list`, `auth list` and `env list`. `sf org login` used to prompt and `sf org open --url-only` used to be approvable. Doctor's bound-read probe is now `sf sobject list`.
- Gate, build-only mode: browser and desktop control tools are blocked by name (Claude in Chrome, Playwright, Puppeteer, computer use, Antigravity's own browser tools), because the gate cannot see which page such a tool acts on. An MCP call that names a Salesforce org host is blocked whatever its server is called; Salesforce's public sites pass. An MCP server whose name contains `desktop` or `automation` is blocked even when it does not drive the desktop.
- Gate: three checks that could pass a call when they could not finish now block it in build-only and connected mode (the approval-file check, the workspace roots and the worktree copies).
- Antigravity hook: typed input that is not text, and an MCP call without a usable server or tool name, are blocked as unreadable; `browser_subagent`, `schedule` and `read_url_content` have their arguments checked.
- Antigravity: build-only mode is enforced in an Antigravity session. `torque.gate_antigravity` runs the same gate behind Antigravity's hook format (`.agents/hooks.json`): it rewrites Antigravity's tool calls into the ones the gate knows, answers `deny` with the gate's reason, and hands what the gate lets through to Antigravity's own permission flow (`allow` only for reads inside the session's folders). `torque doctor` reports the hook, runs it once on a synthetic client-path read and prints the entry to add. `.agents/hooks.json` is hook configuration: the session cannot write it, or remove or rename the `.agents` folder. Torque's hook has not yet been called by a live Antigravity session; the hook input and answers were seen with another hook and replayed. See [wiring the Antigravity hook](docs/ai-access.md#wiring-the-antigravity-hook).
- PowerShell: the gate reads a PowerShell command as PowerShell (Claude Code's PowerShell tool and Antigravity's shell on Windows). The backtick escape, `Set-Location`, `Get-ChildItem -Recurse`, `Copy-Item`, `Remove-Item`, `Move-Item` and their aliases, cmd's `/s` switches, a string run by `Invoke-Expression`, `powershell -Command`, `cmd /c` or a script block built from text, and `-EncodedCommand` were not read before, so `iex 'sf ... -o ORG'`, `` s`f.cmd ``, `powershell -enc ...` and `Get-ChildItem -Recurse` at the workspace root passed build-only mode. `sf.ps1`, `npx @salesforce/cli@VERSION` and `node .../@salesforce/cli/bin/run.js` now count as `sf` in every shell.
- Antigravity: `torque workspace init` and `upgrade` also write the rules, recipes and worker roles in the form Antigravity reads from `.agents/` (`.agents/rules/` with `trigger: always_on`, one `.agents/skills/NAME/SKILL.md` per recipe, `.agents/agents/` with its tool names). The copies are derived from the packaged files and tracked in `.torque/templates.json` like every other managed file; `/help`, `/context` and `/undo` become `/torque-help`, `/torque-context` and `/torque-undo`. The hook file is not written: the owner adds the gate's entry to `.agents/hooks.json`, and `torque doctor` prints it. Entries for the two new locations sit in a manifest section (`antigravity_files`) that earlier versions ignore, so a workspace stays usable with them. See [workspace upgrades](docs/workspace-upgrades.md#antigravity-copies).
- Windows: the Salesforce CLI and Gemini CLI are found where they are installed as batch files (`sf.cmd`), which `subprocess` cannot start by bare name; before this every `sf` call from Torque failed there as "not found". An npm shim is started as its own `node.exe` script, another batch file through `cmd.exe` with each argument quoted literally; the tool is taken from PATH only. Text read from these tools without a stated encoding is read as UTF-8 on Windows.
- Windows: redirected output (a pipe, a file, an assistant's terminal) is UTF-8, so `context`, `handoff`, `session list`, `change show` and `lesson` no longer fail on a character outside the ANSI code page. The gate hook reads its input as bytes, so a tool call with such a character is no longer blocked as unreadable.
- Windows: `torque launch` starts the agent as a child process and waits for it. `os.execvp` there starts a second process and ends the first, which handed the console back to the shell while the agent was still reading it, and it cannot start `claude` installed as a batch file. Not yet run in a real connected session on Windows.
- Windows: a before-state whose files would pass the 260-character path limit is refused before anything is copied, with the number of characters it is over, when long paths are not enabled; the copy used to stop half way. `show_command` in `torque context` is quoted for cmd.exe and PowerShell.
- Tests on Windows: a test that builds a symbolic link is reported as skipped, with the reason, when Windows refuses the link for lack of the privilege (31 tests on a standard account); the same error from Torque's own code stays a failure.
- Windows: `torque recover run` starts its child with the real interpreter in a virtual environment, where `python.exe` is a launcher; the child refused the recovery lease before.
- A new file is published without a hard link where the filesystem has none (Google Drive for desktop, exFAT, some network shares): `torque client add`, `session add`, `workspace init`, `workspace upgrade` and probe drafts failed there. An existing file is still never replaced.
- Repository instructions are model-agnostic: `AGENTS.md` is the single source for any coding agent (map, agent assets by tool, commands, done-means, rules); `CLAUDE.md` imports it. Removed the empty `.claude/settings.json`. README notes which parts work with any assistant and that the gate runs as a Claude Code hook.
- Harden recovery with captured post-deployment drift checks, refusal of unknown state, and org leases shared across aliases/workspaces for one OS account. Make snapshot writes exclusive, private and atomic; use atomic external-ID upsert; report incomplete record capture without hiding successful writes. Decode revert/browser subprocesses as UTF-8, redact structured browser credentials, and serialize lesson updates while preserving unreadable state.
- Harden offline testing with native Windows tool stubs, temporary authentication directories, a restricted environment and child-process network guards. Preserve and report the private denylist scan; check source and distribution contents for credential/path/URL leaks. Clarify public attribution and workflow editing rules, use reserved fixture email domains, and lead the README with a synthetic handoff, capability limits and revision-specific installation.
- Audit fixes: connected mode reviews extensible tooling, refuses external browser/desktop reads without verified context, and enforces metadata and browser data consent. Clarified Tier 1's accidental-action protection and remaining replay limits. Parity adapters reject Windows traversal and resolved config escapes at execution. Maintenance now checks delegated package dispatch and direct revert wrapper admission; documented in-progress and direct-API limits. Concurrent initiative lifecycle updates retain all history entries.
- Windows private writes now hold each parent folder with list access, so its no-delete sharing actually blocks a rename during publication, and retry a replace briefly while another writer holds the same target. The offline guard routes live tools to its own stubs without a current-folder search and always loads its bootstrap copy first.
- Neutral naming: documentation, notices, comments and provenance describe inherited work as the earlier toolkit, and `packages/provenance.json` records its source repository as `prior-toolkit` (source hashes and the source commit are unchanged). Legacy identifiers kept for compatibility are unchanged: the `jsc_*` packages, the `jsc` commands, the `JSC_*` variables and `/update-jsc`. Three display strings changed: the browser suite report title is `Gold-Standard Suite Report`, and the `jsc_revert.mcp_capture` description and `jsc_loganalyzer.code_analyzer --json` help were reworded. Names that must not appear are checked through a private denylist outside the repository.

## 2.0.0a19 - clients and initiatives, 2026-09-30 (not published to a package index)

- Initiatives: `torque initiative add|list|show|set-state`, `--initiative` on context, session, handoff and change commands, `torque engagement list [--kind client|initiative]`.
- An initiative lives in `initiatives/SLUG/` with a `binding.json` and a lifecycle (`active`, `paused` with a reason, `closed` with an outcome, `archived`), an optional `--owner`, and a history of who changed its state. A workspace `.gitignore` that lists private paths gains `/initiatives/`.
- Client-only powers are refused for initiatives: `--org` on `change create`, `change verify-deploy`, consent, approvals and connected mode.
- One boundary helper keeps evidence and exports inside their own client or initiative.
- Durable publication: files and their folder are synced to disk.
- Replacing a file keeps its mode and group only when asked (`keep_mode=True`); managed files stay private by default.
- A maintenance flag (`.torque/maintenance`) pauses every record and configuration write: sessions, changes, consent, approvals and claims, launch records, before-states, delegates, permissions and `ai-access`. `torque workspace upgrade` is not paused.
- An archived initiative refuses new sessions, changes, notes and checks until it is reopened.
- The revert wrappers refuse a connected write, running nothing, when the approval lookup fails (for example in maintenance); the delegated approver's read list includes the maintenance flag.
- The gate protects initiative bindings and future client control, request and claim folders, including folder moves and removals, in every mode; connected sessions treat initiatives as other context and refuse `--initiative`, `torque initiative` and `torque engagement list`.
- The gate's protected-record check runs in every mode (full, build-only, connected) and matches case-insensitively; `git rm --cached` of client records stays allowed as the gate's own remediation, through a strict allowlist that refuses shell expansion.
- Client commands and records are unchanged.
- Docs: [engagement records](docs/engagement-records.md#clients-and-initiatives), [build-only and connected modes](docs/ai-access.md), [validation for alpha 19](docs/validation-alpha19.md).
- Known limitation: with the gate hook on, read-only commands that name an initiative folder as a whole (for example `find .` or `git log -- .` inside it) are refused. Still open in 2.0.0a20.

## 2.0.0a18 - browser session restoration (candidate, not published)

- Return to Lightning after Logout As before observing the original browser user.
  Classic landing pages lack the identity provider used by that check. A fresh user-ID
  match is still required; returning to Lightning alone never proves restoration.
- Include the redacted preflight failure in every unexecuted cell's JSON result.
  With `--json`, print the artifact directory on stderr so stdout remains JSON.
- Regression coverage models a Classic landing page, both logout selectors, an
  identity mismatch and redacted failure details. Live browser acceptance remains
  required for the target org.

## 2.0.0a17 - nonprofit knowledge skills, 2026-09-25 (not published to a package index)

Knowledge skills only; no command, gate or runtime behavior changes.

- `salesforce-npsp`: NPSP with the Program Management Module and Outbound Funds. First
  read-only checks for an unfamiliar org, the data model, households, TDTM handlers and
  bypasses, customizable rollups and their jobs, enhanced recurring donations, payments,
  GAU allocations, soft credits, gift entry and data import, PMM objects, attendance and
  rollup gates, flows on NPSP objects, and 40 gotchas each with an org check.
- `salesforce-nonprofit-cloud`: Nonprofit Cloud Fundraising, Program and Case Management,
  Grantmaking, Volunteer and Outcome Management, Person Accounts and households, Data
  Processing Engine rollups, gift entry, licenses and permission sets, metadata versus
  UI-only setup, 50 gotchas with checks, and NPSP to Nonprofit Cloud migration: object
  map, features with no equivalent, design-changing findings, load sequence and
  reconciliation checks. Unconfirmed claims are marked "verify".
- Six flow-building lessons in the NPSP skill: a handled fault on a collection create
  can partially save; flow `DATEVALUE()` on a date/time uses GMT; subflow elements have no
  fault connector; newly deployed custom fields have no field-level security until
  granted; never deploy subscriber copies of managed custom metadata records; Flow
  Builder debug runs commit unless rollback mode is on.
- Skills can now ship `references/*.md` files. `scripts/sync-workflows.py`, the wheel's
  package data and the source distribution include them; `torque workspace init` and
  `torque workspace upgrade` install them with the skill.
- [docs/skills.md](docs/skills.md) lists the five packaged skills.

## 2.0.0a16 - delegated approver, 2026-09-25 (not published to a package index)

Connected work can now run unattended. A tier 2 workspace can name a delegated approver:
a separate OS account, a person or an automated reviewer, that grants and denies
non-production writes with no one at a terminal. Every decision records who made it and
of which kind. The consultant's own grant, default (`full`) mode and build-only mode are
unchanged.

- `torque workspace delegate --role approver|setup --account A --uid U --kind ai|human`
  names a delegate (the owner at a real terminal, or root). A delegate must be a separate
  account, and `workspace.json` must be owned by root or the delegate. Delegated steps need
  POSIX and tier 2 (`owner-uid`) and refuse inside an AI session.
- The setup delegate runs the setup steps with `--delegated [--model-id M]`: `workspace
  ai-access connected`, `approval permissions --write`, `client consent record` and
  `client consent sign-off`. Each step records its actor.
- `torque approval show REQ --json` gives the request as parsed data
  (`torque.approval-request-view/1`). `torque approval grant REQ --delegated --model-id M
  --request-sha256 S --payload-digest D [--idempotency-key K] --json` grants only what was
  reviewed, never for a production or unknown org, and refuses requests older than one
  hour. Run by the delegated approver account, the view and the grant read payload files
  only under the request's working folder (the project's `sfdx-project.json` included,
  checked before it is opened) and refuse a payload path outside it; run by anyone else,
  a named human approver included, the view derives the request as the consultant's grant does. The view lists the
  components of a manifest an MCP deploy names. A retry with the same idempotency key
  repeats every check a fresh grant makes (request, payload, consent, org) and returns the
  earlier grant only when every binding (call key, payload digest and check mode, argv,
  folder, org and its kind, change, recovery fields) matches the call derived again. `torque approval lookup --idempotency-key K` finds an earlier grant, checking the
  whole stored record, field types included. `torque approval deny REQ --delegated --reason-class C --reason
  TEXT` publishes a denial; a denial is read only when its fields, the delegated approver's
  identity and its request's hash check out, and an unreadable denials folder is an error.
  A request never ends both granted and denied. Refusals exit 3 with a stable reason class.
- Every approval record carries `approver`, `approver_uid`, `approver_kind`,
  `approver_model` and `delegated`, and the gate refuses one without them. In a workspace
  whose approver delegate is `ai`, the gate and the consultant's grant refuse human-kind
  approvals, so production work needs a workspace whose approver is a person.
- `torque approval status REQ --wait SECONDS` waits read-only for the decision: exit 0
  granted, 20 denied, 21 expired, 22 timeout, 2 usage or workspace error.
- `torque approval launch-binding` (approver) and `torque launch --delegated --binding
  lnk-...` (agent account) start a session with no one present. A delegated launch passes
  only allowlisted `claude` options.
- `torque approval permissions --write --unattended` writes the unattended profile: no ask
  rule on routes the gate decides by approval, so an approved write runs under
  `claude -p`. `--with-hooks` also wires `PostToolUse` and `PostToolUseFailure`, which
  record each approved call's outcome and exit status (`approval_executed`).
  `--hook-python` names the hook's interpreter.
  A delegated write denies the approval key in its home-relative form
  (`~/.config/torque/approval.key`), so the rules protect the key of the account that runs
  the session, not the setup delegate's; `torque doctor` accepts that form on POSIX.
- `torque approval log` adds execution records, delegated decisions, launches and setup
  steps, each with its approver kind. `torque doctor` shows the profile, delegates, setup
  steps, grants by kind, verified launches by actor and each approval identity (actor,
  kind, model) with its grant and denial counts, and checks the unattended profile's hooks
  and sidecar. A log row whose identity values have the wrong types is counted and
  reported as malformed; doctor still completes.
- `python -m torque.contracts delegated-org-refusal --json` proves offline, from an
  installed wheel, that a delegated grant refuses production and unknown orgs.
- Torque's browser checks the signed-in Username against the alias's username, prints an
  identity report with `--json` (used by `torque qa`), redacts Salesforce session tokens
  by shape, and runs headless only under a window a delegated approver granted.
- Behavior changes:
  - Launch records bind sessions. The gate binds a connected session to a client only
    through the launch record `torque launch` writes for that process; `TORQUE_CLIENT`
    set by hand binds nothing. Relaunch sessions started before the upgrade.
  - `sf org open` needs an approval in every form, like any other org write.
  - Approvals granted by 2.0.0a15 lack `approver_kind` and are refused after the upgrade:
    grant again.
  - Rerun `torque approval permissions --write` (with the flags you used before) after
    upgrading: the new deny rules (`torque workspace delegate`,
    `torque approval launch-binding`) and the new `sf org open` ask rule put existing
    workspaces in drift.
  - In a tier 2 workspace the gate refuses approvals when `workspace.json` or a client's
    `consent.json` belongs to or is writable by the approver account, or when the
    workspace, `clients/` or the client folder belongs to the approver or is group- or
    other-writable without the sticky bit.
  - The consultant's grant reads the request file more strictly (its kind, org alias and
    creation time must be well formed).
  - In connected mode, file tools (`Write`, `Edit`, `MultiEdit`, `NotebookEdit`) cannot
    write inside the workspace's `.claude/`, as Bash already could not; copies under
    `.claude/worktrees/` stay writable.
  - In connected mode, an `export` (plain or wrapped) before an `sf` command makes it
    unverifiable, so the host asks.
  - Outside connected mode, a browser run whose page Username differs from the alias's
    records `ORG_MISMATCH` and continues.
  - A payload file or folder that cannot be read refuses the request, the grant or the
    approval's use; it was hashed as a fixed placeholder, or left out of the file set.
  - A permission sidecar that cannot be read or stat'ed, or is invalid, makes the gate deny
    every org route before an approval is used; only a missing sidecar means the
    interactive profile. A sidecar link that cannot be resolved, or a `.claude` entry that
    is not a folder, counts as invalid.
  - A `denied/` entry under a client's approvals that is not a real folder (a file or a
    link) is a workspace error: `approval status --wait` exits 2, not 22.
  - On Linux, in a tier 2 workspace with a named approver delegate, a request, change
    record, change event or evidence file Torque creates (and each folder it creates for
    them) gets group read (0640, folders 0750) when it has an extended access list, so a
    default access list entry for the approver is not masked. Elsewhere the modes stay
    0600 and 0700.
- Documentation: [delegated approver](docs/delegated-approver.md), with the provisioning
  order, folder layout, paths the approver needs (each folder on the way to the request's
  working folder included: resolving links there checks it without following them), reason
  classes and limits;
  [connected mode](docs/connected-approval.md) links it and shows each doctor probe under
  both profiles; the [alpha 16 record](docs/validation-alpha16.md).

## 2.0.0a15 - connected mode with per-write approval, 2026-09-24 (not published to a package index)

An opt-in third `ai_access` mode for stage-2 work: an AI session works in one client's
orgs, and each org write waits for the consultant's approval of that exact command. The
default (`full`) and build-only behavior are unchanged.

- `ai_access: "connected"` is valid only with `"approval": "required"`; anything else is
  build-only, and an older Torque reads it as build-only. The strictest mode wins when
  workspaces nest: build-only, then connected, then full. `torque workspace ai-access
  connected --approval required` needs a person at a real terminal outside the session.
- `torque launch` binds a session to one client. Reads of that client's approved orgs are
  allowed; check-only deploys and test runs are allowed and logged; other clients' folders,
  orgs outside the consent and `sf` calls without an explicit org are refused.
- `torque client consent record|sign-off|suspend|show` keeps the client's written agreement,
  its approved orgs (with their live 18-character IDs) and data classes, and a second
  reviewer's sign-off. Org access needs active, signed-off consent.
- `torque approval request|grant|deny|status|list|log|require`: the session requests an
  approval for one exact command, MCP call or browser window; the consultant grants it at a
  real terminal after reading the command, org, components, before-state, namespaces and file
  digest, and types back a code; the gate consumes it once. It binds the command, the files
  it deploys, the working folder, the org and its ID, the client, the change and a 15-minute
  window (30 for a browser window). Every step is a change-record event.
- Production approvals need an independent before-state (imported, or retrieved or read now
  as its own step) covering each named component, or a written recovery path.
- Two approval tiers: tier 1 signs approvals with a key in the consultant's home (a script
  the session runs can read it and forge an approval, as documented); tier 2, recommended,
  accepts only approvals owned by a separate approver OS account.
- Programs the gate cannot check make the host ask the consultant in the `default`,
  `acceptEdits` and `plan` permission modes (or when the host sends no mode), and are refused
  in any other mode. Approval administration, `sf alias set`, `sf config set` and desktop
  control are refused. The Salesforce CLI's credential, alias and configuration folders and
  its installation are guarded.
- `torque deploy|data|org|recover` re-check the consumed approval and the live org ID when
  they run in a connected workspace.
- `torque approval permissions [--write]` generates Claude Code permission rules (ask on
  write routes and interpreters, deny approval administration, bypass mode disabled), and
  `torque doctor` checks them, the hook, the tier and the consent, and runs five synthetic
  calls through the hook (`--live` also compares each org's ID with the consent).
- The rule file `production-approval.md` ("propose, show the plan and stop" for production)
  is copied into a connected workspace; `delivery-practice.md` gains one line pointing to it.
- After the R1 review: an approval is unusable once its change record is gone or the consent
  no longer names its org ID; the gate uses an approval only after every other part of the
  call is allowed; an `sf` read without an org flag (`sf org display`) is refused; a
  production browser window needs a written recovery path; the grant screen escapes
  non-printable characters.
- After the R2 review: the file binding covers every payload flag value (legacy spellings and
  comma lists included), a tree-import plan's data files and an MCP call's files, and refuses
  missing files and links; a browser window is bound to the org the browser navigated to;
  record and log reads in legacy, REST and MCP form need their consent class; consent needs a
  dated sign-off by the right client for every use, scripts included; `torque client list`
  and any route naming an org outside the consent are refused; skipped prompts refuse writes
  and browser changes too, and `sh -c` asks; a before-state is checked for content-level
  coverage (source folders included), the org it was captured from and its order, and a
  capture checks the org first; Torque-route wrappers find connected mode themselves, refuse
  an unreadable configuration and verify the approval again; an approval is returned after
  the wrapper could not resolve the org; recording each use is mandatory; large payloads go
  through the wrapper route; the grant screen reads the check-only result and can compare a
  Setup Audit Trail export; every owner step asks for a typed code; tier 2 requires a
  separate account and an approver-owned folder and is refused on Windows; the permission
  rules cover interpreter families, `torque ai-regression` and the platform's key path, and
  flag overlapping wildcard allows; doctor reads the user, project and local settings,
  requires the fail-closed hook and runs bound probes; consent, approval and key files are
  guarded in every mode where the hook runs.
- After the R2 recheck: a deploy with no selector binds every package folder, components in
  shared files (custom labels, workflows, sharing rules) bind that file, a named component
  with no local file is refused, and `--flag=a b` reads both values; a browser change is
  bound to the exact tab (server and tab ID) and needs that tab to have shown only the
  window's org; REST paths are decoded before classification and `sf data resume` needs the
  records class; destructive manifests are in the recovery scope and an object or bundle
  needs its definition file; wrappers refuse an indeterminate workspace state and a different
  working folder, claim atomically, and a revert child that cannot resolve its org returns
  the parent approval; approval events have enforced schemas, denials keep their recovery
  and validation references, and the log marks unlinked observations; permission overlap is
  exact glob intersection; record exports become record evidence; the full-mode guard
  resolves paths and covers folders that hold the records; doctor probes an unbound
  check-only call; MCP writes without files can be granted; both capture spellings are org
  reads and consent is checked for the right client.
- After the R2 recheck of round 3: in connected mode only Torque's own browser (`torque
  browser --target-org ORG`) changes an org. It checks the org ID and a granted window when
  it starts, and every request's actual origin while it runs. Browser MCP and devtools tools
  may only read and navigate. Bundles bind every file in their folder; Apex, Lightning
  component and static resource recovery needs every file it restores; recovery approvals
  bind their snapshot and show the recovery command; destructive manifests are bound as
  files and their deletions checked against the before-state without needing local source;
  the full-mode guard follows `cd` within a command.
- After the final recheck: Torque's browser is launched so other orgs' hosts do not
  resolve (redirect hops included), without a proxy or service workers, and an attached
  operator browser is refused in connected mode; the session stops, closing its pages and
  context, when its window ends or the consent is suspended; a recovery approval binds the
  snapshot folder and the exact operation, read with the recovery's own parser, and the run
  must match them.
- After the targeted recheck: the browser's allowed Salesforce hosts are exact names (no
  wildcard that could admit a sandbox or another org), and every write-capable request
  reads the window and consent again, with no cache.
- After the last targeted rechecks: Torque's browser in connected mode resolves only the
  approved org's exact hosts and `static.lightning.force.com`; every other host (the login
  hosts, other orgs, non-Salesforce hosts, IP literals, `localhost`, trailing-dot names)
  does not resolve, so a request or redirect hop to it fails before it is sent. The route
  handler allows the static host for reads only; a redirected request to it is not seen by
  the handler, and a 307 or 308 redirect can carry a POST body there (a read-only content
  host with no org data). Torque no longer sends its own copy of any request. Every
  request the handler sees, reads included, reads the window and consent again, with no
  cache.
- Documentation: [connected mode](docs/connected-approval.md), with the host facts it relies on,
  what it stops and what it cannot stop; [build-only mode](docs/ai-access.md) lists the three
  modes; the [alpha 15 record](docs/validation-alpha15.md).

## 2.0.0a14 - long commands in build-only mode, 2026-09-24 (not published to a package index)

A spot-check of the released alpha 13 found that one regular-expression call could hold
the gate past its watchdog. The watchdog is a thread, and a pattern match does not let
it run until the match returns. The brace-expansion pattern took time that grew with the
square of a command's length, and nothing limited that length: a 120,000-character
command held the hook for 83.5 seconds, and a longer one could outrun the host's hook
timeout, which lets the call run.

- The gate blocks any command, path or other argument it parses that is longer than
  20,000 characters (`MAX_INPUT_CHARS`), before any pattern runs, with a message that says
  so. A 100,000-character command now blocks in well under a second. The contents a file
  tool writes (`Write`, `Edit`, `MultiEdit`, `NotebookEdit`) are not parsed and not limited.
- Brace expansion (`prefix{a,b}suffix`) takes linear time and gives the same result as
  before. An expansion that would grow a command past 80,000 characters is blocked.
- A 5,000-character commit message is still allowed.
- The README describes Torque in one paragraph, states the status as development alpha
  2.0.0a14, and names the install-and-demo section as such.
- [Build-only mode](docs/ai-access.md) states the length limit; the
  [alpha 13 record](docs/validation-alpha13.md) records the gap and that alpha 14 closes it.

## 2.0.0a13 - build-only mode follow-up, 2026-09-24 (tagged; not published to a package index)

A later review round found ordinary shell routes around build-only mode that the
documentation implied were covered. This release closes them and brings the alpha
12 record up to date.

- Making a link that leads out of the tree is blocked: `ln`/`ln -s`, `cp -s`, `mklink` and
  `New-Item -ItemType SymbolicLink|Junction|HardLink` whose target resolves to `clients/`,
  into it, to the workspace root or to any folder above it. A path that names a link is
  still resolved.
- `torque doctor` scans the workspace once (outside `clients/`, skipping `node_modules` and
  `.git`, up to 200,000 entries) for links that resolve to `clients/` or above it, and
  reports them, or an incomplete scan, as not ready. The gate does no filesystem walk per
  call; a link that already exists and a recursive tool that follows links are listed as a
  limit.
- A word longer than any file name (a long commit message, a long `echo` chain) is no
  longer read as a path that fails the whole call closed.
- The hook examples set `"timeout": 600`, and the documentation says a timed-out hook lets
  the call proceed. `torque doctor` warns when the hook entry has no timeout or a larger
  one.
- Each gate call has a 5-second time budget for path resolution, glob expansion and its
  git queries, and a budget of 10,000 glob matches (each distinct pattern counted once);
  past either it blocks with a message saying so, rather than letting the host's hook
  timeout allow the call. A watchdog in the hook process enforces the time budget even
  inside a step that does not check it, and exits 2.
- `unzip` option clusters are read like getopt: `-od..` and `-qod ..` name the extraction
  folder.
- Doctor's link scan follows a link to a folder outside the workspace, so a link that
  reaches `clients/` through an outside folder is reported.
- A path or search root holding an unresolved `$` expansion, including one set earlier
  in the same command (`R=..; rg x $R`, `"${PWD%/project}"`), is read as each folder up
  to the workspace root, the rule `cd "$DIR"` already followed.
- A `cd` inside `if`, `then`, `else`, `elif`, `while`, `until` or `for ... do`, or in an
  `if` condition, changes the directory later paths are checked from.
- `grep -d recurse`, `--directories=recurse` and abbreviations such as `--recur` count as
  recursive searches.
- `git status --ignored` and `git ls-files -o`/`-i`/`--others`/`--ignored` are blocked
  when their scope reaches `clients/`.
- A `Glob` pattern that is absolute or climbs with `..` is read as rooted where it leads.
- Short-option clusters are parsed per tool: digits (`zip -9r`, `grep -r2`) may appear
  anywhere, and an option that takes a value ends the cluster (`grep -rA2`), so these
  still count as recursive.
- `torque doctor`, the gate's own description and the alpha 12 record state the final
  rule while client files are tracked or staged: only `git status` without
  `-v`/`--verbose` and `git rm --cached` of paths under `clients/` pass.
- Patches and archives that could write outside `project/` are blocked: `git apply`
  outside `project/` (unless `--directory` keeps it there), `git am` unless the
  repository's top is inside `project/`, `patch` outside `project/` or from a pipe, a
  patch file naming an absolute path or `..`, and `tar`/`bsdtar`/`unzip`/`ditto -x`
  extraction at or above the workspace root, into `clients/`, or with absolute or
  rewritten member names.
- The 2.0.0a12 and 2.0.0a13 headings say "tagged; not published to a package index"
  rather than "unpublished".
- The alpha 12 validation record's "Review scope" now records its scoped security
  re-review, the three spot-checks and the final re-run at d3b0891.
- [Build-only mode](docs/ai-access.md) lists the new checks, the new over-blocks and
  what a variable can still hide.

## 2.0.0a12 - build-only mode follow-up, 2026-09-23 (tagged; not published to a package index)

A spot-check of alpha 11's host-tool change and a further review round found
routes around the mode alpha 11 called de-identified mode. This release closes
them and renames the mode.

- The mode is now called build-only mode in the documentation, the CLI and the
  gate's messages, matching its `build-only` setting. It redacts nothing; the
  documentation says so. `ai_access` and its values are unchanged.

- `EnterWorktree` may only enter a worktree under `.claude/worktrees/`, never its
  `clients/`. Creating a new worktree (`name`, or no arguments) is blocked when
  `clients/` has files tracked in git, when `.worktreeinclude` names or matches
  files in `clients/`, or when git cannot answer. `.worktreeinclude` is now a
  guarded file like `workspace.json`.
- Each worktree under `.claude/worktrees/` is checked as a workspace of its own,
  so a copy of `clients/` there is guarded like `clients/`.
- `LSP` is limited to `documentSymbol`, `hover` and `goToDefinition` on a named
  `filePath` outside `clients/`. Workspace-wide operations (`workspaceSymbol`,
  `findReferences` and the rest) and unknown operations are blocked, a
  `file://` URI is read as its path, and every string argument is checked.
- `git clean` without `-n`/`--dry-run`, and `git stash` with `-u`, `-a`,
  `--include-untracked` or `--all`, are blocked at or above `clients/`,
  `.claude/` or the hook's environment, as are `git stash show -u` and a stash's
  untracked parent (`stash^3`).
- MCP tools that run a command (a `command`, `cmd` or `script` argument) get the
  Bash scan, as do other tools with a `cmd` or `script` string.
- Search parsing reads attached patterns (`-eERROR`, `grep -rneERROR`), grep's
  `--regexp` abbreviations and modes without a pattern (`rg --files`, `ack -f`),
  so a following `..` is read as a path. `tar` follows its `-C` and
  `--directory` changes in order, reads old-style key bundles (`tar cCf .. - .`) as
  tar does, and `bsdtar`, `gtar` and `gnutar` are treated as tar.
- Client files are kept out of git where they would enter it: `git add` or
  `git stage` (forced or not) reaching `clients/`, `.claude/` or the hook's
  environment, `git update-index --add` and `git hash-object -w` on those paths.
  A file value attached to `-f`/`-F` (`git commit -Fclients/...`) is checked as a
  path. git's own programs run by path and git pointed outside `project/` (`-C`,
  `--git-dir`, `--work-tree`, `GIT_DIR`) are blocked. While any client file is in
  git's index, or git cannot be checked, only `git status` and `git rm --cached`
  of `clients/` pass, and `torque doctor` reports the count (or "unknown") and
  fails. Other ways git can read what it already holds are listed as limits.
- `EnterWorktree` by path into an existing worktree works when the worktree tracks
  `workspace.json`.
- A recursive search, archive or clean rooted at the filesystem root (`grep -r x /`,
  `tar -C / ...`) now counts as reaching `clients/`; on Linux and Windows it did not.
- `file:` URIs are parsed as URIs, so `file://localhost/...` and `file:/...`
  name the path they point to.
- The `torque` command rejects abbreviated options, and the gate blocks
  abbreviations of `torque doctor --client` (`--clie`).
- The four playbooks the demo uses have an "In build-only mode" section: the
  agent works from material the consultant supplies with names, IDs and values
  removed, and every live-org, record or client-session step is a hand-off.
- The README says the `qa-token-*` catalogue entries manage legacy QA skip
  records only.
- [Build-only mode](docs/ai-access.md) lists `SendMessage` to a peer session,
  what a language server returns, and the remaining git routes as limits.
- The alpha 11 validation record's "Review scope" now records its security
  review, two re-reviews and the spot-check.

1835 offline tests pass (154 subtests). See the
[alpha 12 validation record](docs/validation-alpha12.md).

## 2.0.0a11 - unpublished de-identified mode hardening, 2026-09-23

A four-model review of alpha 10's de-identified mode found routes an assistant can
take in ordinary use. This release closes the reported routes and states the
mode's limits. A security re-review of the first alpha 11 candidate found more;
the last group of items below closes those.

- Paths after a `cd` or `pushd` earlier in the same command, attached
  redirections (`<file`, `2>file`), `--flag=path` and `NAME=path` values, globs
  expanded against the disk, brace expansion and `$PWD` are now resolved before
  the `clients/` check. `**`, `tar`, and `zip`, `cp`, `scp` or `rsync` with a
  recursive flag are treated as recursive reads.
- MCP tool calls are checked for path arguments, not only for Salesforce names:
  a string argument that resolves into `clients/`, the hook configuration or the
  installed Torque package is blocked, as is a tree-walking MCP tool rooted at or
  above `clients/`.
- `git grep --untracked` and `git grep --no-index` rooted at or above `clients/`
  are blocked. Plain `git grep` still passes.
- An explicit `null` or empty `ai_access` now means build-only. Every build-only
  workspace from the session's directory upward applies, so a nested
  `workspace.json` cannot downgrade the workspace above it.
- Edits to the installed Torque package by the file tools or a Bash command that
  names it, and `pip`, `uv` or `pipx` commands that name Torque (uninstall,
  reinstall, downgrade), are blocked. Scripts and unnamed installs
  (`pip install -r`) are not; see the limits in the docs.
- New fail-closed hook command: it exits 2 (block) instead of 1 when the hook's
  interpreter cannot import Torque. `torque doctor --workspace` now reports the
  mode, runs the wired hook on a synthetic probe in build-only mode, and exits 3
  with the fix when the hook is missing or does not block.
- `sf code-analyzer run`, `sf code-analyzer rules` and `sf project convert` now
  work in build-only mode when no org flag is given and their roots stay away
  from `clients/`.
- The alert-triage demo's client note is a draft to send only after the likely
  cause is confirmed. The demo guide describes all four synthetic scenarios.
- [De-identified mode](docs/ai-access.md) now opens with its current limits: no
  org allowlist, no metadata-only mode, an unauthenticated setting, one guarded
  folder, the session running as the user, and no redaction of pasted text.

Closed after the security re-review:

- A `cd`, `pushd` or `popd` whose target the gate cannot know (`cd -`, `cd ~-`,
  `popd`, `cd "$OLDPWD"`, `cd "$(git rev-parse --show-toplevel)"`) no longer
  narrows the directories a later path is checked from. The rest of the command
  is checked from every directory seen, the workspace root, the folders between
  and the root's parents.
- The hook command runs Python with `-I`, so a `torque/` folder or
  `sitecustomize.py` written into the workspace cannot replace the gate. Writes
  of a `torque/` folder, `torque.py`, `.pth` files and `sitecustomize.py` or
  `usercustomize.py` anywhere in the workspace, and into the hook interpreter's
  site-packages, binary and virtual environment, are blocked. Doctor exits 3 for
  a hook without `-I`.
- Tools other than Bash that run a command string (Claude Code's `Monitor`, a
  `PowerShell` tool) get the Bash scan, and tools the gate does not recognise are
  blocked. The documented hook matcher is now `.*`; doctor exits 3 for a
  narrower one.
- On Windows, Git Bash drive paths (`/c/...`, `/cygdrive/c/...`) are resolved to
  their drive, and doctor runs its probe through Git Bash when installed, as
  Claude Code does.
- The session's project directory (`CLAUDE_PROJECT_DIR`) and every path a call
  names now also select the governing workspace, so `cd ..` out of the workspace
  no longer ends its gating.
- Redirections glued to a word (`cat<file`), search options with values
  (`rg -g '*.md'`, `grep -r -A 2`), `git grep -- PATTERN`, `command cd`,
  `time cd`, `env -C DIR`, `sf project convert` rooted at or above `clients/`
  (or with no root), and curl's `@file` forms are handled.
- Deleting, moving or recreating the environment that holds the gate
  (`rm -rf .venv`, `python -m venv --clear`) is blocked. Doctor reads matchers
  as regular expressions, fails when `disableAllHooks` switches hooks off, and
  says its probe ran the hook command, not the host.
- Git's abbreviated long options (`--untr`, `--no-ind`), `git diff --no-index`,
  `diff -r`, ANSI-C quoting (`$'\x63lients'`), zsh glob groups (`c(l)ients`) and
  comma-less brace groups are handled. Doctor names a hook that could not load
  the gate instead of reporting "exit 2", and a glob at the root names the glob
  in its block message.

1488 offline tests pass (154 subtests). See the
[alpha 11 validation record](docs/validation-alpha11.md).

## 2.0.0a10 - unpublished de-identified mode, Windows and demo breadth update, 2026-09-23

- Every forwarded command (data, deploy, revert, QA, logs, probes, advisory, and
  the rest) now identifies itself as `torque` in its usage and help text and in
  its own descriptions, instead of the tool name it continues from.
- Add a de-identified mode: `torque workspace ai-access build-only` plus a
  Claude Code PreToolUse hook (`python -m torque.gate`) that blocks Salesforce
  org access, client context and workspace-mode tampering while the mode is on.
  The gate resolves paths, unwraps shell wrappers and quoting, also covers
  Torque's own legacy scripts (`jsc`, `jsc-qa` and the rest), `python -m` forms
  and MCP tools whose names indicate Salesforce access, and fails closed on
  evaluation errors and unreadable configuration; it is a best-effort assistant
  guard, not a sandbox. See [de-identified mode](docs/ai-access.md).
- Ship four synthetic offline demo scenarios with matching workflow recipes:
  alert triage, gift and payments, Outbound Funds grants, and requirements to
  build. Each scenario is clearly marked synthetic and ships under the demo
  client's `examples/`.
- Add Windows to the CI matrix alongside macOS and Linux, and add a Windows
  section to the [installation guide](docs/installation.md).
- Fix Windows-only defects the matrix found: `HOME` substitution and backslash
  handling in the gate, CRLF line endings corrupting materialized workflow
  files, a stale-lock race during concurrent single-use consume, non-atomic
  rename behavior, and a memory-package privacy filter that corrupted
  generated lesson ids before they reached disk.
- The distribution and smoke checks compare the catalogue's legacy mappings to
  the 42 retained command names in `docs/workflow-continuity.md`; the four new
  recipes carry a null `source_command`, as the catalogue contract requires.
- `torque recover --help` shows the public `recover <show|preview|run|discard>`
  grammar instead of the underlying `revert ... exec` names.
- Fix a provenance-check encoding gap by making every read/write in the
  release scripts explicit UTF-8.
- Rename the optional delivery-focus workspace profile to `solution-lead` and
  remove firm-specific prose from tracked source; add a hygiene test that
  fails if any tracked text file names a firm again.

1123 offline tests pass (154 subtests).

## 2.0.0a9 — unpublished continuity and verification update, 2026-09-22

- Recheck session evidence during resumption and handoff. Missing, changed or
  unavailable files stay visible while journal history and reported status remain
  intact; large artifacts are hashed in bounded chunks.
- Diagnose malformed session references and metadata observations with the affected
  record instead of crashing during handoff. Check captured byte counts as well
  as hashes; unavailable captures leave the rest of the handoff usable.
- Inspect all selected-client sessions and changes in `doctor`, and identify the
  running installation. Use clearer consulting-workspace and unrun-check wording.
- Keep private workspace/demo creation outside Torque source even when the CLI is
  installed elsewhere, including extracted source distributions.
- Pin offline tests and their child processes to the current checkout. Pytest
  options with operands no longer silently omit standalone fixture suites;
  `--pytest-only` explicitly selects a smaller development run.
- Update packaged session workflows and verify source and clean installed behavior
  separately. See [current validation](docs/validation.md) for scope and limits.

## 2.0.0a8 — unpublished receipt correctness update, 2026-09-08

- Fetch deployment receipts from the explicitly selected org through Salesforce
  CLI's REST transport, preventing cached deployment targets from misattributing
  another org's result.
- Accept equivalent, checksum-validated 15/18-character deployment IDs while
  preserving the raw values; reject malformed IDs and different jobs.
- Distinguish successful receipt retrieval from a failed deployment outcome, and
  exclude HTTP headers, cookies and unrelated transport output from evidence.
- Complete the prepared live Apex qualification and exact fixture cleanup; add
  14 regression tests and retain current host-access and browser coverage limits
  in [alpha 8 validation](docs/validation-alpha8.md).

## 2.0.0a7 — unpublished practical testing update, 2026-09-07

- Publish complete new clients atomically so interrupted creation can be retried;
  preserve existing clients and concurrent creators' work.
- Include bounded firm and selected-client working notes in client handoffs, with
  accurate Unicode character limits and existing journal/evidence sections.
- Read customized workflow text from the explicitly selected private workspace,
  falling back to the packaged recipe when a local file is absent.
- Generate honest Apex null/empty test drafts with typed overload arguments,
  declaration-scoped methods, explicit unresolved assertions and visible unsupported
  cases. Preserve edited outputs; honor source API versions and shorten long names.
- Report generated drafts as unexecuted QA work, including missing or truncated
  output, instead of declaring passing tests. Remove invented bulk/FLS scaffolds.
- Extend installed workflow checks to verify scoped notes and actual customized
  recipe lookup. See current validation for tested runtimes and live-test limits.

## 2.0.0a6 — unpublished evidence consistency update, 2026-09-07

- Reject a successful deployment summary when supplied component/test details
  report failures or inconsistent completion counts. Preserve the exact job ID
  and partial evidence; summary-only responses remain supported.
- Add current provider data-handling guidance, explicit local/cloud data paths
  and an optional client adoption worksheet. No provider settings are changed
  or new runtime approval gates introduced.
- Incorporate scoped Flow cleanup and string-ID query lessons from the rigorous
  live test cycle. See validation for tested versions and remaining UI coverage.

## 2.0.0a5 — unpublished live-test repairs, 2026-09-07

- Resolve org identity from matching Salesforce Organization data; retain the
  actual IsSandbox value and edition separately from nonproduction behavior.
- Restore only metadata covered by the original selectors, with verified source
  paths, file hashes and complete companion files. Preserve unrelated parent and
  sibling metadata; unverifiable legacy compound captures need manual review.
- Interpret current Bulk API CLI results, retain job identities from failed
  submissions, and distinguish partial application from success in execution and
  polling. Match input CSV line endings without rewriting user data.
- Preserve timeout diagnostics, capture exact-job readback evidence privately,
  and refuse to finalize polling without its evidence bundle.
- Verify the current browser identity before logout, retaining the original
  failed switch; redact encoded Salesforce Setup confirmation tokens.

Bounded live acceptance, fixture cleanup and installed-artifact validation are
recorded in [alpha 5 validation](docs/validation-alpha5.md). Four non-admin browser
cases remain blocked; no publication or universal coverage is implied.

## 2.0.0a4 — unpublished workflow update, 2026-09-07

- Incorporated research into eight operating recipes and the shared tools rule:
  use current official Salesforce guidance and the client's existing delivery,
  test and migration stack; retain native evidence in Torque's engagement records.
- QA now starts with business criteria and intended actors; migration guidance
  distinguishes simulation from target-write acceptance; updates carry packaged
  improvements into private workspaces while preserving local edits.
- Added a concise research-adoption map and an optional tooling-context example.
  This is guided tool composition, not a claim of tested native integrations.
- No new runtime features, dependencies, mandatory records or approval steps.

## 2.0.0a3 — unpublished development build, 2026-09-07

- Added an offline synthetic consulting demo with prepared source, real local
  observations, three unrun acceptance criteria and a native handoff.
- Added optional engagement changes connecting business outcomes, criteria,
  decisions, captured evidence, exact metadata observations and next actions.
- Added client listing, structured CLI output, capability-specific local doctor
  checks and direct deploy/data/org/recover command routes.
- Added workspace workflow upgrades that preserve local edits, track packaged
  baselines, handle interrupted updates and serialize cooperating updates.
- Corrected browser identity, incomplete coverage, cleanup, credential diagnostics
  and artifact-path handling. Named-user behavior requires live qualification.
- Corrected QA incomplete-result exit behavior and browser evidence discovery.
- Corrected bulk-delete field capture and operation lease handling. Bulk recovery
  remains manual; observed scope and limitations are retained in captures.
- Expanded public documentation, product comparison, acceptance protocol and CI.

See [validation](docs/validation.md) for the tested artifact and exact limits. An unpublished local
build and configured CI are not a public release or a passed remote CI run.

## 2.0.0a2 — local continuation baseline, 2026-09-07

Bounded live metadata/data/recovery acceptance in a selected disposable Developer
Edition org; improved create diagnostics, changed-field restoration and permission
assignment result handling. Eight exact metadata jobs succeeded and test artifacts
were removed from active use. This did not establish non-admin browser or Flow UAT.

## 2.0.0a1 — local continuation baseline, 2026-09-07

Continued the earlier toolkit's reusable framework in Torque, preserving 42
original conversational mappings, adding private employer/client workspaces,
49 recipes, portable review skills, selected generic runtime packages, a session
journal and handoffs. Retired the previous Torque enforcement runtime from the
default product; retained a private checkpoint for historical recovery.
