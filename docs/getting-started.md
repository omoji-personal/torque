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
It retrieves the current metadata first and keeps that copy as the baseline.

The files need a Salesforce project. Make one in the client's folder and go into it (an older
Salesforce CLI calls the command `sf project generate`):

```sh
cd clients/sample
sf template generate project --name tier
cd tier
```

The field goes in `force-app/main/default/objects/Account/fields/Tier__c.field-meta.xml`:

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

Its access goes in `force-app/main/default/permissionsets/Membership_Staff.permissionset-meta.xml`:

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

The check-only deploy goes to a file, never through a pipe, which would hide its exit code.
`check result` puts the validation on one screen. `check metadata` checks only what the
validation reports as created or changed. The two files above pass; it would report a field
without a grant, a missing description or help text, and a profile in the change. Fix each
error and warning, or record why one does not apply, then validate again ([checks](checks.md)).

## 5. Deploy, then check what landed

```sh
sf project deploy start --source-dir force-app --target-org sample-sandbox --json > deploy.json
torque check deployed --target-org sample-sandbox --changed-from deploy.json --as-permission-set Membership_Staff
```

`check deployed` reads the org and compares each component with the source you submitted:
`same` means everything the file specifies is in the org (containment, not byte equality);
`different`, `unexplained-additions` and `partly-compared` are not `same`, so read the listed
properties before calling the deploy verified ([checks](checks.md)). It also says which
permission sets grant the new field. It does not show what a user sees. For a deploy that
keeps a recovery snapshot, deploy through Torque instead, one component per `--metadata`:

```sh
torque deploy --workspace ../../.. --client sample --target-org sample-sandbox --metadata CustomField:Account.Tier__c
```

## 6. Test as the membership user

Go back to the workspace folder:

```sh
cd ../../..
torque browser login --target-org sample-sandbox --workspace . --client sample
```

It prints a local address; the agent opens it in its browser tab, and the command reports that
the tab was sent to the org (event `sent`); it cannot see the tab, so the agent waits for the
org's page and checks which user it shows. No password is typed and the sign-in address is
never shown. A login page means the sign-in failed; a "Change Your Password" or device check
page needs you. To test as a membership user rather than as yourself, authorize that user's
alias in the CLI once and add `--as-alias` ([browser sign-in](browser-sign-in.md)):

```sh
torque browser login --target-org sample-sandbox --as-alias sample-member --workspace . --client sample
```

Look at the page as that user, on a record someone else owns.

## 7. Record the work and what it taught

```sh
torque session add --workspace . --client sample --summary "Tier picklist and Membership_Staff deployed to sample-sandbox" --status verified --check rendered --check read-back --as-user "membership staff user" --in-org sample-sandbox --not-covered "mobile layout" --evidence clients/sample/tier/deploy.json --learned "When: a new field on Account. Do: ship the permission set in the same deploy. Because: the field is invisible without it."
```

`--check`, `--as-user`, `--in-org` and `--not-covered` say what "verified" rests on; without them
the command saves the record and prints a hint naming what was not stated. Use
`--status accepted --accepted-by NAME` only when someone else said yes, and correct an earlier
record with a new one that has `--corrects ID`. `--learned` saves a lesson with the record. When the consultant corrected the agent, add
`--learned-from consultant`; that lesson is active at once.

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
