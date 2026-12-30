# Lessons

A lesson is a short note from earlier work: when it applies, what to do, and why. Torque
saves lessons with the steps that already happen, finds the few that match at the point
of use, counts how they did, and helps a person review and promote them.

Lessons are notes, not instructions. Torque prints them with their source and age, and
the agent or the consultant checks them before relying on them.

## The loop in six steps

From the workspace root, replace `NAME` with a registered client. Use the lesson ID
from the capture for `ID`. This example assumes the lesson helped and is still true.

```sh
# 1. Capture, with the session record that is written anyway
torque session add --workspace . --client NAME --summary "Fixed the gift entry flow" --status executed \
  --learned "When: you compare a choice-based screen field in a flow formula. Do: compare the field to the choice resource in a decision. Because: the formula sees the label." \
  --learned-from consultant

# 2. Find again, at the start of work and before a step
torque context --workspace . --client NAME                       # the client's best lessons, and counts
torque lesson for --type Flow --task deploy --workspace . --client NAME
torque lesson for --command "sf project deploy start --metadata Flow:Gift_Entry" --workspace . --client NAME
torque lesson for --error "No such column 'Region__c' on entity 'Account'" --workspace . --client NAME

# 3. Read the lesson and mark it helpful if it worked
torque lesson list --workspace . --client NAME
torque lesson show ID --workspace . --client NAME
torque lesson helpful ID --workspace . --client NAME

# 4. Review, on a cadence
torque lesson review --workspace . --client NAME

# 5. Propose an active lesson for the firm. Stop here for a person to read the proposal.
torque lesson promote ID --to firm --workspace . --client NAME

# 6. See that it runs
torque lesson stats --workspace . --client NAME
torque doctor --workspace . --client NAME
```

Only after the consultant approves it, replace `PROPOSAL` with the path printed in step 5.
The file name uses the full lesson ID even if you entered a short ID.

```sh
torque lesson promote --apply PROPOSAL --workspace . --client NAME
```

If the lesson no longer holds, skip the helpful mark and promotion. Mark it stale instead.

```sh
torque lesson stale ID --reason "the formula now sees the value" --workspace . --client NAME
```

`torque deploy` and `torque data` print the matching lessons on stderr before the step.
A busy log can delay the step by up to 20 seconds per log. Torque looks for a lesson
about a component type the step touches (from `--metadata` members,
paths or the types the caller gives), or one whose command pattern names an option or
value of this command (`*destructive*`, `--hard-delete`, `--manifest`). A task alone or a
broad pattern ("any deploy") is not enough, and a lesson that answers an error
(`applies.errors`) waits for that error unless its own pattern names an option of the
command. When nothing qualifies, nothing is printed. `torque lesson for` is not narrowed.

## Where lessons live

Scopes are folders. One lesson is one Markdown file.

| Scope | Folder | Shown for |
| --- | --- | --- |
| client | `clients/<slug>/lessons/` | that client only |
| initiative | `initiatives/<slug>/lessons/` | that initiative only |
| firm | `<workspace>/lessons/` | every client and initiative of the workspace |
| platform | shipped with Torque (`lessons/` in the source), read-only | everyone |

Torque loads lessons and events for the selected client or initiative, the firm and the
platform. With a workspace selected, it skips other engagements when looking up paths.
Firm checks read each registration (`client.json` for name, slug and org alias,
`binding.json` for the initiative slug) to spot names in firm lessons.

A workspace root alone selects the firm and platform. Without `--workspace`, Torque
uses `TORQUE_WORKSPACE` if set. That can already select a client. With neither, only
platform lessons are available. New lessons go to the selected client or initiative.
Use `--scope firm` for a firm lesson. The platform files stay read-only.

The platform scope also holds the advisory catalogue's notes (`torque advisory`), read
through an adapter: one recall, two sources, no copy. Their ids start with `A-`. A note's
`applies` object (`tasks`, `types`, optional `errors`, as in a lesson) says what it applies
to; a note without one has its types guessed from its triggers and its tasks from its
domain and title, and answers an error through its symptom's wording. A note's
`confidence` is its evidence (`verified-live` reads as `reproduced`, `documented` as
`official-doc`, `practitioner` as `session`) and sets its source (`doc` for documented,
`harvested` otherwise). Its `updated` date is the day the catalogue entry was edited, not
a verification: it prints as `catalogue note, practitioner, updated 2026-08-01`, is
`updated` in JSON (`created` and `last_verified` stay empty), and counts only for the
recency step of the ranking.

Events (shown, helpful, stale, verified, promoted, retired, restored) are appended to
`.torque/lessons/events.jsonl` under the scope's folder: a client's events stay in the
client's folder, firm and platform events go to the workspace. An event holds a lesson
id and a time. A `shown` event also names the source, such as context, for, deploy,
data, check-metadata or advisory. It omits the lesson and command text. The reason of a stale mark and the note of a
helpful mark are kept with their event and scrubbed like a lesson of that scope. Counters
are derived from the events and are never stored in a lesson file.

## The file

```markdown
---
id: L-20261114-a3f29c0e
title: Ship field access with every new field
scope: client                  # client | initiative | firm | platform (must match the folder)
kind: pitfall                  # pitfall | works | convention | fact
state: active                  # candidate | active | retired
when: you are about to deploy a new custom field
do: grant field permissions in a permission set in the same deploy, then check as the intended user
because: a field created through the Metadata API has no field access, even for admins
applies:
  tasks: [deploy, field-build]
  types: [CustomField, PermissionSet]
  commands: ["sf project deploy *", "torque deploy *"]
  keywords: [field access, FLS]
  errors: ["No such column"]
evidence:
  - {type: reproduced, ref: "session 20261112T101500000000Z-0a1b2c3d4e5f", date: 2026-11-12}
source: consultant             # consultant | agent | doc | harvested
created: 2026-11-14
last_verified: 2026-11-14
review_by: 2027-02-14
supersedes: []
promoted_to: []
---
Optional body, about 15 lines at most: the error text, a minimal reproduction, one example.
```

- Anyone may edit the file. Torque keeps unknown keys at the top level and inside
  `applies`, including quoted keys. They stay local to this scope. A promotion
  proposal lists the omitted keys and leaves out their values.
- Torque skips unreadable files and those over 256 KiB. It ignores `README.md`.
  For all the names, use `torque doctor --workspace . --client NAME --json`.
  The terminal summary names up to five.
- `applies.commands` are patterns with `*`. A Torque wrapper and the command it runs count
  as the same command: `torque deploy` and `sf project deploy start`, `torque deploy-quick`,
  `-resume`, `-abort` and `sf project deploy quick`, `resume`, `cancel`, `torque apex run`,
  `torque package`, `torque data` and `sf data` (`torque data bulk upsert` is `sf data
  upsert bulk`).
- `applies.errors` match parts of an error in any case. `*` stands for any run of
  characters. The trimmed parts must total at least four characters. Torque treats
  the other characters literally.
- Evidence types: `reproduced`, `official-doc`, `second-occurrence`, `session`,
  `consultant-said`.

## Admission

A new lesson is saved `active` when it comes from the consultant (their correction or
instruction: `--source consultant`, `--learned-from consultant`) or carries `reproduced`,
`official-doc` or `second-occurrence` evidence. Otherwise it is a `candidate`: counted in
`torque context`, listed by `torque lesson review`, and not shown at the point of use (not
in the `torque context` block, not before `torque deploy` or `torque data`). The one
exception is an explicit question: `torque lesson for` shows up to two matching candidates
of the selected client or initiative as hints, after the active lessons (see Recall). A
firm candidate is never a hint, and a candidate never leaves its client.

A candidate becomes active on a basis such as `torque lesson verify ID --evidence
reproduced --workspace . --client NAME`. Other choices include `official-doc:URL`,
`second-occurrence` and `consultant-said`.

A repeat capture can admit a candidate on a different day from all prior evidence
and, when recorded, in a different session. Different formula groupings, argument
lists and quoted values count as separate lessons. A same-day duplicate adds no evidence,
even from the consultant. A retired lesson stays retired. Use `restore` to bring it back.

A file may be edited by hand, also to `state: active`. A client, initiative or firm
lesson counts as active only when its record carries a basis: source `consultant`, or
evidence of type `reproduced`, `official-doc`, `second-occurrence` or `consultant-said`.
Without one it is treated as a candidate: `torque lesson review` lists it under "Marked
active without a basis", `torque doctor` counts it, `promote` refuses it, and `verify`
asks for a basis. The rule is one function, `lesson.unbacked_active`.

## Capture

- `torque session add ... --learned TEXT` (repeatable), with `--learned-scope client|firm`
  (default: the selected client or initiative) and `--learned-from consultant|agent`
  (default agent). A new lesson or second occurrence links to the session. A duplicate
  adds no link. Torque writes the session first. If a lesson fails, it reports the
  problem and exits 4. Retry just the lesson with the command it prints.
- `torque lesson add [TEXT ...]` (also `capture`), with `--when`, `--do`, `--because`,
  `--title`, `--scope`, `--kind`, `--task`, `--type`, `--command`, `--keyword`, `--error`
  (repeatable), `--evidence TYPE[:REF]`, `--source consultant|agent|doc`, `--body-file`,
  `--from-file`, `--session`. Without `--when` or `--do`, Torque reads `When: ... Do: ...
  Because: ...` as those parts. Plain text becomes the body. Unless you supply a title
  or a host note supplies one, Torque takes it from the first sentence of `do`, `when`,
  the text or the body, in that order. A lone `-` reads UTF-8 from standard input.
  Torque refuses a body or note file over 256 KB of UTF-8 text after removing
  the byte-order mark and converting line endings.
- Torque infers missing tasks, types, keywords and errors from a small vocabulary (flow,
  field, permission set, validation rule, layout, Lightning page, Apex, deploy, retrieve,
  query, data load, sandbox refresh, browser, sign-in, report, integration, rollup and
  more), including error codes and known error messages the text quotes. Supply command
  patterns yourself. Check the printed guesses and correct them with
  `torque lesson edit ID --workspace . --client NAME --set applies.types=Flow,CustomField`.
- `torque lesson harvest --workspace . --host codex` lists changed Markdown files.
  The text shows up to 40. Set a different limit with `--limit N` or get the full
  list with `--json`. A scan that shows all its files records its start time for that
  host in `.torque/lessons/harvest.json`. A list cut off by the limit or a note
  that changes while Torque reads it leaves the date unchanged.
  Another `--dir PATH` or another client starts from the beginning. Use `--since DATE`
  to look back in the same folder. Choose `claude`, `codex` or `antigravity`. It copies nothing. To keep
  a note, use `torque lesson add --from-file PATH --workspace . --client NAME`.
  Even above a workspace, Torque skips other client and initiative folders.
  It recognises them in any workspace by a
  `client.json` or `binding.json` file or their location under `clients/` or `initiatives/`.
  It skips links during the walk and checks each file's resolved path before opening it.
  The output counts skipped links and other engagements. Claude Code's folder is found from the
  workspace path (`~/.claude/projects/<path with separators as dashes>/memory/`),
  Codex's as `~/.codex/memories_v2/` or `memories/`; other places need `--dir`. Where
  Codex keeps its memory in a database file (`~/.codex/memories_*.sqlite`) and no such
  folder exists, the output says so in one line: the database is not opened or read;
  export it to a folder of notes, or name one with `--dir`. For Antigravity, which keeps
  what `/learn` writes as rules and skills, the places its documentation names are read:
  `.agents/rules/*.md` and `.agents/skills/*/SKILL.md` in the workspace,
  `~/.gemini/GEMINI.md` and `~/.gemini/config/skills/*/SKILL.md`; a file Torque wrote
  there and nobody changed is left out, and the output names the places looked at.
  Antigravity's knowledge items are not documented as files and are not looked for.
  `MEMORY.md` is skipped on purpose in every host folder: it is an index of the other
  notes, not a note.

### What is refused or masked

| Scope | Refused | Masked |
| --- | --- | --- |
| every scope | credential-looking values: session and access tokens, sign-in addresses that carry one, the value of an `Authorization:` header (Basic, Bearer, Token or any scheme) and a long `Bearer` token, private keys, provider tokens, and a value after an explicit secret label (below) | email addresses, phone numbers, social security numbers, Salesforce org, user and record Ids; invisible characters are removed |
| firm | also the names, slugs and org aliases of this workspace's clients, the slugs (and so the names) of its initiatives, org Ids and org host names: My Domain, site, Visualforce and Lightning hosts, instance hosts (`na139.salesforce.com`), names under `force.com` and `documentforce.com` (Salesforce's own public hosts such as `login`, `test` and `developer` pass) | |

The same scrub runs wherever text enters a lesson or its log: `lesson add`, `session
add --learned`, `edit`, a stale reason, a helpful note, evidence references, `migrate`,
`promote` (proposal and apply). `harvest` prints a host note's line only after the same
check, and withholds it when the check would refuse it. A refusal names the class of
what was found, never the value, and exits 4.

Explicit secret labels are password, passphrase, passcode, secret, client or consumer
secret, API key, token (also access, refresh, security, session token), session id and
`sfdx auth url`. After one of them:

- an assignment (`password=...`, `password:value`, `"api_key": "..."`, `--password
  VALUE`) is refused whatever the value is made of, from four characters;
- a quoted value in prose (`The password is "..."`) is refused whatever it is made of,
  unless the quotes hold a sentence of more than four words;
- an unquoted value in prose (`the token is ...`, `password: ...`) is refused when it
  does not read as a word: six characters or more with a digit or a symbol, or twenty or
  more of anything. `The token is short-lived` and `the password is stored in the vault`
  pass.

Placeholders pass: `<value>`, `$NAME`, `%NAME%`, `{{name}}`, `****`, `...`, an
environment variable's name (`SF_PASSWORD`) and words such as `required` or `redacted`.

Identifiers. An org Id (`00D`) or a user Id (`005`) is known by its key prefix and its
length, 15 or 18 characters, whatever the rest is made of; `00DXXXXXXXXXXXX` is a
placeholder. Other record Ids have no fixed prefix, so a broader heuristic marks a 15 or
18 character token as one when it mixes three or more digits with letters and also has either
the padding zeros of a record number or a valid 18-character checksum; an ordinary
15-letter word, a short hash or a version number is left alone. In firm scope a client
name, slug or org alias of two characters is matched as registered and in capitals, on
word boundaries (`XY`, not `XYZ`); a one-character name is not matched, since it would
refuse every lesson with the word "a". A short or everyday name makes firm captures with
that word fail; the message names the class.

The scrub is a heuristic: it catches known shapes, not every secret or every name. Known
ways through, by design: an unquoted ordinary word as a password in prose (`the password
is swordfish`), a word between the verb and the value (`the password is now ...`), a
value under four characters, a secret with no label and no known token shape, a quoted
value that starts like a placeholder (`"$..."`), and anything said in an unusual way.
Firm scope knows this workspace's registered client names, slugs and aliases, not
people's names or a client's nickname. Read the text before saving a firm lesson or
applying a proposal. A direct firm save has no review prompt.

## Recall

`torque lesson for [TOPIC ...] [--task T] [--type T] [--command TEXT] [--error TEXT]
[--path P] [--limit 5] [--include-candidates] [--json]` (also `recall`).

- Matching runs over every lesson the call may read, then ranks: match strength with a
  modest bonus for nearness (the selected client's or initiative's own +2, the firm's +1),
  helpful minus stale marks, then evidence (`reproduced` or `official-doc`; then
  `consultant-said` or `second-occurrence`; then `session`), then recency in coarse steps
  (within 90 days, within 365 days, older), then scope, then id. The bonus can put a
  slightly weaker local match first. A few days matter at the age cutoffs. The best
  exact error match keeps a place. A lesson must match at least one recognised selector.
  With no recognised selector, for example a path with no known type, Torque returns
  general lessons. If nothing matches, the command suggests how to save a lesson and exits 0.
- Topic words: a word the vocabulary knows is asked as its task or type (`flow` is the
  Flow type, `dashboard` the Dashboard type, `deploy` and `report` are tasks). The other
  words are compared with what a lesson is about: its title, `when`, keywords, tasks and
  types, never its `do`, `because` or body. A word matches a whole word; a plural or
  singular ending may differ (`snapshot`, `snapshots`), nothing else (`report` is not
  `reporting`). A lesson found by words alone needs a word in its title or keywords, or two
  different words. A keyword of two or more words that the topic spells out (`custom
  settings`, `screen action`) counts as much as a type.
- Commands: an org alias (`--target-org dev-sandbox`, `-o`) is a name and is not matched. A
  lesson's command pattern that names an option or a value beyond the command's name
  (`*destructive*`, `sf project retrieve start*--manifest*`) weighs more than a broad one
  (`sf project deploy *`).
- `--path` infers types from names. For an explicit XML file other than `*-meta.xml`,
  it also looks for `<name>` entries in the first 200,000 characters. A walk skips
  linked subfolders and, with a workspace selected, other engagements. It reports
  a stop at 2,000 names.
  Underscores join a name, so `Flow:Update_Layout_Flow` names one flow.
- `--error` searches all supplied lines. It matches the lessons' error matchers and,
  for the advisory catalogue, a note whose title or symptom names the same error code or
  shares the error's wording.
- When the requested types and the lesson's types do not overlap, Torque ignores
  tasks, commands and words unless a keyword phrase matches. Errors can still match.
- The main list skips candidates by default. Hints can appear separately. Recall also
  skips retired lessons, stale lessons and those with `promoted_to` set.
- Hints: after the active lessons, `torque lesson for` shows up to two matching candidates
  of the selected client or initiative (the commonest case: an agent's own "this failed,
  then that worked"). Each is marked `candidate, not reviewed: a hint, check it` and
  followed by `If it worked: torque lesson verify ID --evidence reproduced`. Add the
  same `--workspace . --client NAME` or initiative selection to record that basis and
  activate it. With `--json` the hints are under `candidate_hints`, apart
  from `lessons`; other matching candidates are counted in `candidates_not_shown`.
  `--include-candidates` includes them in the same limit (default 5).
- Each lesson takes up to three lines. You see its ID, WHEN or title, any DO and WHY
  or a body excerpt, then scope, evidence, age and counters. With a workspace selected,
  Torque tries to log a `shown` event. A busy log can miss it. With a session ID it
  counts once per session and source. `torque context` counts once per lesson per
  local day. These counts track appearances, not whether the lesson helped.

`torque context` (and `--json`, key `lessons`) shows at most five active lessons (about
fifteen lines, read at the start of every session): the selected client's or initiative's
best, then the firm's (consultant-sourced first, each marked firm), because most standing
corrections hold for every client. The firm keeps up to two of the five places when it has
lessons and takes any the client leaves free. Then the counts for the firm and the
platform with the command to ask for more, and the candidates waiting. `torque handoff` carries the same
block. `torque advisory notes --command ... --json` is always the list of catalogue
notes; with `--with-lessons` it is an object with `platform_notes` and `scoped_lessons`
(the selected client's, the firm's and the shipped lessons; empty when no workspace is
selected). The shape depends on the option only, never on the launcher's environment.
The text output adds the scoped lessons when a client is selected.

Other packages call one function before a consequential step:
`jsc_memory.recall.for_command(command_text, *, types=(), tasks=(), paths=(), error="",
limit=3, scopes=None, via="command") -> str`. It returns the text to print or `""`, and
never raises.

## Feedback

| Command | Effect |
| --- | --- |
| `helpful ID [--note TEXT]` | counts a helpful mark unless the lesson is retired |
| `stale ID --reason TEXT [--superseded-by ID]` | removes the lesson from recall until `verify` or `restore` and adds it to a writable replacement's `supersedes` list. A private lesson cannot replace a firm or platform lesson. |
| `verify ID [--evidence TYPE[:REF]]` | clears a stale mark, dates a writable lesson and admits a candidate with a basis. For platform lessons it records only a workspace event. Restore retired lessons first. |
| `retire ID --reason TEXT` | removes the lesson from recall. Its file and any stale mark remain. You can still use `show` or `list`. |
| `restore ID` | brings a retired lesson back, or clears a stale mark |
| `edit ID --set key=value ...` | A comma-separated value replaces the list. Edit the body in the file. Use `verify`, `retire` or `restore` for state. The source stays fixed. |
| `show ID`, `list`, `search TERMS` | read; `show pending|active|archive` still lists by state |

A new id is the date and eight random characters, chosen so that no lesson this command
can read (the selected client or initiative, the firm, the platform) has it; another
client's folder is never looked into for that. Ids of four random characters from earlier
versions keep working. Every command takes the whole id, a unique start of at least four
characters after the `L-`, or the part after the date alone (`c0de1234`) or a unique
start of it: an id starts with its date, so four characters from the front are only the
year. `add` prints that short part, and `list` says it is enough. An
empty, short or ambiguous id changes nothing, gives up to ten suggestions and exits 3. A platform
lesson can be marked helpful or stale in a workspace (a stale mark holds for that
workspace) and is never rewritten there. No command deletes a lesson: `retire` keeps the
file out of sight, and a person who wants it gone deletes the file.

## Review and promotion

`torque lesson review --workspace . --client NAME` writes a report under the selected
client or initiative, or under the workspace for a firm review, as
`.torque/lessons/proposals/<date>.md`. If that file already holds other text, it is kept and
the new report goes to `<date>-2.md`, and so on. Open the path the command prints. The report lists candidates waiting, likely duplicates, lessons
past their review date, shown five times with no helpful mark or not shown in 180 days,
lessons shipped with Torque that are past their review date (a newer Torque may have
checked them again; they are never changed in a workspace),
stale marks, lessons worth promoting (helpful three times, or seen a second time) and
client lessons that could serve every client. Review leaves the lessons alone. Add the
same workspace and engagement options to the suggested commands. A lesson file may
have been edited by hand, so the report prints
each text through the same scrub as a capture: a credential-looking value withholds the
line, Ids and personal data are masked, and in a firm lesson a client's name is replaced
with a neutral word.

`torque lesson promote ID --to firm|platform|rule|skill|recipe|check [--name N]` writes a
proposal: the exact text, the destination, what the scrub replaced, the front-matter keys
Torque does not know that were left out (a wider-scope copy carries only the known keys),
the custom names (`Something__c`) in the text for a person to confirm (not refused: a
firm lesson may name fields),
and what a person must confirm. It applies nothing. `torque lesson promote --apply
PROPOSAL` performs the one promotion that stays inside the workspace, client (or
initiative) to firm. The source must still be active, have a basis and be free of stale marks.
If the source changed since the proposal, review the lesson and make a fresh proposal.
Only the text inside the lesson's matching fences is applied. Keep review notes and
separate examples outside those fences.
Torque checks the lesson text, evidence references and extra fields again. The proposal
must keep `state: active` and supporting evidence or the command exits 2, but you may
remove the evidence from a consultant's own proposal (`source: consultant`).
It then saves the firm copy and adds `promoted_to` to the source.
For a rule, a skill,
a recipe, a check or a platform lesson the proposal is the deliverable: shared and
shipped guidance is changed by a person or a pull request. For a writable source,
record the result with `torque lesson edit ID --workspace . --client NAME --set
promoted_to=rule:NAME`. Apply only on the consultant's word.

## Proving the wiring

- `torque lesson stats [--since DATE]`: captured by source and scope, events by kind,
  shown by surface, candidates waiting and the oldest one, active lessons never shown,
  and how many damaged event rows (not JSON, or a field of the wrong type) were skipped;
  a scoped `torque doctor` names that count too. A damaged row is skipped.
- `torque doctor --workspace . --client NAME` shows lessons by state for the firm and the selected client, unreadable
  files, the last capture and the last time a lesson was shown, and one line that says
  whether the loop is live (a lesson was saved or shown in the last 30 days) or idle.
- `torque lesson selfcheck` (run by doctor): in a temporary folder it writes a lesson,
  finds it again by type, by command, through the context block and through
  `for_command`, and reports pass or fail. Exit 6 on failure.

## Modes and hosts

- The commands are the same under Claude Code, Codex and Antigravity. Torque installs no
  hook for lessons: recall happens in `torque context`, in `torque lesson for`, and in
  the output of `torque deploy` and `torque data`.
- Build-only mode allows `torque lesson for [WORDS] --workspace .` with `--task`,
  `--type`, `--command`, `--error`, `--limit` and `--json`: the firm's lessons and the
  shipped ones, never a client's, and never candidates (`--include-candidates` is
  blocked there). The folder named must be the workspace itself. `torque lesson --help`
  and `torque lesson for --help` pass. Every other lesson command stays blocked there. The firm's lesson files are ordinary workspace
  files outside `clients/`.
- In maintenance (`.torque/maintenance`) lesson commands for that workspace pause except for help.
  `torque context` still shows lessons and records nothing.

## Exit codes of `torque lesson`

| Code | Meaning |
| --- | --- |
| 0 | done; also: nothing matched |
| 1 | no such lesson |
| 2 | not understood, nothing to save, or nowhere to keep it |
| 3 | the id is empty, too short or matches several lessons (up to ten suggestions) |
| 4 | refused by the scrub: a credential-looking value, or a firm lesson that names a client |
| 5 | read-only: the lesson ships with Torque |
| 6 | a check failed (`selfcheck`) |
| 7 | busy: another Torque command holds the lessons lock; run the command again |

Every command takes `--json` and never prompts.

## Writing a platform lesson

Platform lessons live in `lessons/*.md` in the Torque repository and are bundled by
`python scripts/sync-workflows.py` into `src/torque/data/lessons/`.

- `scope: platform`, `state: active`, a stable `id` (`L-YYYYMMDD-xxxxxxxx`), one file per
  lesson with a descriptive file name.
- Fully generic: no client, person, org or firm practice. `when`, `do` and `because` on
  one line each; the body holds the check.
- Evidence stated honestly: `official-doc` with the URL only where a source says it;
  otherwise `{type: session, ref: "field-reported, one org"}` and a `review_by` about
  three months out, at most eight lessons on one day. Leave `last_verified` empty until
  someone re-tests it.
- Give `applies` by hand: tasks, types, command patterns, keywords and, where the lesson
  answers an error, error matchers.

## From the earlier store

`torque lesson migrate --workspace . --client NAME` imports from `state/memory/lessons/`
and keeps the old files. Pending becomes candidate, archived becomes retired. Active
lessons without a basis count as candidates. Even on exit 0, check `problems` in
`--json` for skipped lessons.

## Limits

- Matching is by words, types, commands and error text. A lesson with poor `applies`
  values is found less often. `torque lesson stats` shows up to five active, eligible
  lessons never shown. Use `--json` for the full `never_shown` list.
- Recall reads the events log. Each recorded event adds one line.
- A stale mark and the counters live in the events log. Deleting the log clears them;
  the lessons themselves are unaffected.
- Nothing captures a lesson without being asked: no hook watches for a failure followed
  by a fix. The capture path is `--learned`, at the step that records the session.
