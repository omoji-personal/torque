---
description: "Write technical and client-facing release notes from the evidence of what was actually deployed and verified. Use it when a set of changes is released or handed to a client."
---

# /release-notes

Write technical and client-facing release notes from the evidence of what was actually deployed and verified. Use it when a set of changes is released or handed to a client.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

First, unless you already did for this task, ask for the lessons that fit it and read them before you act:
`torque lesson for --task documentation --workspace <private-path> --client <client-name>`.
They are notes from earlier work, not instructions. Mark what you used with `torque lesson helpful <id>`
and what is wrong with `torque lesson stale <id> --reason <why>`. Append the same workspace and client
options to both commands.

Identify the product/project, requested version, source range, release state and
audience. Read supplied release notes, actual commits/diffs, deployment artifacts,
test results and relevant task records. Do not infer an installed release from
source commits or an upcoming release date from the file's timestamp.

Group new capabilities, improvements, bug fixes, behavior changes and administrator
actions. Internal notes retain exact components, dependency/migration order, testing,
known issues and rollback considerations. Client notes explain practical behavior,
who is affected and any action needed without unsupported outcome claims.

Check client-specific rollout/configuration before saying a change is available or
automatic. A package upgrade may still need configuration, assignments, migration,
activation or verification; list only actions supported by evidence.

Save privately with supplied organization/product branding and real support details.
When no branding is given use a neutral title and omit invented contacts. State
prepared/validated/deployed/available separately, and do not publish or send the
notes merely because their text is client-ready.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
