# Updating a workspace's packaged workflows

After installing a newer Torque version, refresh an existing private workspace:

```sh
torque workspace upgrade /path/to/private-workspace --check
torque workspace upgrade /path/to/private-workspace
```

The first command previews changes without writing files or creating a lock file.
The second applies updates to unchanged defaults and adds missing packaged files.
Both use the bundle in the installed Torque package; neither downloads anything
or contacts Salesforce or an AI provider. The summary gives counts and lists changes
and conflicts. For conflicting local edits it shows how to compare or keep a file.
`--json` gives the full report. Ordinary conflicts leave exit 0, so read `conflicts`.
Bad input can give exit 2. A failed hook update gives exit 3.

Only packaged Markdown files in these locations participate:

- `.claude/commands/`, `.claude/rules/`, `.claude/skills/`, `.claude/agents/`
- `.agents/skills/` (a separate copy of the packaged skills)
- `.agents/rules/`, `.agents/agents/` and one `.agents/skills/NAME/SKILL.md` per recipe:
  the [Antigravity copies](#antigravity-copies)

Client and initiative folders (configurations, evidence, state, sessions) and
profiles remain outside this updater's scope. Other locally added workflow files
also remain untouched. Two root files are changed. A `CLAUDE.md` that an earlier
version wrote and nobody edited asked the model to read `AGENTS.md`; it is replaced
by the `@AGENTS.md` import (`update`), because with both files present Claude Code reads
only `CLAUDE.md`. An edited `CLAUDE.md` is kept; when it does not import `AGENTS.md`,
the report says so under `claude_md`. In `AGENTS.md`, only the Torque block changes
([below](#the-torque-block-in-agentsmd)).

## The Torque block in AGENTS.md

Codex and Antigravity read `AGENTS.md`. Claude Code reads it if `CLAUDE.md` imports it.
Torque keeps a block of at most 60
lines in it, between `<!-- torque:floor:begin N -->` and `<!-- torque:floor:end -->`, where
`N` is the block's version: where to start and how to record work, the standing rules, the
Salesforce build practice, and which skill to read and which command to run for which work.
Everything outside the two markers is yours; put firm instructions there, or in `profile.md`.

| Your `AGENTS.md` | What `upgrade` does (report key `floor`, one line in the summary) |
| --- | --- |
| Holds the current block | Nothing (`current`); the summary says nothing. |
| Holds an older version, or an edited block | Replaces the text between the markers (`replaced`, `edited`); every byte outside them is kept. |
| Has no markers | Appends the block at the end (`appended`); your text above it is unchanged. |
| Is the unchanged text an earlier `init` wrote | Replaces the whole file with the current text (`legacy`). |
| Is missing | Writes the current text (`added`). |
| Has a marker without its pair, two blocks, nested markers, or the end before the begin | Changes nothing (`damaged`); the line says which, and to leave one begin and one end marker or remove both. |

When the upgrade adds or replaces a block beside your own instructions, it points them out.
For a current block, see `floor.own_text` in `--json` or run `torque doctor --workspace PATH`.
Read your instructions together with the block once and settle anything
of yours that contradicts it. Torque does not try to merge them. The block takes the file's line endings. `--check` reports the same without writing;
`--diff` and `--accept` do not touch `AGENTS.md`. `torque doctor --workspace PATH` reports
the block's version and whether it matches the package. It estimates which hosts load it.
With `CLAUDE.md` present, doctor checks for the import. Without it, a `CLAUDE.md` higher
up can affect direct loading. Doctor counts up to and including 32 KiB for Codex.

## What the result means

| Action | Behavior when applying |
| --- | --- |
| `current` | Already matches the installed default and recorded version. |
| `adopt` | Matches the installed default; record its hash and version. |
| `add` | Install a missing packaged file. This also restores a deleted default. |
| `update` | Replace a previously recorded default whose local bytes remain unchanged. |
| `customized` | Keep a local edit of a file whose packaged text has not changed since it was recorded. Nothing to merge, so not a conflict. |
| `renamed` | Move a Claude Code recipe to its new name (see [Claude Code copies](#claude-code-copies)). |
| `preserve` | A conflict: an edit of a file whose packaged text also changed, a local file Torque never recorded, or a file that changed during this run. It is kept. |
| `retired` | No longer in the installed bundle; leave the file and its previous record alone. |

The JSON includes per-file actions, counts, and `conflicts` with reasons and
suggestions. `applied: false` in a check result means the action is only proposed.
An applied `adopt` updates tracking, without rewriting the workflow. A conflict
does not stop unrelated default updates.

Torque ignores line ending changes and a leading UTF-8 byte order mark when
comparing managed text. A default saved with CRLF by Git or a Windows editor
still takes packaged updates. Torque writes packaged defaults with LF. A
rollback restores the original bytes.

In a build-only workspace the upgrade also adds the gate hook when it is missing, for
Claude Code and Antigravity (`--no-hook` skips this). In a full workspace it only reports
a missing hook; `torque workspace ai-access full --path PATH` adds it
([ai-access](ai-access.md#setting-the-mode)). In both, a Claude Code gate entry that Torque
wrote in shell form is converted to exec form for the same interpreter; an entry you wrote
yourself is left as it is.

### When the gate still runs an older Torque

The gate hook names the Python it runs with. If you install a new version in another place, the
workspace's hook goes on running the old one, whatever `torque --version` says. `torque workspace
upgrade`, its `--check`, `torque workspace ai-access` and `torque doctor` say so and name both
versions. Point the hook at the version you are using now with:

```sh
torque workspace upgrade /path/to/workspace --move-hook
```

This runs the normal upgrade too. In hook entries Torque wrote, `--move-hook` changes the
interpreter. For your own entries the message names the interpreter. In a connected workspace
the owner updates the hooks with
`torque approval permissions --write --with-hooks`. If you installed the new version over the old
one, as `uv tool` and `pipx` do, there is nothing to move.

The `.torque/templates.json` manifest records the last installed or adopted
packaged SHA-256 hash and Torque version for each managed file. A local edit
keeps its prior baseline; the updater never records the edit as a new packaged
default. New workspaces record their matching defaults during initialization.

Older workspaces without a manifest can use the same command. Matching files
are adopted, missing files are installed, and different files remain unmanaged
local customizations. The updater does not infer a baseline from the workspace's
age or from a similarly named workflow.

## Claude Code copies

Claude Code answers `/help`, `/context`, `/status`, `/security-review` and `/undo` itself.
A project skill of the same name replaces a built-in command in a terminal session, but
not an alias: `/undo` stays an alias of `/rewind`, a checkpoint rewind that does not touch
an org. So those five recipes are installed as `.claude/commands/torque-NAME.md`
(`/torque-help`, `/torque-context`, `/torque-status`, `/torque-security-review` and
`/torque-undo`), and the recipes, rules and worker roles that mention them name them that
way. `torque workflows show NAME` keeps the catalogue names.

An upgrade moves an older workspace's copies: an untouched `.claude/commands/NAME.md` is
removed once `torque-NAME.md` is installed; an edited one is moved to the new name as it
is, with its recorded base, and then shows as a conflict to review, because the packaged
text changed with the rename. When both names exist, an old default goes away.
For an edited old copy, identical copies merge and different copies stay for review.

## Antigravity copies

Antigravity (`agy`) reads `AGENTS.md` and `.agents/` in the working folder and never
reads `.claude/`. `torque workspace init` and `torque workspace upgrade` therefore write
a second form of the packaged rules, recipes and worker roles, derived from the same
packaged files (`src/torque/antigravity.py`), so nothing is generated by hand:

| Packaged file | Antigravity copy | Difference |
| --- | --- | --- |
| `rules/NAME.md` | `.agents/rules/NAME.md` | Keeps `description` or uses the heading or name. Default `trigger: always_on`. With `paths:` it gets `trigger: glob` and its globs in `globs:` (comma-separated, braces such as `*.{cls,trigger}` expanded) instead, so it loads where Claude Code would load it; one with an exclusion (`!path`), which a glob trigger cannot say, stays always on with a note at its top. A rule without a valid trigger is discarded by Antigravity. |
| `commands/NAME.md` | `.agents/skills/NAME/SKILL.md` | Header `name` and `description`; the skill is also the `/NAME` command. `$ARGUMENTS` is replaced by a sentence, because the typed text arrives as the message and is not expanded. |
| `agents/NAME.md` | `.agents/agents/NAME.md` | A `tools:` list in Antigravity's tool names, `mainAgent: false`, `subagent: true`. No list gives all seven tools. Unknown names drop out. If none match, four read tools remain. |

Antigravity answers `/help`, `/context` and `/undo` itself, so those three recipes are
installed as `/torque-help`, `/torque-context` and `/torque-undo`. A recipe without a
`description` gets no copy. Antigravity's rules page names the `glob` trigger; the `globs:`
field name and its comma-separated form are not confirmed in a live Antigravity session, and
no packaged rule is path-scoped yet.

The copies are tracked in the same `.torque/templates.json` manifest, by their
workspace path, with the same actions as every other managed file. Their
`packaged_source` names the packaged file they come from, followed by
`(Antigravity copy)`. An existing workspace gets them as `add` on its next upgrade. A
file already at one of these paths with other content, for example one generated by a
local script, is a `preserve` conflict and is left alone; delete it to take the packaged
copy, or keep it with `--accept`. A copy Torque installed and a local script later
rewrote is `customized` while its packaged text is unchanged.

Torque up to 2.0.0a19 rejects a manifest whose `files` names `.agents/rules/` or
`.agents/agents/`. Entries for those two locations are therefore kept in a separate
`antigravity_files` section with the same shape, which those versions ignore, so a
workspace can be used with both. If such a version rewrites the manifest it drops that
section; the next upgrade with a current version adopts the unchanged copies again.

A build-only workspace also gets `build-only.md`, and a connected one
`production-approval.md`, as a rule for each host. `torque workspace ai-access` writes the
rule of the new mode and removes the old one; `upgrade` adds a missing one and keeps an
edited one. The two exceptions are listed under [mode rules](hosts.md#mode-rules).

Antigravity's hook file (`.agents/hooks.json`) gets the gate's entry from
`torque workspace init`, `torque workspace ai-access full|build-only`,
`torque approval permissions --write --with-hooks` in connected mode, and from an upgrade
of a build-only workspace where it is missing; see
[wiring the Antigravity hook](ai-access.md#wiring-the-antigravity-hook).
In every mode an upgrade renews the entry Torque wrote before 2.0.0a29, so that it refuses a
call by itself when the gate cannot start. An entry you wrote stays as it is.
Without it, build-only mode is not enforced in an Antigravity session, and in full mode
nothing keeps its tools from changing consent, approval and control records; `torque doctor`
says so.
The formats above were observed with Antigravity CLI 1.3.1 on Windows; no Antigravity
session is part of the automated tests. Antigravity 1.4.9 still lists those seven names among
its tools when a session starts (seen 2026-10-28), although its calls name the file tools
`read_file`, `write_file` and `edit_file`. Worker roles keep the names seen working; a worker
that lists the new names has not been tried.

## Reading the selected workspace's workflow

From the private workspace, use `torque workflows show qa --workspace .` to read the
copy the workspace's host runs, including preserved customizations: its local
`.claude/commands/qa.md` for Claude Code, or `.agents/skills/qa/SKILL.md` when
`workspace.json` names `"host": "antigravity"`. For a recipe the host installs as
`torque-NAME`, that copy is read first, then `NAME` of a workspace not yet upgraded. A
missing local recipe falls back to the packaged reference, with the names that host uses. The existing `TORQUE_WORKSPACE`
selection also applies; an explicit `--workspace` takes precedence. Without either
selection, the command shows the installed recipe. Catalogue `--json` output keeps
its existing metadata format. This does not contact an org or an AI provider.

The Torque block in `AGENTS.md` points agents at this command.

## Keeping a local customization

An edit of a file whose packaged text has not changed is `customized`: kept, and not
reported as a conflict. When the packaged text changes too, the file becomes a conflict.
Compare it with the packaged text, which writes nothing and takes no other option:

```sh
torque workspace upgrade /path/to/private-workspace --diff .claude/commands/qa.md
```

Merge what you want in your editor. Then either restore the exact packaged default (the
next run adopts that match), or keep your version:

```sh
torque workspace upgrade /path/to/private-workspace --accept .claude/commands/qa.md
```

`--accept` records the packaged text as the base of your file, writing only the manifest:
the file is `customized` until the packaged text changes again. It also takes a local
file Torque never recorded, and a folder (`--accept .agents`) to keep every differing
managed file in it, for example copies a local script generates. The two skill copies are
tracked independently, so changing one does not change the other.

## Upgrade without a merge (optional)

A second way beside the merge above, for a workspace with many local edits. The usual upgrade stays as it is and
still works after this one. Preview the changes first. This method can remove old defaults
and replace an older Torque block as described below.

```sh
torque workspace upgrade /path/to/private-workspace --overlay --dry-run
```

To apply the plan, run

```sh
torque workspace upgrade /path/to/private-workspace --overlay
```

The overlay takes precedence over the packaged copy. Both `overlay/` and `.torque/build/` mirror
the host folders without the leading dot. For example, `.claude/rules/x.md` has its override at
`overlay/claude/rules/x.md`. Hosts read neither folder directly.

| Local file | What `--overlay` does |
| --- | --- |
| Packaged, unmodified (matches its record or the previous build copy) | Replaced with the packaged text |
| Packaged, edited, or a different local file at a packaged path with no record | Copied to `overlay/` and kept at its host path. Other hosts' copies stay separate. |
| In the overlay | An edit to just one copy goes to the other. If both copies have different local edits, compare them before retrying. |
| Overlay deleted | An unchanged copy returns to the package version or disappears if local only. |
| Unmanaged local file | Kept |
| No longer packaged | Removed when unmodified; copied to `overlay/` and kept when edited |
| Edited Torque block in `AGENTS.md` | Kept in `overlay/floor/AGENTS-floor.md`. Without a build or overlay copy, a different version (even an edited older block) is replaced. The run snapshot keeps the old text. |
| Rules of another mode, `.claude/rules/production-approval.md`, gate hooks | Left to `workspace ai-access` and today's upgrade. The rule of the workspace's own mode is a packaged file like the others. |

Compare an edit with `.torque/build/` if the report omits the difference.
If the host file and its overlay have different local edits, the upgrade stops before
writing. Combine the edits you want in both copies, then run the upgrade again.
To take the packaged text, remove its overlay and run `--overlay` again with the host copy unchanged.
Later edits at the host path can become the new override. The manifest tracks the packaged text,
so the ordinary upgrade sees a kept edit as `customized` while that text stays the same.

Only a run with writes saves a snapshot under `.torque/overlay-runs/RUN/`. A preview or
`Nothing to write` leaves the last snapshot in place. To undo the newest saved run only, use

```sh
torque workspace upgrade /path/to/private-workspace --overlay-rollback
```

Rollback restores files unchanged since the run. A clean rollback removes that snapshot.
If it finds later edits, it lists them, leaves them alone and keeps the snapshot.
It also refuses a snapshot with links or a list of repeated or unrelated paths.
Rollback conflicts and overlay writes reported as failed give exit 3.

Without a manifest, a previous build copy can still identify an unchanged default.
Torque keeps an unrecognized file as an edit (`no record`).

## Interrupted or simultaneous updates

Files are published atomically one at a time, followed by an atomic manifest
write. The whole batch is not a single transaction. If a run fails, its error
does not mean earlier file updates were rolled back. Rerun after resolving the
filesystem problem: already installed matching files are adopted, and remaining
defaults are updated. No incomplete manifest is written. A forced stop can leave
temporary files behind. Upgrades ignore the `.torque-update-` prefix and the
short form used in deep Windows folders, `.tq` followed by eight hexadecimal digits.

A new file is published with a hard link, which cannot replace a file that appeared in
the meantime. A filesystem without hard links (Google Drive for desktop, exFAT, some
network shares) refuses the link; there Windows renames the finished file, which never
replaces an existing one, and other systems claim the name with an exclusive create and
move the finished file onto that claim after checking it is still empty and belongs to Torque.

On supported macOS and Linux systems, a short workspace-local `flock` serializes
cooperating updaters. Checks take a shared lock when one already exists; a check
without an existing lock is a read-only snapshot and can become stale. Finish
editing the workflow files before applying an upgrade: ordinary editors do not
participate in that lock. The updater rechecks content before replacement,
but an edit saved between that check and the replacement can still be lost.

The maintenance flag (`.torque/maintenance`) pauses record and configuration writes,
not this updater, so an administrator can upgrade workflows while records are paused.

Workflow and tracking paths must use real directories and regular files.
Torque refuses symbolic links and Windows directory junctions. If an editor
briefly holds a file open on Windows, the updater retries and checks for local
edits again. An invalid tracking manifest stops the update. Keep a copy while
correcting it. Torque creates private tracking directories and files with
restrictive permissions.
