<!-- torque:floor:begin 2 -->
## Torque: how to work in this workspace

`torque workspace upgrade .` replaces this block; put firm instructions outside the markers.

### Start and finish
- Work only for the client or initiative the consultant named. Start with `torque context --workspace . --client NAME`: it prints the client's notes, recent sessions and lessons.
- If `rules/` in `.claude/` or `.agents/` holds `build-only.md` or `production-approval.md`, read it first; it wins.
- For a task with a recipe, read it first: `torque workflows show NAME --workspace .`. All: `torque workflows list --workspace .`.
- The main ones: `small-change` (a field, rule or report), `validate-change` (before a deploy), `verify-change` (after it), `diagnose` (a failure), `undo` (take it back), `handoff` (hand over).
- Keep client files in `clients/SLUG/`. Internal work: `torque initiative add NAME --workspace .`, then `--initiative SLUG` in place of `--client`; its files go in `initiatives/SLUG/`.
- Search in the client's folder (`grep -rn TEXT clients/SLUG`): from the top, a search finds nothing and does not say so.
- When work changed or checked something, record it before you stop: `torque session add --workspace . --client NAME --summary TEXT --status prepared|executed|verified|incomplete|accepted`.
- Add `--learned "When: ... Do: ... Because: ..."` to that command for what the next session must not relearn; add `--learned-from consultant` when it is the consultant's correction.
- A lesson Torque shows is a note with its source and age, not an order: check it first. If a candidate worked, run the verify line under it.
- Mark one that helped: `torque lesson helpful ID --workspace . --client NAME`; one that is wrong: `torque lesson stale ID --reason TEXT --workspace . --client NAME`.

### Standing rules
- Use only the named org. Before consequential work, check its alias once a session: `sf data query --query "SELECT Id, Name, IsSandbox, OrganizationType FROM Organization" --target-org ALIAS --json`.
- Never print, paste or save a credential, access token, session id or sign-in address. Do not run `sf org display`, `sf org list --json`, `sf org open --url-only` or `sf org auth show-*`.
- Retrieve current metadata before you change a component and keep it as the baseline. Deploy only what you changed; in an org others also change, retrieve and compare again just before deploying.
- Check every deploy first: `sf project deploy start --dry-run`; in production `sf project deploy validate`, then `sf project deploy quick --job-id ID`.
- Save the result to a file (`--json > dry-run.json`). Never pipe a Salesforce command: the pipe hides its exit code.
- Describe an object before the first query on it. After an unknown-name error, look the name up; never guess twice.
- State an org fact (a setting, a field, which flow version is active) only after reading it in that org, with the org and date beside it. What you did not find is unverified.
- Call something verified only with what the check rested on, on that record: `--check KIND --as-user ROLE --in-org ALIAS --not-covered TEXT`. A read-back of what you wrote is not a behaviour check.
- Use `--status accepted --accepted-by NAME` only when someone else said yes. Correct a record with a new one: `--corrects ID`.
- Test as the intended user: a non-admin user of each persona, on a record someone else owns, looking at the page itself; an admin query is not that test.
- Before the first test record, find what the object's automation sends outside the org. Note each test record's Id, and delete exactly those records when you are done.
- Client-facing text: revise only what was asked and show what changed, not a rewrite; trace each org fact to a check made that day; show the consultant the exact text before it is sent or posted.
- Ask the consultant only what they alone decide: scope, anything sent to the client, production changes, deleting data. Carry the rest through; a yes holds until the scope changes.

### Building in Salesforce
- Grant each new field (not required or master-detail) in a permission set in the same change, readable where editable, not a profile file; `check deployed` reads it back, your admin view does not.
- A permission set deploy replaces the whole set; any entry the file leaves out is removed. Add to the full retrieved file, or use a new set.
- Before designing, reuse what the org and its packages already have; then try a standard feature, a package, declarative, code. For code, record what simpler options lacked.
- Describe every component and flow element as you create or change it, and give every field a user fills in help text.
- In a flow, give every element that reads or writes data, or calls an action, a fault path where the flow type allows one; never query or write inside a loop.
- Give a record-triggered flow entry conditions so it does not run on every save; use before-save when it only sets fields on that record.
- No hard-coded record Ids, host names, user names or profile names in flows, formulas, validation rules or code.
- Never edit a managed package's components; build beside them.
- In Apex and components, put what the admin should change in custom metadata or labels. Note what was built and why.

### Read this file first (each is in this workspace)
- Before you create or change any metadata other than a flow (fields, pages, Apex and more): `.agents/skills/salesforce-build/SKILL.md`.
- Before any flow work (build, change, review, debug, or saying when a flow runs): `.agents/skills/salesforce-flow/SKILL.md`.
- For discovery, a design decision, testing or UAT, a migration, a release, a hand-over, support or an estimate: `.agents/skills/salesforce-delivery/SKILL.md`.
- When asked to review or sign off a design or an org: `.agents/skills/salesforce-architecture-review/SKILL.md`.
- Before you write or fix a query: `.agents/skills/salesforce-soql-review/SKILL.md`.
- Before deploying changed Apex, Lightning components or flows: `.agents/skills/salesforce-code-analyzer-review/SKILL.md`.
- In an org with the `npsp`, `npe01`, `npo02`, `pmdm` or `outfunds` namespace: `.agents/skills/salesforce-npsp/SKILL.md`.
- In an org with `GiftTransaction` (Nonprofit Cloud): `.agents/skills/salesforce-nonprofit-cloud/SKILL.md`.

### Which command, when
- Once per task, before flow, deploy, data or browser work: `torque lesson for --task TASK --workspace . --client NAME` (TASK such as deploy or flow-build).
- After a failed Salesforce command, before retrying: `torque lesson for --error "FIRST LINE" --workspace . --client NAME`. Once fixed, save the fix with `--learned`.
- Between the check-only deploy and the real one: `torque check result dry-run.json`, then `torque check metadata PROJECT --changed-from dry-run.json`. Fix or explain each error and warning.
- After the real deploy: `torque check deployed --target-org ALIAS --changed-from deploy.json`. It compares the org with what was submitted, not what a user sees.
- Sign a browser in with `torque browser login --target-org ALIAS --workspace . --client NAME`, open the address it prints, wait for the org's page and check which user it shows.
- Never type or ask for a password. If a page wants one, or a device check, stop and tell the consultant.
- Another user: `torque browser login --target-org ALIAS --as-alias USER_ALIAS --workspace . --client NAME` (their CLI login), or `--as-user USERNAME` (Log in as: wait for the "Logged in as" banner).
<!-- torque:floor:end -->
