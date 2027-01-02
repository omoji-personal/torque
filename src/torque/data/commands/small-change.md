---
description: "Make one small, everyday change end to end: a new field, a changed field or validation rule, a report, or \"a user cannot see X\", from the client's context to a deploy checked in the org and tested as the user. Use it for a change of a few components; larger work goes through `/requirements-to-build` and `/prep-changeset`."
---

# /small-change

Make one small, everyday change end to end: a new field, a changed field or validation rule, a report, or "a user cannot see X", from the client's context to a deploy checked in the org and tested as the user. Use it for a change of a few components; larger work goes through `/requirements-to-build` and `/prep-changeset`.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

For "a user cannot see X", find the cause first (`/security-review`): usually a missing grant in a
permission set, an unassigned permission set, a page that does not show the field, or record
access. The fix is then a small change like any other.

1. Load the client: `torque context --workspace <private-path> --client <client-name>`.
2. Ask for the lessons that fit the task and read them:
   `torque lesson for --task field-build --type CustomField --workspace <private-path> --client <client-name>`
   (use the task and type of your change: `--type ValidationRule`, `--type Report`, `--task access`).
3. Read what is there: `sf sobject describe --sobject <Object> --target-org <org-alias> --json > describe.json`
   for the object and its fields, and retrieve the components you will change (`/retrieve-current`).
4. Follow skill `salesforce-build`. Reuse what exists and choose the simplest option. Add
   a description on each component and help text on fields users fill in. For fields that take
   field permissions, include the permission set grant in the same change. Check the page users open.
5. Check the files: `torque check metadata <project-folder> --only <Type:Name>` (one `--only` per
   component). Fix each error and warning, or record why one does not apply. On exit 3, name
   what the last line says was not checked.
6. Validate from the project folder, writing the result to a file:

   ```sh
   sf project deploy start --metadata <Type:Name> --target-org <org-alias> --dry-run --json > dry-run.json
   torque check result dry-run.json
   torque check metadata <project-folder> --changed-from dry-run.json
   ```

   Read the result even on exit 0. Wait for a pending job and check its final report. Fix a failed
   validation and validate again. For production, use `sf project deploy validate` instead of the
   dry-run. Save its JSON, check it and note its job ID. Continue only after successful validation.
7. Deploy the same components once. For a sandbox, use `sf project deploy start --metadata <Type:Name> --target-org <org-alias> --json > deploy.json`
   or `torque deploy --metadata <Type:Name> --target-org <org-alias> --workspace <private-path> --client <client-name>`
   for a recovery bundle.
   In production, deploy the validated job instead, after the owner's go:
   `sf project deploy quick --job-id <job-id> --target-org <org-alias> --json > deploy.json`.
   In connected mode, follow `production-approval.md` before deploying. Select or create the change
   record and request the command without `> deploy.json`: `torque approval request --change <change-id> ...`.
   Wait for approval and run the exact approved command once. Then get the job report for step 8
   with a separate read.
8. Use this job's final JSON as `<result>` in both commands below. For a redirected deploy use
   `deploy.json`. For `torque deploy`, check the snapshot's `deploy-report.json` or, if the initial
   response was final, `underlying-result.json`. If you lack a final result, get the job report
   before continuing. Do not deploy again to get a file.
   Run `torque check result <result>`. After confirming a successful real deploy, run
   `torque check deployed --target-org <org-alias> --changed-from <result>` from the submitted project.
   Add `--as-permission-set <permission-set>` to check a field grant. Exit 3 names what was not read.
   `same` describes containment. Test the behaviour separately. See `/verify-change`.
9. Test as the intended user with `torque browser login --target-org <org-alias> --workspace <private-path> --client <client-name> --as-alias <user-alias>`.
   Open the local address in the browser and check the user's identity. With `--as-user <username>`
   instead, click Login in Setup and wait for the "Logged in as" banner. Open the page, do the
   task and save any test record's Id.
10. Record what ran and what is left in the org. Use this example only after both checks passed.
   If work is unfinished, use `--status incomplete` and list only checks you ran.

   ```sh
   torque session add --workspace <private-path> --client <client-name> --status verified --summary <summary-text> --check read-back --check rendered --as-user <role> --in-org <org-alias> --not-covered <what>
   ```

   Put "Left in the org: ..." (test record Ids, temporary settings) in the summary. `/session-save`
   has the rest.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
