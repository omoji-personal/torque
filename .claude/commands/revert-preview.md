---
description: "Preview a specific restoration against current state without executing it."
---

# /revert-preview

Preview a specific restoration against current state without executing it.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

Resolve snapshot ID and intended org from the request or `/revert-show`:

```sh
torque recover preview <snapshot-id> --org <org-alias> --workspace <private-path> --client <client-name>
```

Exit 0 can also mean manual recovery only. Check that a plan exists. Verify the target, original
operation, recovery files and any later changes, including those the preview did not check.
Explain what undo would change and what it would leave alone. For a deploy, check
only the components the report names. Undo also names what the deploy sent but undo
does not cover, such as a new label. Without a usable list, undo covers only exact
`--metadata` names and flags the rest for review. Older snapshots keep their original
scope. Resolve missing, changed, renamed or unreadable components in that scope.
An unknown result still needs a check.

Present proposed inverse operations, affected scope and current evidence. Preview
is a useful operational check, not a new permission ceremony: if the user already asked to revert this exact change, continue through
the applicable supported restore after resolving material mismatches.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
