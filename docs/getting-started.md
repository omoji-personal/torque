# Getting started: one ticket, start to finish

This page takes one made-up ticket through Torque in the order you meet the commands. The
client (`sample`), the org alias (`sample-sandbox`) and every name are fictional; use a
sandbox your Salesforce CLI is already authorized for. Install Torque first
([installation](installation.md)). The [consulting walkthrough](../examples/consulting-walkthrough.md)
tells the same kind of story in conversation; the [offline demo](demo.md) needs no org at all.

**The ticket:** "Membership staff need a Tier picklist on Account (Gold, Silver, Bronze),
with help text, that they can see and edit."

## 1. Set up the workspace (once)

```sh
torque workspace init ../torque-private --name "My consulting workspace"
torque doctor --workspace ../torque-private --for salesforce
torque client add sample --workspace ../torque-private --org sample-sandbox
```

`init` writes a private folder with its own `AGENTS.md`. The Torque block in it is the text
Claude Code, Codex and Antigravity all load at the start of every session: the standing
rules, the Salesforce build practice and which skill or command to use when
([hosts](hosts.md)). `doctor` reports what is installed and whether each host loads that
block. `client add` records the alias only; it does not log in.

Open `../torque-private` in your agent and give it the ticket. Everything below is what the
block tells the agent to do; you can run each command yourself as well, from that folder:

```sh
cd ../torque-private
```

## 2. Resume and look for earlier lessons

```sh
torque context --workspace . --client sample
torque lesson for --task field-build --type CustomField --workspace . --client sample
```

`context` prints the client's notes, recent sessions and the lessons from earlier work.
`lesson for` asks for the ones that fit this task. A lesson is a note with its source and
age, not an instruction.

## 3. Build with the skills

Before writing a file the agent reads `.agents/skills/salesforce-build/SKILL.md` (and
`.agents/skills/salesforce-flow/SKILL.md` for any flow); every workspace has all eight
practice skills there, and Claude Code also lists them as skills. For this ticket that means: check that Account has no field with this purpose
already; a restricted picklist with a description and help text; and a permission set
`Membership_Staff` with read and edit access to the field, in the same change, no profile.
A permission set deploy replaces the whole set in the org: if `Membership_Staff` already
exists, add the entry to the full file retrieved from the org (or make a new permission set);
any entry the file leaves out is removed.

The files need a Salesforce project. Make one in the client's folder and go into it (an older
Salesforce CLI calls the command `sf project generate`):

```sh
cd clients/sample
sf template generate project --name tier
cd tier
```

If you need existing components, retrieve them into this project now. Before editing,
keep a copy of the project in `../before` (`clients/sample/before` in the workspace).

Create any missing folders. Save the field in `force-app/main/default/objects/Account/fields/Tier__c.field-meta.xml`.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<CustomField xmlns="http://soap.sforce.com/2006/04/metadata">
    <fullName>Tier__c</fullName>
    <description>Membership tier. Membership staff set it when a member joins or renews.</description>
    <inlineHelpText>Choose the tier the member signed up for.</inlineHelpText>
    <label>Tier</label>
    <required>false</required>
    <type>Picklist</type>
    <valueSet>
        <restricted>true</restricted>
        <valueSetDefinition>
            <sorted>false</sorted>
            <value>
                <fullName>Gold</fullName>
                <default>false</default>
                <label>Gold</label>
            </value>
            <value>
                <fullName>Silver</fullName>
                <default>false</default>
                <label>Silver</label>
            </value>
            <value>
                <fullName>Bronze</fullName>
                <default>false</default>
                <label>Bronze</label>
            </value>
        </valueSetDefinition>
    </valueSet>
</CustomField>
```

For a **new permission set**, save this file in
`force-app/main/default/permissionsets/Membership_Staff.permissionset-meta.xml`.
For an existing set, merge the field grant into the retrieved file and check its Account access.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<PermissionSet xmlns="http://soap.sforce.com/2006/04/metadata">
    <description>Membership staff: see and edit the membership tier on accounts.</description>
    <fieldPermissions>
        <editable>true</editable>
        <field>Account.Tier__c</field>
        <readable>true</readable>
    </fieldPermissions>
    <hasActivationRequired>false</hasActivationRequired>
    <label>Membership Staff</label>
    <objectPermissions>
        <allowCreate>false</allowCreate>
        <allowDelete>false</allowDelete>
        <allowEdit>true</allowEdit>
        <allowRead>true</allowRead>
        <modifyAllRecords>false</modifyAllRecords>
        <object>Account</object>
        <viewAllRecords>false</viewAllRecords>
    </objectPermissions>
</PermissionSet>
```

## 4. Validate, then check

From the project folder:

```sh
sf project deploy start --source-dir force-app --target-org sample-sandbox --dry-run --json > dry-run.json
torque check result dry-run.json
torque check metadata force-app --changed-from dry-run.json
```

Save the result directly so a pipe cannot hide the exit code. `check result` summarizes it.
`--changed-from` checks Created, Changed and Failed components. If you saved a baseline,
run `torque check metadata force-app --baseline ../before` to check for lost grants.
Fix or explain each error and warning, then validate again ([checks](checks.md)). Exit 3 means that
something was not checked. The last line says what, such as the Apex rules without Java, and what to do.

## 5. Deploy, then check what landed

Confirm the dry run succeeded. Choose either this deploy or the snapshot option below.

```sh
sf project deploy start --source-dir force-app --target-org sample-sandbox --json > deploy.json
torque check result deploy.json --counts-only
```

Look for `reported_success` and `"check_only": false`. If the job is pending, wait for
its final report. Use that file for the checks and evidence. Compare what landed only
after a successful deploy.

```sh
torque check deployed --target-org sample-sandbox --changed-from deploy.json --as-permission-set Membership_Staff
```

Here `check deployed` compares only Created and Changed components. Exit 0 means they
were all read, exit 3 that something could not be read.
`same` means the submitted content is there. `unexplained-additions` means it is there
with extra settings to review. Check the other results and field grants ([checks](checks.md)).
Test the user's access separately. Live tests of this command covered Developer Edition only.

To request a snapshot, replace the `sf project deploy start` line above with this command.
Deploy only once. A failed or incomplete retrieve stops a production deploy even
if the CLI exits successfully, while a sandbox can proceed with a warning and a
partial backup. A confirmed new component has no earlier version to restore.
Exit 11 can mean the deploy succeeded without a full backup, and exit 30 can mean
Torque could not save the result, so check the job before trying again.

```sh
torque deploy --workspace ../../.. --client sample --target-org sample-sandbox --metadata CustomField:Account.Tier__c --metadata PermissionSet:Membership_Staff
```

After `deploy success`, run both checks above. In place of `deploy.json`, use
`deploy-report.json` in the folder printed after `captured at`. If the first response was
already final, use `underlying-result.json` there.

## 6. Test as the membership user

Go back to the workspace folder:

```sh
cd ../../..
torque browser login --target-org sample-sandbox --workspace . --client sample
```

The agent opens the local address in its tab. `sent` confirms the redirect. Wait for the
org page and check the user. A login page means sign-in failed. Password changes and device
checks need you. To test as a membership user, authorize that user's alias once and add
`--as-alias` ([browser sign-in](browser-sign-in.md)).

```sh
torque browser login --target-org sample-sandbox --as-alias sample-member --workspace . --client sample
```

Check that the test user has `Membership_Staff`, can edit the test Account and can see
Tier on the page. If access or page setup is missing, resolve that before testing.
As that user, open the test Account someone else owns. Change Tier, save and reopen it.
Confirm the new value before recording the work as verified.

## 7. Record the work and what it taught

If you chose the snapshot option, replace `clients/sample/tier/deploy.json` after `--evidence`
with the full path to `deploy-report.json` or `underlying-result.json` from step 5.

```sh
torque session add --workspace . --client sample --summary "Tier picklist and Membership_Staff deployed to sample-sandbox" --status verified --check rendered --check live --check read-back --as-user "membership staff user" --in-org sample-sandbox --not-covered "mobile layout" --evidence clients/sample/tier/deploy.json --learned "When: a new field on Account. Do: ship the permission set in the same deploy. Because: the field is invisible without it."
```

Keep the evidence file unchanged in place. Torque records its path and hash.
Missing verification details cause a hint. Use `--status accepted --accepted-by NAME` only
after someone agrees. Correct a record with `--corrects ID`.

Exit 4 means the session was saved. Fill in the corrected lesson text in the printed
`torque lesson add` command and run only that command. A new correction with
`--learned-from consultant` starts active. A duplicate on the same day can stay a candidate.

## 8. When a command fails

```sh
torque lesson for --error "No such column 'Tier__c' on entity 'Account'" --workspace . --client sample
```

Before trying again, the agent asks whether an earlier session already met this error. Once
the fix works, it saves it with `--learned` on the next session record.

## 9. Hand over

```sh
torque handoff --workspace . --client sample
```

The next consultant, or the next session, starts from the context command of step 2 and this
hand-off.
For every command: `torque --help`, then that command's own help, such as `torque session add --help`. For the recipes and the eight
practice skills: `torque workflows list --workspace .`; read a skill with
`torque workflows show salesforce-build --workspace .`.
