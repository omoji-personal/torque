---
description: "Restore a supported captured operation and verify the resulting state."
---

# /revert

Restore a supported captured operation and verify the resulting state.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

Use `/revert-preview` for the requested snapshot against the intended current org.
Review exact scope, recovery files and intervening drift; use existing authorization
for the requested reversal. Then use the supported delegate:

```sh
torque recover run <snapshot-id> --org <org-alias> --workspace <private-path> --client <client-name>
```

If Torque stops, read the reason. See `torque recover run --help` for the options.
Check the source records and diagnose any missing evidence.
Use a scoped manual inverse only where the evidence supports it. Never add `--force` automatically.
It can overwrite later changes. An unknown metadata state still stops recovery.
In a connected workspace the restore needs the consultant's approval like any other write.

Track the restoration's own job/results and any parent snapshot chain. Verify exact
metadata/record readback and the user's intended outcome. For a deploy of new and
existing components, exit 21 can mean the saved versions were restored and the new
components remain in Salesforce. Restore-related metadata
success does not undo all downstream data or external effects. Save completed,
partial, failed and unrecovered parts explicitly in the client session.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
