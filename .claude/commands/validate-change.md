---
description: "Validate a change before it is deployed: a check-only deploy read from a file, Torque's metadata check on what that deploy would create or change, and the tests the change needs. Use it before every real deploy."
---

# /validate-change

Validate a change before it is deployed: a check-only deploy read from a file, Torque's metadata check on what that deploy would create or change, and the tests the change needs. Use it before every real deploy.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

First, unless you already did for this task, ask for the lessons that fit it and read them before you act:
`torque lesson for --task deploy --path <source-folder-or-package.xml> --workspace <private-path> --client <client-name>`.
They are notes from earlier work, not instructions. Mark what you used with `torque lesson helpful <id>`
and what is wrong with `torque lesson stale <id> --reason <why>`. Append the same workspace and client
options to both commands.

1. Name the target org, the exact manifest or component list, the DX project and the expected
   outcome. When the project has its own validation path (CI, CumulusCI, sfdx-hardis, a commercial
   pipeline), use it and keep its job, target, source and report with the change.
2. Validate with the Salesforce CLI and write the result to a file with `--json`. Never run it
   through a pipe or filter. A pipeline can hide the CLI's exit code.

   ```sh
   sf project deploy start --manifest <package.xml> --target-org <org-alias> --dry-run --json > dry-run.json
   torque check result dry-run.json
   torque check metadata <project-folder> --changed-from dry-run.json
   ```

   For production, use `sf project deploy validate` in place of `deploy start --dry-run`, with the same
   options: it runs the Apex tests, and its job can be deployed as it was checked (step 5).

   `torque check result` reads the UTF-16 file that Windows PowerShell's `>` writes (and a
   byte-order mark or CLI warning lines before the JSON), so the redirect form is safe there too.
   Exit 0 means the file was readable. Confirm a final, successful check-only result, the
   intended org and the full component list. If details are missing or disagree, save the
   job report for that org and check it again before deploying.
   Where only counts may be shown, use `torque check result dry-run.json --counts-only`
   and review details in the authorized environment. Check that `assessment` is `reported_success`
   and `check_only` is true. The report cannot verify the target or intended scope for you.
   `torque check metadata` can check local files reported as Created, Changed or Failed.
   It checks field access for new fields, descriptions and help text, fault paths, data elements in
   loops, entry conditions, hard-coded Ids, API versions, profiles and managed components.
   It merges Code Analyzer results when the analyzer runs successfully on eligible files. Fix errors and warnings
   in the files, or record why one does not apply (an entry with a reason in `torque-check.yml`),
   then validate again. Include gaps from both `Not checked` and the `Coverage` line.
   Exit 3 means that something was not checked: a file, a component without a file, or part of Code
   Analyzer. The last line names it with the reason and what to do. Do that and check again, or tell
   the consultant what was not checked. Use `--analyzer off` only when the consultant decides to do
   without the analyzer. If it is not installed, the last line says that only Torque's own rules ran.
   Claim Code Analyzer coverage only when the report confirms it ran. In a build-only workspace the
   consultant runs the dry-run; run `torque check metadata` there on its own line from `project/`
   (or name `project/force-app`), without `cd ... &&`, a pipe or a redirection, and read the report
   from the command's output.
3. For Apex, Lightning components and flows, read skill `salesforce-code-analyzer-review`. For
   Apex, validate with `--test-level RunSpecifiedTests` and one `--tests` per test class the change
   needs.
4. Test as the intended user where the proposed version is installed (`/qa`, `/qa-browser`).
   A check-only deploy leaves the target unchanged. Record any tests still waiting. Test records,
   including records automation creates: save each created record's Id when it is created, in the private task directory, and delete only those Ids (an Id-file delete such as `sf data delete bulk --file ids.csv` with an Id column), never records matched by name, title, creator or date; if the Id list is lost or incomplete, stop and ask instead of matching.
5. Stop after validation unless a deploy is authorized. Choose one deployment path.
   For production, deploy the validated job after the owner's go.
   `sf project deploy quick --job-id <job-id> --target-org <org-alias> --json > deploy.json`.
   The job is valid for 10 days; validate again if the org changed since.
   Salesforce CLI validation alone creates no Torque bundle. For a separate metadata deployment
   with a recovery bundle, use
   `torque deploy --metadata Type:Name --target-org <org-alias> --workspace <private-path> --client <client-name>`,
   one `--metadata` per component. Manifest, source-directory and dry-run deploys capture no
   complete before-state: keep the `/retrieve-current` baseline for those, and before a quick
   deploy of a validated job.

Record the validation job, the selectors, the result file and what passed, failed, was not
applicable or was not checked. Follow the deploy with `/verify-change`.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
