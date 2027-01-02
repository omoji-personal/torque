# Torque

**An open-source toolkit for planning, checking and handing off Salesforce changes with AI.**

Torque is a command-line tool and a private folder per client, for Salesforce
consultants and admins who work with an AI assistant.
Use it with Codex, Claude Code or Antigravity. It gives your assistant
Salesforce workflows to follow, checks the proposed files for common mistakes
and keeps a local record of decisions and tests. You can close the chat and
pick up the work tomorrow, even with a different assistant.

**New here?** [Start here, step by step](docs/first-run.md): no Salesforce login, no AI account, only made-up files.

[Install and demo in short](#install-and-try-the-offline-demo) · [See where Torque fits](#where-torque-fits) · [Read the test records](#test-records)

**Status** · 2.0.0a31, development alpha. [Install it in one line](#install-and-try-the-offline-demo). [What has been tested, and how](docs/validation.md).

## What would you ask Salesforce to do?

| Team | Example request | A question to keep with the work |
| --- | --- | --- |
| Sales | Remind the rep when a quote needs a follow-up. | What if the account changes hands first? |
| Customer service | Create a task when a request becomes urgent. | If someone fixes a typo, will a second task appear? |
| Nonprofit fundraising | Record how a donor wants to be contacted. | Can the right staff save that preference and see it again? |

Torque helps turn requests like these into [requirements, checks and a handoff](docs/demo.md).
In a [live test of the service example](docs/validation-alpha5.md) with synthetic
records, the Salesforce automation kept one follow-up through repeated edits.
Testing the screen as the intended user remained open.

## Try one review before you install

The service desk wants to edit **Callback Window** and keep its current access.
A Salesforce permission set is a list of access rights. Each entry below is a
grant. Both versions have two grants. Would you approve the proposal?

| Permission set | Object access | Field access |
| --- | --- | --- |
| Original | Service Request | Preferred Contact Method |
| Proposed | Service Request | Callback Window |

<details>
<summary><strong>See what Torque caught</strong></summary>

The proposal dropped access to **Preferred Contact Method** from this set.
Torque compared the files and named the missing field.

```text
warning access.permission-set-removes-grants
Deploying this file would remove 1 of the 2 grants the baseline has:
fieldPermissions Demo_Service_Request__c.Preferred_Contact_Method__c.
```

This is a shortened finding from the offline exercise below. The revised file
keeps both field grants. The warning clears. The next person still needs to
confirm who should be able to edit the fields and try it as that user.

</details>

**Why it matters.** In a [live Developer Edition test](lessons/permission-set-deploy-replaces.md)
with synthetic data, a deployment succeeded and an omitted field grant disappeared
from the permission set. That finding became a [workspace rule](floor/AGENTS-floor.md),
a [check](docs/checks.md) and a [lesson](docs/lessons.md) that comes back during
review. The local example above recreates the risk with different files.

## Where Torque fits

| Tool | What it helps you do | What Torque adds on this ticket |
| --- | --- | --- |
| [Claude Code](https://code.claude.com/docs/en/memory) or [Codex](https://developers.openai.com/codex/guides/agents-md/) | Give the assistant project instructions. | Start with Salesforce guidance, retrieve the permission set lesson and resume the recorded decision in a new session. |
| [Salesforce's skills and plugin](https://github.com/forcedotcom/sf-skills) | Build with current platform knowledge, free. The plugin stops a risky deploy. | Name the grant this file would remove. Keep the decision, the open test and the handoff for this client. [Which one for what](docs/competitive-landscape.md#what-torque-adds-to-salesforces-free-skills). |
| [Git](https://git-scm.com/docs/git-diff) | Inspect the exact XML lines that changed. | Name the grant that the proposed file would remove and explain why it matters. |
| [Gearset](https://docs.gearset.com/en/articles/1381749-how-to-deploy-a-new-custom-field-with-its-field-level-security-settings) | Compare and deploy fields and permissions together. | Review a local copy before packaging. Record whether the removal was intentional and which user still needs to test. |
| [Salesforce CLI](https://developer.salesforce.com/docs/platform/salesforce-cli-reference/guide/cli_reference_project_deploy_report.html) | Check the deployment job by ID. | Read its saved result and compare supported components with the target org. Keep user acceptance open until someone tests it. |

These tools overlap. Gearset also [flags missing related permissions](https://docs.gearset.com/en/articles/5103911-new-items-with-permissions-that-are-not-included-in-the-deployment).
Torque can run [Salesforce Code Analyzer](https://developer.salesforce.com/docs/platform/salesforce-code-analyzer/guide/code-analyzer)
on supported files and combine the findings. This is a workflow comparison.
Only the Git diff and Torque checks were run on the sample below.

## A handoff you can resume

> **Before:** “The access change is ready.”
>
> **After:** “The first draft dropped Preferred Contact Method. The revised file
> keeps it and adds Callback Window. The local warning cleared. Nothing is deployed.
> Confirm who should edit each field, then test as an editor and a read-only user.”

Record the decision once with `torque session add`. A new session can read it with
`torque context`. Another reviewer can use `torque handoff` without the original chat.
If a record cannot be read, the handoff names it. Check those warnings before relying
on a result or assuming a client has no open work.

**Does the workspace change what AI produces?** In a [small exercise](docs/validation-alpha22.md)
with Codex and Antigravity, **0 of 5** runs in an earlier Torque workspace included
a permission set grant for a new field. **11 of 11** in the updated workspace
included a grant and ran the metadata check. The Salesforce CLI was simulated.
The comparison measured file contents across two Torque versions. It did not
test effective user access or compare competing products.

| Capability | Practical limit |
| --- | --- |
| [Salesforce workflows](docs/workflow-continuity.md) and [skills](docs/skills.md) | They guide the assistant. Each outcome needs evidence. |
| [Deploy checks](docs/checks.md) | A permission set alone cannot establish a user's effective access. |
| [Recovery](docs/package-migration.md#recovery-and-local-state-safety) | Recovery covers selected changes. It is not a universal undo or Salesforce backup. |

## What to know before you use it

- **Your Salesforce permissions apply.** An assistant using your CLI login can
  act with the access you have, including production access.
- **A new workspace starts in `full` mode.** Torque records and guides. Your
  commands run as usual; the one thing it refuses is an assistant's change to a
  client's consent, approval and control records. [Optional controls](#optional-workspace-controls)
  depend on the host and have [limits](docs/ai-access.md#what-it-cannot-stop).
  They cannot isolate code running under your account.
- **Check the host.** Claude Code has live connected-mode tests. Antigravity's
  connected mode has offline tests. Codex can use the workflow files and skills,
  but Torque does not check its tool calls. [Host comparison](docs/hosts.md).
- **Review data handling.** Workspace files stay local. The assistant can send
  what it reads to its provider. [Review the data boundaries](SECURITY.md).
- **Check the agreement copy.** Consent sign-off, `torque client consent show`
  and `torque doctor` with a selected client report a missing or changed copy.
  These warnings leave connected access unchanged.

Choose a local recipe per session with `torque workflows show session-resume --workspace . --host codex`
(also `claude` or `agy`). Share progress through session records: use `--resolves ID`
for an incomplete item finished later and `--corrects ID` for an earlier mistake.
For offline checks use `--in-org n/a`. To assess a deployment result without showing component
names or error text, use `torque check result RESULT.json --counts-only`.

## Install and try the offline demo

**New to this?** The [step-by-step guide](docs/first-run.md) explains every line and what you should see.
In short, with [uv](https://docs.astral.sh/uv/getting-started/installation/) (Mac, Windows or Linux; it brings the
Python it needs):

```sh
uv tool install https://github.com/omoji-personal/torque/releases/download/v2.0.0a31/torque_salesforce-2.0.0a31-py3-none-any.whl
```

Or with [pipx](https://pipx.pypa.io/stable/installation/) and Python 3.10 or newer:

```sh
pipx install https://github.com/omoji-personal/torque/releases/download/v2.0.0a31/torque_salesforce-2.0.0a31-py3-none-any.whl
```

Both install the last release into a folder of its own. If the terminal does not find `torque` afterwards, run
`uv tool update-shell` or `pipx ensurepath` and open a new one. Start outside the Torque source
folder. Use a new folder name for the demo. These commands create it and take you into it.

```sh
torque demo torque-demo
cd torque-demo
```

**Can't install uv or pipx?** [Download the current ZIP](https://github.com/omoji-personal/torque/archive/refs/heads/main.zip),
extract it and follow the [Mac](docs/first-run.md#mac) or
[Windows](docs/first-run.md#windows) steps. Use Python 3.10 or newer. You
need internet access for installation. The local exercise needs no Salesforce
login, AI subscription or Git setup.

The [first review](docs/first-run.md#review-the-change) gives you three files.
Try the two checks below from the demo folder. They work in both Terminal and
PowerShell. (Installed from the ZIP on Windows? Type `python -m torque` instead of `torque`.)

```sh
torque check metadata training/proposed --baseline training/before --analyzer off
```

```sh
torque check metadata training/revised --baseline training/before --analyzer off
```

The first report names the lost grant. The second keeps both field grants and
has no findings. The example checks permission set files only. Callback Window
is illustrative. The files are separate from the starter project and should
never be deployed.

Follow the handoff exercise in `START-HERE.md`, then try a
[fresh assistant session](docs/first-run.md#try-an-assistant). For the
original service request and four more scenarios, see [the demo guide](docs/demo.md).

### Install a pinned release instead

The release tag `v2.0.0a31` includes the demo with the training folders above.
For a fixed starting point, compare the printed
commit with the revision you expect. See [installation](docs/installation.md)
for [Windows steps](docs/installation.md#windows) and wheel verification.

```sh
git clone https://github.com/omoji-personal/torque.git
cd torque
git checkout --detach v2.0.0a31
git rev-parse HEAD
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/torque demo ../torque-demo
```

Use the installed executable's full path, or put its directory on the PATH
of the terminal running your assistant. An already open app can be using a
different Python installation. [Troubleshooting](docs/first-run.md#troubleshooting).

## Continue real client work

```sh
torque workspace init ../torque-private --name "My consulting workspace"
torque client add sample --workspace ../torque-private --org sample-sandbox
torque context --workspace ../torque-private --client sample
```

These commands create local files. An alias refers to existing Salesforce CLI
authentication; it does not log in or authorize an org. Replace the sample names.
Follow the [getting started guide](docs/getting-started.md).
Open the private workspace in your assistant. The Torque block in its `AGENTS.md` tells the
agent how to start, record, build and check (`CLAUDE.md` imports it for Claude Code;
`torque workspace upgrade` refreshes the block and never changes your text outside it). Torque works
with any assistant that reads `AGENTS.md` and can run commands. By default `init` wires the
Claude Code hook and the [Antigravity hook](docs/ai-access.md#wiring-the-antigravity-hook).
`--no-hook` skips both.
Claude Code has live tests for guarded reads in connected mode. Antigravity has
offline tests for connected mode ([hosts](docs/hosts.md)). Antigravity reads
`.agents/` only, so the workspace also gets the rules, recipes (as skills and slash
commands) and worker roles there in [its format](docs/workspace-upgrades.md#antigravity-copies).

| Host | Reads from the workspace | Gate for build-only and connected mode |
| --- | --- | --- |
| Claude Code | `CLAUDE.md` (importing `AGENTS.md` and its Torque block), and rules, recipes, skills and worker roles in `.claude/` | Hook; connected mode run live |
| Antigravity | `AGENTS.md`, and the same content in `.agents/` | Hook; connected mode tested offline only |
| Codex | `AGENTS.md` and the skills in `.agents/skills/`, recipes included ([field exercise with a simulated CLI](docs/validation-alpha22.md)) | None: do not use it in a build-only or connected workspace |

Ask in ordinary language:

- “Resume sample's contact-preference change and continue the unresolved checks.”
- “Review this Flow, implement the requested change, and validate it in sample-sandbox.”
- “Prepare a data migration with a recovery plan.”
- “Turn these discovery notes into requirements and a handoff another consultant can use.”

An optional `torque change` record connects an outcome, acceptance criteria,
decisions, reported checks and exact deployment observations. The assistant can
maintain it during work. There is no mandatory lifecycle or form to complete.
[Use engagement records](docs/engagement-records.md).

### Clients and initiatives

Internal work that is not for a client (adopting a tool, a workspace project) is an
initiative: `torque initiative add NAME --workspace . [--owner PERSON]` creates
`initiatives/SLUG/` with the same sessions, context, change records and handoff as a
client. Use `--initiative SLUG` in place of `--client` on `context`, `session`, `handoff`
and `change`. Initiatives never get client-only powers (org, consent, approvals,
connected mode, verify-deploy). `torque initiative list|show|set-state` manages them
(`active`, `paused` with a reason, `closed` with an outcome, `archived`, which refuses new
records until reopened). `torque engagement list --workspace . [--kind client|initiative]`
shows both kinds.
Concurrent initiative lifecycle updates retain each history entry.

New clients and initiatives need a folder name that works on Windows, macOS
and Linux. If a name would produce a reserved Windows name such as `con`, add
another word. [Existing registrations keep their names](docs/engagement-records.md#clients-and-initiatives).

Creating `.torque/maintenance` pauses core record/configuration writes, new delegated
package commands through `torque` (except help), and direct revert wrapper admission in
every workspace mode. It does not cancel work already admitted or stop every direct
package API. Let active operations finish and retain their outcome files before migrating;
removing the flag resumes admission. The workflow updater remains available. See
[maintenance boundaries](docs/engagement-records.md#maintenance).

## What is included

| Work | Interface |
| --- | --- |
| Discovery, architecture, Flow review, migration planning, training, release notes | 54 conversational workflows (guided and native), including all 42 original command mappings |
| Resume and hand over work | `torque session add` keeps the basis for a check (`--check`, `--as-user`, `--in-org`, `--not-covered`), a reference and hash for each `--evidence` file and links to corrections and changes (`--corrects`, `--change`). It can also read `--input FILE`. `torque context` starts with where things stand. `torque handoff` produces Markdown or JSON. See [engagement records](docs/engagement-records.md). |
| Org and metadata investigation | `torque advisory` lists incomplete evidence and impact checks. `receipt --strict` exits 3 for an incomplete report, including a field from a different object. Use current official Salesforce CLI, skills and MCP tools alongside it. |
| Check a change before and after a deploy | `torque check metadata` checks field access, descriptions, fragile flows, hard-coded Ids, profiles and managed components. It includes Salesforce Code Analyzer findings when the analyzer runs. `torque check result` summarizes a saved deploy result. Both run in build-only mode. `torque check deployed` compares supported components with the org and flags conflicting Flow version readings. See [checks](docs/checks.md). |
| Salesforce practice | Eight [skills](docs/skills.md): the build standard (descriptions, simplest option first, access with every field), flows, the delivery lifecycle, architecture, SOQL and Code Analyzer review, plus NPSP (with PMM and Outbound Funds) and Nonprofit Cloud, including NPSP to Nonprofit Cloud migration |
| Deploy, data operations and scoped recovery | `torque deploy`, `torque data`, `torque org`, `torque recover` |
| QA, debug logs, browser flows and probes | `torque qa`, `logs`, `browser`, `probes`; coverage and limits depend on the configured adapter |
| Sign a browser in without a password | `torque browser login` uses existing CLI access. It prints a local address for a tab and sends the sign-in address to the browser. Check the user on the page. For scripts, `--storage-state` saves a private session file. One live host-tab run so far: see the [browser sign-in guide](docs/browser-sign-in.md). |
| Lessons from earlier work | `torque session add --learned` saves what a session taught. By default, a new lesson waits for review before `torque context`, `torque deploy` or `torque data` shows it, though `torque lesson for` can show it sooner as a hint. See [lesson review and promotion](docs/lessons.md). |
| Hide personal details from an AI (optional) | `torque mask copy` replaces details it detects on your computer. It can miss some. Review every copy. `torque mask restore` puts saved values back and counts unknown placeholders. Masking needs an extra install and two free language models. See the [guide](docs/masking.md). |
| Meeting preparation and prompt contracts | Optional `torque meeting` prepares pictures, counts and the timeline together before replacing a meeting. Live model-provider behavior in meeting analysis and `ai-regression` remains experimental. |

## Optional workspace controls

Use your existing Salesforce tools and assistant. Torque requires no service
account and installs no global command interception or approval-token system by
default. A firm that wants an AI session to work in client orgs under control can opt a
workspace into [connected mode](docs/connected-approval.md): the session is bound to one
client and checks recognized org writes against approval of the exact command from the
consultant's own terminal. **Tier 1 (the default) protects against accidental actions.**
The agent shares the signing account and can bypass local approval and consumption
records through code it runs; exact-command checks are not a security boundary against
that account. With a
[delegated approver](docs/delegated-approver.md), an independent approver account (a person
or an automated reviewer) grants non-production writes instead, so a session can run
unattended, and every decision records who made it. The
catalogue's `qa-token-*` entries only manage legacy QA skip records kept for compatibility;
no workflow depends on them.

If recording an approval use stops halfway, the approval counts as used. Retrying
can finish the activity log. A repair never starts the action.

Extensible tools such as Git, linters and search tools with preprocessors require review
in connected mode. Run untrusted project tooling in an isolated account or container
without Salesforce credentials;
Torque does not create that isolation. External browser and desktop reads are refused
because their current org context cannot be verified. Torque's isolated browser requires
an org window and consent for both metadata and record data.

Connected checks preserve org and consent classes across supported shell forms and
Salesforce CLI read aliases. REST requests that can return ApexLog also require log
consent. Commands beyond the Bash reader's complexity budget are refused.

Stronger enforcement requires signing, consumption state and execution authorization
outside the agent account, with grants bound to an immutable workspace identity and a
verified org identity. Tier 2 separates approval ownership but retains local replay and
execution-evidence limitations described in the linked guides.

`solution-lead` is an optional workspace profile for a consultant who leads
delivery across several clients; the product works with any firm or independent consultant.

A firm with an AI-use policy can set a workspace to build-only: a Claude Code or
Antigravity hook then keeps the assistant away from client orgs and client context, best-effort and not a
sandbox. See [build-only mode](docs/ai-access.md) for what it does and does not cover.

Run `torque --help`, `torque workflows list`, or a route's `--help`. Stateful
operations accept `--workspace PATH --client NAME` and retain their explicit org
arguments. The legacy `torque revert ...` grammar remains available for existing
scripts. Recovery is scoped; it is not a universal undo or Salesforce backup.

For a metadata recovery bundle, use `torque deploy --metadata Type:Name` with
explicit `--target-org`, `--workspace` and `--client` values; repeat `--metadata`
for each component. Undo covers [these component kinds](docs/package-migration.md#recovery-and-local-state-safety).
Manifest-only, source-directory and dry-run deploys do not capture a complete before-state. For a mix of new and existing components with complete
records from before and after, undo restores the saved versions and leaves the new
components in place (exit 21 on success).
For bulk updates and upserts, `replay.csv` holds captured values for existing rows,
with record IDs and null markers for manual recovery. An upsert
that finds no existing rows creates no replay file. Some older bundles also lack it.
If Torque cannot match a completed upsert's updated IDs to its backup, check the
job results before recovery. Do not resubmit a successful write.
Before replaying a file, review relationship columns, skipped literal `#N/A` text
and automation effects as described in
[package migration](docs/package-migration.md). Use `--line-ending LF` with `sf data update bulk`.
For a pending deploy, Torque saves the job ID
when returned and tries to queue it before waiting (33 minutes by default). `--async` skips the
wait. If you see a queue warning, check the exact job by ID. Temporary deployment projects stay at short
private paths until the job is terminal. Completion without a captured after-state
requires manual recovery review.

Metadata recovery verifies captured post-deployment state while holding an org
lease shared across aliases and workspaces for the same OS account. Unknown state
blocks recovery, including with `--force`. Data upsert sends an atomic external-ID
request; incomplete capture returns nonzero even when the write succeeded. A lesson
file that cannot be read is skipped and named, never rewritten, and concurrent lesson
changes are serialized. See
[package safety and limits](docs/package-migration.md#recovery-and-local-state-safety).

`torque doctor --for salesforce` checks local dependencies without contacting an
org. In a connected workspace, `torque doctor --workspace PATH --client NAME --live`
also compares approved org identities with the client's agreement. The JSON field
`org_calls` tells you whether Torque attempted a lookup, even if it failed.

After installing a newer version, `torque workspace upgrade PATH --check`
previews workflow updates. An ordinary upgrade keeps customized recipes but replaces edits
inside the Torque block in `AGENTS.md`. Keep your instructions outside that block.
[Workspace upgrades](docs/workspace-upgrades.md).

## Test records

- [Flow behavior and rollback](docs/validation-alpha5.md) and [deployment reports](docs/validation-alpha8.md)
- [Approval checks](docs/validation-alpha15.md) and [delegated approvals](docs/validation-alpha16.md)
- [Practice skills](docs/validation-alpha17.md), [browser restoration](docs/validation-alpha18.md) and [initiatives](docs/validation-alpha19.md)
- [Windows and Antigravity](docs/validation-alpha20.md) and [guarded reads in Claude Code](docs/validation-alpha21.md)
- [Field access and deployment checks](docs/validation-alpha22.md), [host hooks](docs/validation-alpha23.md) and [workflow generation](docs/validation-alpha24.md)
- [Undo, access checks and shorter instructions](docs/validation-alpha25.md)
- [First ten minutes, personal details and the upgrade without a merge](docs/validation-alpha26.md)
- [A dropped line during a deploy and slow answers from the org](docs/validation-alpha27.md)
- [Build-only mode reads a command to the end](docs/validation-alpha28.md)
- [Repairs from a review of the whole code](docs/validation-alpha29.md)
- [Backups, partial undo and a second review of the code](docs/validation-alpha30.md)
- [Checks that did not fully run no longer end as success](docs/validation-alpha31.md)

## Product direction

Torque continues the author's earlier consulting toolkit, used in daily work for
about six months. Legacy command mappings and package provenance are documented
below; that history does not qualify every current capability for live use.

Torque should earn its place by reducing repeated investigation, missed
acceptance checks and handoff effort. Platform skills, AI assistance, deployment
pipelines and business traceability already exist elsewhere. We compare against
them and integrate where appropriate; command count is not a competitive claim.

- [Current tools and product comparison](docs/competitive-landscape.md)
- [How useful findings are incorporated](docs/research-adoption.md)
- [Product direction and release work](docs/product-direction.md)
- [Comparison protocol](docs/benchmark-protocol.md)
- [Validation and limitations](docs/validation.md), [next live acceptance scenario](docs/live-acceptance.md)
- [Client adoption and provider data boundaries](docs/client-adoption.md), [optional engagement worksheet](examples/client-data-boundary.md)
- [Contributing](CONTRIBUTING.md), [security and data boundaries](SECURITY.md), [changelog](CHANGELOG.md)
- [Continuity with the earlier toolkit](docs/continuation.md), [workflow mapping](docs/workflow-continuity.md), [package provenance](docs/package-migration.md)

Client data, credentials, org mappings and employer documents belong in private
workspaces, outside the public source. Git ignore rules do not untrack files
already committed. The assistant and any external tools retain their own data
handling and account requirements. Torque itself has no hosted backend or
embedded telemetry service.
