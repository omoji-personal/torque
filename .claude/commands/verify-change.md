---
description: "Verify that a deployed or configured change is in the org as intended and works for the people it is for, and record what is still unchecked. Use it after every deploy or configuration change."
---

# /verify-change

Verify that a deployed or configured change is in the org as intended and works for the people it is for, and record what is still unchecked. Use it after every deploy or configuration change.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

First, unless you already did for this task, ask for the lessons that fit it and read them before you act:
`torque lesson for --task deploy --path <source-folder-or-package.xml> --workspace <private-path> --client <client-name>`.
They are notes from earlier work, not instructions. Mark what you used with `torque lesson helpful <id>`
and what is wrong with `torque lesson stale <id> --reason <why>`. Append the same workspace and client
options to both commands.

1. Name the org, the change, its deploy job if any (query that exact job), the
   business criteria and the intended users. Existing test or pipeline evidence counts when its
   target, source, scope and date fit this change.
2. For a deployment, save the final job result as JSON. Confirm the job, target, scope and a successful
   real deploy with `torque check result <deploy.json>` and the job records. Run the comparison in
   the submitted project or add `--source-dir <folder>`. For a manual setting, go to step 3.

   ```sh
   torque check deployed --target-org <org-alias> --changed-from <deploy.json> [--as-permission-set <permission-set>]
   ```

   It reads the org and compares supported components with matching local files. It checks whether
   the latest flow version is active, looks up grants for eligible new and changed fields, and checks
   validation rule status. Name a permission set to check its field grants. Read each result.
   - `same`: everything the file specifies is in the org, and the org copy adds only defaults,
     properties Salesforce adds on save, or, for profiles, access entries the file does not name.
     This shows containment. Test the behaviour separately.
   - `unexplained-additions`: the file's content is there, but the org copy has properties Torque
     cannot explain. Open the listed properties before calling the deploy verified.
   - `partly-compared`: some access entries could not be compared (the count is shown). Check those
     entries before calling the deploy verified.
   - `different` can mean missing or changed content, extra content in a replaced definition,
     or access still granted after revocation. Check which side is right before acting.
   - `could-not-compare` or `not-in-org` gives no comparison. If the latest flow is inactive,
     check which version should run. Activate it only if intended and authorized, then recheck.

   Exit 3 means that the org could not be read, or that something in the change could not. The last
   line names it. Read it again or look at it in the org before calling the deploy verified.

   Exit 2 with "No comparable components were selected" means no org read was attempted. Check for
   missing local files, an empty result or only unchanged, deleted, failed or unsupported items.
   Confirm each deletion in the org itself.

   A grant row or a permission set entry is a grant, not a user's access. The report does not show
   assignment, what a user sees or whether the change does what was asked; the checks below and a
   test as the intended user do.
3. Then what the read-back cannot see:
   - Fields: the permission set is assigned to the intended users; other permission sources
     (groups, muting), record access, and the field on the page those users open.
   - Flows: entry, negative, fault and bulk paths as the change requires;
     `torque advisory flow --target-org <org-alias> --api-name <FlowApiName> --json` reports activation.
     Check `sources.tooling_flow_definition.active_version_id` when available. Check for missing
     or conflicting evidence before relying on it.
   - Pages: activation and assignment, then the page as the user sees it.
   - Settings and data: read back the exact keys and rows and their side effects; counts alone do
     not prove a migration.
4. Test as the intended user, not as the admin who deployed:
   `torque browser login --target-org <org-alias> --workspace <private-path> --client <client-name> --as-alias <user-alias>`.
   Open the local address in the tab. Wait for the org's page and check which user it shows
   (`/qa-browser`, `/qa-multiprofile`). Label each result with the user and the route. Test
   records, including records automation creates: save each created record's Id when it is created, in the private task directory, and delete only those Ids (an Id-file delete such as `sf data delete bulk --file ids.csv` with an Id column), never records matched by name, title, creator or date; if the Id list is lost or incomplete, stop and ask instead of matching.
5. When a change record exists, record each criterion with `torque change check` and the exact
   deploy observation with `torque change verify-deploy`; neither stands in for the other.

Fix defects found within scope and check again. Save a session entry that says what was verified,
as whom, in which org, by what kind of check, and what another user or tester still has to do.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
