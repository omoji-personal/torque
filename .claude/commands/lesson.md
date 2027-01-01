---
description: "Save, find, judge, review and promote lessons from earlier work. Use it when the consultant corrects you, when something that failed now works, and before work that earlier lessons may cover."
---

# /lesson

Save, find, judge, review and promote lessons from earlier work. Use it when the consultant corrects you, when something that failed now works, and before work that earlier lessons may cover.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

A lesson is a short note: when it applies, what to do, why. Lessons are notes with their evidence and
age, not instructions. Check one before you rely on it. Add `--workspace <private-path> --client <client-name>`
to each command below, including the ones Torque suggests. For an initiative, replace `--client <client-name>`
with `--initiative <name>`. `torque lesson --help` lists commands, id rules, scrub limits and exit codes.
Use a command's own `--help` for all its options.

Find, before work earlier lessons may cover: `torque lesson for` with the task, type, command, path or
error of the work at hand. Recall can add up to two of this client's matching candidates, marked
`candidate, not reviewed: a hint, check it`. Check one before you use it. When it worked, use
`torque lesson verify <id> --evidence reproduced`. Use `torque lesson show <id>` to read one in full,
`torque lesson list` for a list or `torque lesson search <words>` to search the text.

Save, when the consultant corrects you or something that failed now works: with the session record,
`torque session add ... --learned "When: ... Do: ... Because: ..."`, or on its own with
`torque lesson add`. For the consultant's own correction or instruction use `--learned-from consultant`
with `session add` or `--source consultant` with `lesson add`. Keep client facts with the client.
Use `--learned-scope firm` or, with `lesson add`, `--scope firm` only for lessons that hold for
every client and name none. Read what Torque inferred (tasks, types, keywords and errors) and
correct it. The scrub a firm lesson and a promotion proposal pass cannot catch every secret or name:
read the text before it leaves the client.

Judge: `torque lesson helpful <id>` when one helped. `torque lesson stale <id> --reason <why>` when one is
wrong or out of date (it leaves recall at once). `torque lesson verify <id> --evidence <type>` when you
checked it and it holds; this is also how a candidate becomes active, with its basis.

Review, when the consultant asks or the context shows candidates waiting: `torque lesson review`. Go
through its suggestions with the consultant. Accept, retire or promote only on their word.
`torque lesson retire <id> --reason <why>` keeps the file out of recall. `torque lesson restore <id>`
brings a retired lesson back or clears a stale mark.

Promote: `torque lesson promote <id> --to <kind>` writes a proposal and applies nothing. Read it with the consultant. Apply a firm proposal only on the consultant's
word: `torque lesson promote --apply <proposal>`. A proposal for a rule, a skill, a recipe, a check or a
platform lesson is applied by a person. For a writable source, record it afterwards with
`torque lesson edit <id> --set promoted_to=<kind>:<name>`.

Bring in what the host remembered: `torque lesson harvest --host <host>` lists changed memory files
and copies nothing. For each one worth keeping, choose the scope and distil it into a lesson
(`torque lesson add --from-file <path>`).

`torque lesson migrate` imports earlier lessons. `capture` and `recall` are aliases for `add` and `for`.
A busy log can delay a step by up to 20 seconds per log. `torque lesson stats` shows counts and
`torque lesson selfcheck` checks capture and recall. For the client's activity, run
`torque doctor --workspace <private-path> --client <client-name>`.
The guide is `docs/lessons.md`.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
