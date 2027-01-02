---
description: "Explain, review or fix a flow from its active definition and its actual behavior. Use it when someone asks what a flow does, why it failed, or how to improve it."
---

# /flow-analyzer

Explain, review or fix a flow from its active definition and its actual behavior. Use it when someone asks what a flow does, why it failed, or how to improve it.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

Read skill `salesforce-flow` (`salesforce-flow/references/review.md`) first.

First, unless you already did for this task, ask for the lessons that fit it and read them before you act:
`torque lesson for --task flow-build --type Flow --workspace <private-path> --client <client-name>`.
They are notes from earlier work, not instructions. Mark what you used with `torque lesson helpful <id>`
and what is wrong with `torque lesson stale <id> --reason <why>`. Append the same workspace and client
options to both commands.

1. Locate the flow in the selected org or the supplied metadata. With org access, retrieve its
   current definition (`/retrieve-current`) and compare the active and latest versions with
   `torque advisory flow --target-org <org-alias> --api-name <FlowApiName> --json`.
   Check that each source has exactly one match and both agree. With only a supplied file,
   leave the active version unconfirmed.
2. Run `torque check metadata <flow-file> [--baseline <folder-retrieved-before-the-change>]`
   first. A baseline skips unchanged flows. Omit it for a full review. The checks can flag missing
   fault paths, data elements inside a loop, missing entry conditions, repeated updates, hard-coded
   Ids, choice fields compared to text in formulas, screen actions without a trigger and undescribed
   elements. On changed flows, matching built-in findings from the baseline show as inherited.
   Include Code Analyzer results when it ran, and name what the last line says was not checked (exit 3).
   Then read the logic for what no check sees.
3. Explain purpose, entry conditions, trigger timing, screen path, decisions, variables,
   subflows, formulas, data changes and external actions, tying each statement to an element.
4. Review bulk behavior, recursion, transaction boundaries, nulls, permissions and running
   context, naming and maintainability. Offer a simpler field, formula or before-save design only
   when it does the same job: before-save fits a flow that only sets fields on the record being
   saved with nothing depending on the saved values; after save fits work that needs the record's
   Id or changes other records. Ask for the reason to be in the flow's description.
5. Separate what the source shows from what was observed at runtime. For a fix, keep the
   retrieved baseline, edit only the elements the fix needs (never regenerate the whole flow),
   validate (`/validate-change`), test the relevant paths, deploy within the authorized scope and
   confirm which version is active afterwards.

Save the explanation, the rationale for a change, the tests and the paths not tested. For
discovery or training write plain-language steps; for an implementation give the exact elements
and the diff.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
