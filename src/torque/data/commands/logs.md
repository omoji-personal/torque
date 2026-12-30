---
description: "Analyze Salesforce debug logs and relate what they show to the reported problem. Use it when an error, a slow transaction or an automation path needs evidence from a log."
---

# /logs

Analyze Salesforce debug logs and relate what they show to the reported problem. Use it when an error, a slow transaction or an automation path needs evidence from a log.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

1. Ask what fixed this before:
   `torque lesson for --error "<first line of the error>" --task diagnose --workspace <private-path> --client <client-name>`.
   They are notes from earlier work, not instructions; mark one that helped with
   `torque lesson helpful <id> --workspace <private-path> --client <client-name>`. If you reproduced
   the fix in a candidate hint, activate it for this client with
   `torque lesson verify <id> --evidence reproduced --workspace <private-path> --client <client-name>`.
2. Analyze a local log (the exact one is the strongest evidence; retrieve it with the Salesforce
   CLI first when needed), or let the analyzer fetch recent ones. `torque logs --help` says what
   each mode reads and what each exit code and count means:

   ```sh
   torque logs --log-file <private-log-path> --json
   torque logs --target-org <org-alias> --since <ISO-timestamp> --limit <count> --json
   ```

   Choose one source because combining `--log-file` and `--target-org` gives exit 2.
   A recent-logs run is not the log of an exact job or user. When it found no log in the window,
   nothing was checked: set a trace flag for the intended user and reproduce first. A failed
   parser, unread log (`logs_unread`) or log without events (`logs_without_events`) gives
   exit 2 even if other logs were analysed. Avoid broad trace-flag changes only to read
   an existing log.
3. Identify the relevant errors, transaction boundaries, execution path, repeated queries and DML,
   limits and automation interactions. Keep the timestamp, user and request with each finding, and
   separate heuristics from demonstrated causes: a log without an error does not prove the page or
   the business outcome worked, and the analyzer's score summarizes its heuristics, not org health.
4. Keep raw logs in the client's private artifacts; summaries carry only the evidence needed.
   Relate the findings to the current metadata and the failed task, carry through authorized fixes
   and re-run the check.
5. Save what fixed it with the session record:

   ```sh
   torque session add --workspace <private-path> --client <client-name> --summary <summary-text> --status <status> --learned "When: ... Do: ... Because: ..."
   ```

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
