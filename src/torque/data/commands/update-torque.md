---
description: "Update the Torque installation, then carry its new recipes, rules and skills into the private workspace while keeping local edits. Use it when a new Torque release is out or the consultant asks to update."
---

# /update-torque

Update the Torque installation, then carry its new recipes, rules and skills into the private workspace while keeping local edits. Use it when a new Torque release is out or the consultant asks to update.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

Identify the active distribution or checkout, installed version, source remote and
requested update target. Inspect local status/diffs before changing a source checkout.
Compare to a live configured release/remote when checking update availability;
cached remote-tracking refs alone do not establish freshness.

For an installed package, use its documented installation method and current
distribution name/version. For a source checkout, use the configured upstream and
ordinary git operations appropriate to its state; a clean fast-forward is preferred
when that is the requested update. Do not assume a private employer repository,
switch credential accounts, clear lock files, force reset, stash unrelated work,
or pull into a different clone to make the update appear successful.

Private workspace data lives outside the package; preserve it and any user-edited
configuration. Review changed command/rule semantics, dependency migrations and host
adapter updates. After installing the selected version, use the native updater to
carry its packaged workflow improvements into an existing private workspace:

```sh
torque workspace upgrade <private-path> --check --json
```

Before applying, check for your own edits between the Torque markers in `AGENTS.md`.

```sh
torque workspace upgrade <private-path> --json
```

The check previews the update. Review conflicts and compare local files with the installed
defaults. The updater keeps detected changes to recipes, rules and skills. It can replace
an older Torque block in `AGENTS.md`, including edits inside its markers, and an unchanged
legacy `CLAUDE.md`. Keep your instructions outside the block. Client records stay in place.
Verify the installed copy afterwards with local help
and a relevant offline smoke check, then explain what changed and any remaining action.
Torque has no update command of its own: the package installer or git updates the
installation, and `torque workspace upgrade` updates the workspace.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
