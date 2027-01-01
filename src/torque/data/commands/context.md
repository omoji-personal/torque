---
description: "Load the selected client's configuration, recent sessions, change records and lessons from earlier work. Use it at the start of client work and whenever the client changes."
---

# /context

Load the selected client's configuration, recent sessions, change records and lessons from earlier work. Use it at the start of client work and whenever the client changes.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

```sh
torque context --workspace <private-path> --client <client-name> --json
```

Read `where_things_stand` first. Use `more_command` for omitted sessions and `show_command` for
truncated change history. For cut or missing notes, check the paths in `notes_files`.
`torque context --help` lists the options. Even in JSON, each notes file is limited to 65,536 characters.
Read the client and firm lessons in `lessons`. Use the `torque lesson for` command in
`lessons.commands.query` for the task. Then read the requirements,
decision notes and change files the output points to, only as far as the present task needs.

Summarize the engagement, intended org, active change, known constraints and next step. Recheck
what drifts: the org behind the alias, current metadata, installed tools, deployment state. A
selected alias states intent; the identity check says where an operation will actually go.

The output also lists change summaries. For the current change,
`torque change show <change-id> --workspace <private-path> --client <client-name> --json`
returns its criteria, failed checks, decisions, metadata observations and next steps.

When the user switches client, select the new one explicitly and keep the other client's
records out of tool inputs.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
