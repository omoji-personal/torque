---
description: "List available operation snapshots and their actual recovery state."
---

# /revert-show

List available operation snapshots and their actual recovery state.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

Use the selected client and explicit org:

```sh
torque recover show --org <org-alias> --limit 20 --workspace <private-path> --client <client-name>
```

Report snapshot ID, operation, capture time, status and the automatic recovery indicator.
For `?`, check the preview for a partial restore or manual steps and report any unreadable snapshots.
`torque recover show --help` explains its limits. To trace the chain, read `parent_snapshot_id`
in `/revert-preview` and follow each parent until none is listed.

Do not print raw recovery values into shareable output. Use `/revert-preview` for
a specific candidate, `/revert` for an authorized restoration, and `/revert-discard`
to mark a bundle abandoned without deleting it.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
