# Torque public landscape and product direction

Checked **2026-09-07** against current official documentation and project-owned repositories, plus the Torque 2.0 alpha 2 audit baseline. This is a capability and positioning review, not a hands-on benchmark of competing products. Recommendations and numerical targets below are proposed criteria, not measured results. The market research involved no competitor account access or hands-on product trials.

Read again on **2026-12-24**: every tool in the three tables of other tools below, on its maker's own pages, and
Salesforce's new rule for AI agents. Corrected on **2026-12-25** after a second reading. The rows say what those pages say. No product was tried. The sections on Torque's own gaps and goals are
still those of September.

Torque can pursue an excellent public product by making the daily Salesforce consulting engagement unusually easy to continue, verify, and hand over. Its broad foundation in the earlier toolkit is valuable implementation experience. It does not establish superiority over the tools below. The strongest next investment is a polished, reproducible client-task journey that works with established execution tools and measurably reduces repeated investigation and handoff effort.

## What Torque adds to Salesforce's free skills

Start with Salesforce's own [skills and plugin](https://github.com/forcedotcom/sf-skills) for building. They are free
and updated almost every week. The plugin (2.11.0) installs in Claude Code and, in beta, in Codex. In both it brings
hooks: a safety stop before a production deploy and a check of Apex before a deploy. In Claude Code it also stops raw
data writes, unless you change the setting, until the matching skill has run; in Codex [that part only advises](https://github.com/forcedotcom/sf-skills/blob/main/plugins/builder/salesforce-development/docs/configuration.md).
Torque's own gate runs in Claude Code and Antigravity, not in Codex.

One example shows the difference. The [permission set skill](https://github.com/forcedotcom/sf-skills/blob/main/skills/platform-permission-set-generate/SKILL.md)
tells the assistant to read the current definition first, because a save replaces all of it, to drop nothing
unasked, to show the result, and to check it after saving. That is good advice, and it depends on the assistant
following it. `torque check metadata` compares the file with a copy from before the change, counts the permissions it
would take away and names up to five per permission set, whoever or whatever wrote it.

| You need | Use |
| --- | --- |
| Current platform knowledge, code and metadata generation, a guided build | Salesforce's skills and plugin |
| A warning before the deploy, with names, when a file would take permissions out of a permission set or labelled sections off a page | Torque |
| A comparison of what a deploy left in the org with the files you sent, for the types it supports | Torque |
| Decisions, open tests and a handoff per client, for the next person or another assistant | Torque |

They do different jobs. Using both side by side was not tested with plugin 2.11.0.

## Salesforce asks AI agents to register

Software that acts as an AI agent in Salesforce has to register. From when depends on the contract:

| Who | Register by |
| --- | --- |
| Customers who buy new subscriptions or renew on or after 8 December 2026, for personal agents (each works for one person) | 8 March 2027 |
| The same customers, for enterprise agents (they work for the organization) | 90 days after Salesforce's notice, by email or in the release notes, that this is possible |
| All other customers whose agents use Salesforce's APIs | their next renewal, when they also move their connections; earlier if they want |
| Anyone who uses the Salesforce MCP Server or the Metadata Grounding MCP Server | required for using it, whatever the contract date |

This is what Salesforce's [product terms](https://help.salesforce.com/s/articleView?id=000365440&language=en_US&type=1)
and its [help article on agent actions](https://help.salesforce.com/s/articleView?id=005360285&language=en_US&type=1)
say. [Salesforce's announcement of 2 December](https://www.salesforce.com/news/stories/agents-pricing-packaging-update/)
says that every agent registers and identifies itself on every request, whichever way it connects. It names 8 March 2027
too, but not the condition about buying or renewing. The product terms say which customers that date applies to.

For older MCP servers hosted by Salesforce the pages do not agree. The terms exempt customers on servers released before
8 December 2026 and give them until 8 December 2027 to move. The article says that generally available servers released
before December 2026 need registration and are retired in December 2027. A
[notice of 23 December](https://help.salesforce.com/s/articleView?id=005471176&language=en_US&type=1) says that
existing connections through an External Client App with the `mcp_api` scope work until 8 December 2027. Plan to register
and switch before then.

Salesforce does not count agent actions yet and gives at least 30 days' written notice before it starts. From then on
personal agents share a monthly allowance in the [editions that include one](https://help.salesforce.com/s/articleView?id=platform.aif_billing.htm&language=en_US&type=5),
and enterprise agents use paid Flex Credits from their first action. Agent actions in sandboxes, scratch orgs and
Developer Edition orgs are not counted.

Salesforce's help names [Claude Code and Codex](https://help.salesforce.com/s/articleView?id=platform.headless_toolkit_app_third_party_agents.htm&language=en_US&type=5)
among its examples of outside agents. It calls software an agent when a language model works toward a goal and
[decides which API requests to make or which MCP tools to use](https://help.salesforce.com/s/articleView?id=platform.headless_toolkit_app_meter_third_party_agents.htm&language=en_US&type=5).
Neither page mentions an assistant that runs the Salesforce CLI under your own login. Do not take that as an exemption.
Torque does not register anything and does not present itself to Salesforce as an agent. Salesforce also writes that its
terms do not allow an agent to be presented as an ordinary integration to avoid registering. Ask your Salesforce contact
before you use an assistant in a client's production org, and keep the answer with the client's record.

## Current competitive capability matrix

“Implication” is product analysis. It does not assert that an undocumented competitor feature is absent.

| Tool / official source | Documented capabilities relevant to Torque | Overlap and implication for Torque |
|---|---|---|
| [Salesforce CLI](https://developer.salesforce.com/docs/platform/salesforce-cli-reference/guide/cli_reference.html) | Official executable interface and command reference for Salesforce operations. Its ecosystem supplies org, metadata, data, testing, packaging, and agent commands. | Keep it as an execution foundation. Another spelling of retrieve/deploy/test adds little value. Torque should preserve native diagnostics and exact job identities while relating them to the client task. |
| [Salesforce Skills Library](https://github.com/forcedotcom/sf-skills) and [official Salesforce development plugin](https://github.com/forcedotcom/sf-skills/tree/main/plugins/builder/salesforce-development) | Portable skills cover Flow, Apex, SOQL, objects, permissions, LWC, and Agentforce. The Claude plugin auto-detects DX context and provides metadata/API guidance and language-server tools. It already tracks Connect → Project → Build → Test → Deploy → Observe using successful actions. Code analysis and architecture review are now in a separate plugin, `salesforce-code-quality`. Version 2.11.0 (December 2026) also has a Codex edition in beta and safety stops before a deploy. | Natural language, skills, org context, review agents, and action-based progress are existing capabilities. Compose with official platform expertise; concentrate Torque's own work on engagement context, decisions, intended-user acceptance and transferable handoff. |
| [Salesforce DX MCP](https://github.com/salesforcecli/mcp), the local server (retired) | Reached end of life on November 2, 2026; its tooling now ships as Salesforce's agent skills. Do not set it up for new work. | A Torque MCP server would be an interface choice, not a differentiator. Use the Salesforce CLI and the official skills. Expose Torque's own context and work records only if host integration proves useful. |
| [Agentforce DX](https://developer.salesforce.com/docs/ai/agentforce/guide/agent-dx.html) | Author, validate, preview, publish, retrieve and test Salesforce agents across CLI, VS Code and Salesforce UIs; supports simulated and live preview and source-controlled metadata. | Torque's optional prompt regression harness is not an equivalent Agentforce development or evaluation platform. Retain its narrower output-contract role; use official agent tools for genuine Agentforce work. |
| [CumulusCI concepts](https://cumulusci.readthedocs.io/en/latest/concepts.html), [data automation](https://cumulusci.readthedocs.io/en/latest/data.html), [Robot acceptance testing](https://cumulusci.readthedocs.io/en/latest/robot.html), [GitHub Actions](https://cumulusci.readthedocs.io/en/latest/github-actions.html) | Version 4.11.0 (October 30, 2026). Reusable tasks and ordered flows for org builds, dependency installation, metadata, datasets and tests; Salesforce browser acceptance tests and CI integration. | Deterministic multi-step Salesforce automation, reproducible QA orgs, data fixtures and browser testing are established territory. Use or interoperate with CumulusCI for repeatable demo setup and existing client projects instead of rebuilding a general flow runner. |
| [sfdx-hardis](https://sfdx-hardis.cloudity.com/), [agent workflows](https://sfdx-hardis.cloudity.com/salesforce-devops-agent-skills/), [data workspaces](https://sfdx-hardis.cloudity.com/salesforce-devops-agent-data-workspaces/) | CLI and VS Code tools; Git-based delivery, deployment actions, metadata backup, monitoring, documentation and AI assistance. Over 170 commands run without questions for an assistant, among them starting and saving a story, and an assistant can ask the monitoring repository what changed in production, when, and through which pull request. Version 8.30.0 (December 18, 2026). SFDMU workspaces connect data configuration to deployment actions. | The broad daily-work toolbox is already competitive. Do not market command count, AI documentation, data workspaces or “all-in-one” as distinct advantages. Integrate its outputs into engagement work when a client already uses it. |
| [SFDMU repository](https://github.com/forcedotcom/SFDX-Data-Move-Utility), [simulation limits](https://forcedotcom.github.io/SFDX-Data-Move-Utility/faq/data-migration-with-plugin/why-are-there-differences-in-failures-between-simulation-and-non-simulation-modes/) | Org/CSV data migration across related objects; CRUD, circular references, mapping, composite keys and anonymization; desktop GUI. Simulation checks configuration/source data without target writes and cannot reproduce actual target-write failures. | Use a mature migration engine where appropriate. Torque adds source requirements, mapping decisions, rehearsal observations, reconciliation and a bounded recovery record. A simulation or successful process exit must not become an end-to-end acceptance claim. |
| [Snowfakery](https://github.com/SFDO-Tooling/Snowfakery) (archived) | YAML recipes for related synthetic data. Its repository was archived on 2026-09-18 with no named successor. | Do not add it as a dependency. Author small synthetic scenarios as an `sf data import tree` plan or SFDMU CSV files, capturing each created Id; no need for Torque to invent another general fake-data generator. |

Version and status discipline matters. Salesforce's August 2026 [headless development announcement](https://developer.salesforce.com/blogs/2026/08/headless-development-with-skills-and-a-claude-code-plugin) describes its official plugin, while the repository now documents further capabilities. The Skills Library warns of rapid changes. Product-specific docs say [Code Analyzer MCP support ended in June 2026](https://developer.salesforce.com/docs/platform/salesforce-code-analyzer/guide/mcp.html) and [LWC MCP tools were superseded by skills in August 2026](https://developer.salesforce.com/docs/platform/lwc/guide/mcp-intro.html); this does **not** mean the whole DX MCP server ended. Update, checked 2026-10-28: Salesforce now says the DX MCP server (`@salesforce/mcp`) reaches end of life on November 2, 2026 and its tooling ships as skills ([salesforcecli/mcp](https://github.com/salesforcecli/mcp)); do not set it up for new work. Favor the current [Code Analyzer skills](https://developer.salesforce.com/docs/platform/salesforce-code-analyzer/guide/skills.html), pin tested dependencies, and document compatibility rather than copying stale tool inventories.

Local execution is also not exclusive: sfdx-hardis documents a [no-backend/no-embedded-telemetry architecture](https://github.com/hardisgroupcom/sfdx-hardis/security). Avoid treating private folders, open source, model choice, or local tools as sufficient competitive claims.

## What alpha 2 has, and the gaps that matter

These are the alpha 2 audit baseline, before the alpha 3 improvements described in the changelog; they are not an audit of every package. The [README](../README.md), [validation record](../docs/validation.md) and [continuation contract](../docs/continuation.md) identify the current scope honestly: 49 recipes preserve all 42 original command names; native context, journal and handoff coexist with guided work and inherited libraries. Offline tests and an installed package smoke test are documented. A bounded live metadata/data/recovery exercise is documented, while representative Flow behavior and non-admin browser acceptance remain open.

| Gap | Current evidence | Highest-value improvement |
|---|---|---|
| Public first-use experience | README begins with Python environment/install and several workspace commands, then open-ended prompts. | Give newcomers one clear example outcome and a no-org sample path. Show a useful handoff immediately, then guide connection to their own sandbox. State prerequisites and costs of optional host/provider tools plainly. |
| Work structure is mostly prose | [Session records](../src/torque/workspace.py) contain a summary, user-reported status and optional file/hash reference. | Introduce a small optional work record linking objective, acceptance criteria, decisions, artifacts, observations and next steps. Let the assistant maintain it during work. It must save effort without requiring the user to fill out a form or follow a fixed sequence. |
| CLI handoff is a journal export | [Renderer](../src/torque/workspace.py) renders chronological summaries and evidence references; the [guided recipe](../workflows/handoff.md) asks the agent to enrich it. | Render a concise current-state handoff with business result, changed components, open questions, verified/unverified assertions, recovery limits and next owner action. Keep the underlying history accessible. Test it with a different consultant. |
| Evidence is not yet joined into one acceptance story | Native modules produce useful evidence, but journal hashes do not evaluate content. Actual scope varies by module. | Add small importers for exact metadata jobs and selected tests, retaining source files and interpretation. Link each observation to a particular criterion, target, actor and source revision where known. Do not auto-promote a whole task because one test passed. |
| Cross-session scale is unproven | [Context loader](../src/torque/workspace.py) reads client Markdown and recent session entries. | First test many ordinary engagements. Then add task selection, concise current-state summaries and explicit stale-source cues when they reduce repeated reading; a vector database is not a prerequisite. |
| Broad QA needs business proof | Validation explicitly leaves browser identity, non-admin behavior, session restoration, cleanup, meaningful Flow outcomes and some optional adapters untested live. | Finish one representative Flow journey before expanding the menu. Publish supported capabilities and observed limits separately; optional untested modules can remain labeled experimental. |
| Tool composition and outside adoption are unproven | Current docs do not demonstrate using Torque alongside the newest official plugin or an external consultant's established CCI/Hardis project. | Test coexistence with one official Salesforce host setup and one existing delivery stack. Measure incremental benefit against the same assistant/tools without Torque. |

The larger gap is product validation, not lack of libraries. Alpha 2's source continuity and narrow live recovery proof are a substantial starting point, but they do not yet establish that a stranger can use the complete experience reliably.

## Defensible differentiation to develop

Proposed positioning: **“Torque keeps a Salesforce consulting engagement connected—from the client's request to a verified change and a handoff someone else can continue.”** This is an intended product promise that must be tested. It is not a claim that no other product can do these things.

Three connected areas are worth owning:

1. **Engagement continuity:** retain client vocabulary, scope, decisions and unresolved questions across sessions, repositories and assistants, with fast resumption and deliberate client selection. This extends beyond a default org or branch status.
2. **Business acceptance that survives handoff:** connect the requested behavior to source changes and actual observations by the intended user, including negative cases, partial results and recovery limits. Combine this into a short client explanation and a technical continuation record.
3. **Practitioner-maintained reusable journeys:** turn lessons from daily delivery into tested, approachable examples that use current platform tools. The strength is the observed quality of the assembled experience and its maintenance, not the number of prompts or wrappers.

These are contestable advantages, not a moat. Competitors can expand into them. Durable credibility comes from independent use, reproducible examples, precise documentation and a track record of fixes. Preserve the broad daily-use framework while making the common path simpler. A firm's own workspace can be one private application of the generic framework; it should not define public schemas or become a prerequisite for publishing.

## Highest-value public user journey

**A consultant receives a small automation request, completes it in a sandbox, changes assistants halfway through, and hands it to another consultant without retelling the engagement.** Use a wholly synthetic service-request scenario that applies across industries.

1. **See the result first.** The public page shows a short client-facing outcome and expandable technical evidence. A no-auth sample workspace lets users inspect requirements, a deliberately incomplete session, and a completed example. Supplied sample evidence is visibly illustrative.
2. **Start from a client request.** “When a service request becomes urgent, create one follow-up task for its owner; repeated edits must not create duplicates. Ordinary users must be able to use this process.” The assistant turns this into explicit positive, repeated-edit, ownership and access cases.
3. **Ground and build.** Select a disposable org, retrieve current metadata, investigate relevant automation/access, and implement the change through existing Salesforce tools. Record the important choices and actual source diff. Test source/metadata validity and the intended behavior separately.
4. **Interrupt and resume.** Stop after validation or after an observed failure. A fresh session, preferably in a second supported assistant, reconstructs what happened, detects remaining verification, and continues without repeating completed work or silently switching targets.
5. **Verify as the intended user.** Exercise urgency, repeated edits, ordinary-user access and a negative case. Record exact actor/context, result and evidence; retain a failed observation if corrected later. API admin checks alone are insufficient for this claim.
6. **Hand over and recover.** Generate a concise client explanation, acceptance table, technical handoff and supported recovery instructions. A second person identifies what changed and performs one small follow-up without author coaching. Demonstrate a limited recovery and cleanup with observed results.

This journey shows discovery, platform work, QA, recovery and continuity in one story. A short recording is useful, but the runnable scenario and another person's successful continuation are stronger evidence. Use an existing CumulusCI setup if helpful; add a GUI only where testing finds the current host/CLI experience prevents users from completing this journey.

## Measurable publication and leadership criteria

These are suggested release-quality targets, not new runtime approvals or restrictions. Publish a clearly labeled development alpha when its supported scope is reproducible; keep broader routine-use claims contingent on relevant evidence. No employer date is assumed.

| Claim / milestone | Proposed measurable evidence |
|---|---|
| Public alpha can be installed and explored | A clean tagged artifact installs outside the checkout on every advertised OS/Python combination. All documented quick-start commands run. Three outside users reach the no-auth sample handoff without author intervention; target median under 10 minutes and record actual prerequisites/setup time. |
| A complete consulting journey is supported | The synthetic journey passes twice in clean org state, including positive, negative, repeated-edit and non-admin cases. All expected tests actually execute; cleanup and scoped recovery are observed. Publish exact tool versions and limitations. |
| Continuity works across clients and hosts | Run a prepared matrix with two clients, two tasks each, and two supported assistant hosts. A fresh session identifies the selected task, remaining acceptance checks and correct target every time; no other client's sentinel content appears. This tests the product contract, not an OS security guarantee. |
| Handoffs are useful to someone else | At least five Salesforce practitioners unfamiliar with the implementation perform a resume/follow-up exercise; target four of five without author coaching. Score objective, current state, unresolved checks, changed artifacts and next action against a fixed answer key. Report failures. |
| Torque reduces work | Compare at least 10 paired, equivalent task/resume trials using the same model/tools and comparable tasks with and without Torque; counterbalance order and include the official plugin baseline. Track active minutes, repeated context questions, corrective edits and acceptance omissions. A suggested success target is ≥20% lower median resumption/handoff effort with no increase in missed criteria; do not advertise this before measurement or generalize beyond the sample. |
| Public distribution is maintainable | Remote CI verifies the advertised package matrix; artifact inspection excludes private fixtures and secrets; links/examples stay executable; licenses/provenance and a practical issue template exist. Changes in official skills/plugins receive compatibility checks. Keep these as maintainer work, not daily user ceremonies. |
| “Industry-leading” becomes defensible | Define the precise category being claimed, publish the comparison protocol and raw nonprivate results, let outside users reproduce them, and demonstrate sustained use across more than one firm/team. There is no honest single test count or feature count that establishes this label. |

Recommended order: polish the sample/resume/handoff experience; join task criteria to existing evidence; verify the representative user journey and compatibility; collect independent comparison results; then expand whatever users actually need. Avoid a SaaS rewrite, another deployment engine, or a large catalog expansion before these observations show where they would help.

## Commercial products and adjacent competition

These are documented vendor capabilities, not hands-on performance results. Public
pages can describe announced features or different paid tiers; availability and
quality need account-level verification before a comparative trial.

| Product | Current primary evidence | Implication |
|---|---|---|
| Gearset | [Delivery platform](https://gearset.com/solutions/) combines org intelligence, AI-assisted changes, deployment pipelines, testing, backup and monitoring. [Cam launched September 2, 2026](https://gearset.com/newsroom/press-releases/). [UI testing documentation](https://docs.gearset.com/en/articles/12960167-introduction-to-automated-ui-testing) describes repeatable Salesforce user journeys. Cam takes a ticket and hands back a validated change for review, and [Gearset's MCP server](https://docs.gearset.com/en/articles/16013973-getting-started-with-the-gearset-mcp) lets Claude Code, Codex and others query pipelines, validate pull requests and promote changes (Automation Teams or Enterprise); [a page of September 18, 2026](https://docs.gearset.com/en/articles/16920752-managing-access-to-gearset-mcp-tools-with-roles) already describes this. | Org-aware AI, end-to-end delivery and UI testing are not distinct Torque claims, and neither is working from your own coding assistant. Integrate with a team's existing release tooling and measure the additional consulting continuity benefit. |
| Copado Agentia | [Agentia Advanced](https://www.copado.com/go/agentia-advanced) documents impact, metadata, testing and request-to-production traceability. [Current documentation](https://docs.copado.com/home/en-us/) includes an AI Context Hub and robotic testing. [Agentia Headless](https://www.copado.com/resources/blog/bring-your-own-agent-keep-your-pipeline-agentia-headless-is-now-generally-available), generally available since October 20, 2026, puts changes written with Claude Code, Cursor or another assistant through Copado's tests, approvals and audit. | Context-grounded agents and lifecycle orchestration already have commercial competition. Torque's portable files and flexible use across consulting clients are proposed usability advantages to test, not proof that Copado lacks context. |
| Elements.cloud | [Why it exists](https://support.elements.cloud/en/articles/15459980-why-it-exists-understanding-the-business-rationale-behind-your-metadata), dated October 27, 2026, connects components to linked tickets, requirements and rationale. [Process-led agent design](https://support.elements.cloud/en/articles/10470159-designing-agents-quick-start-guide) covers scope, stories, instructions and testing. Its [MCP server](https://support.elements.cloud/en/articles/17337393-elements-mcp-server-supported-skills) was tested with Claude, Codex, ChatGPT and Cursor. | Business rationale linked to metadata is also existing territory. Torque should offer a compact portable working record, not claim to have invented requirement traceability or compete with full process-mapping breadth. |
| Salto | [Admin AI overview](https://www.salto.io/blog-posts/ai-for-salesforce-admins-not-just-your-reps) addresses understanding and documenting Salesforce configuration and dependencies. With [AI agents](https://help.salto.io/en/articles/15618226-build-and-explore-with-ai-agents) an assistant drafts a change, Salto checks it, a person reviews it, and the previous version can be restored. | Investigating an unfamiliar org, generating explanations and going back to an earlier version are competitive baseline capabilities. Verify the product directly before scoring richer workflows. |

## Tools for the same kind of work

Three tools made for Salesforce teams that already use a coding assistant. Found and read on 2026-12-24, not tried;
there may be more.

| Tool | What its own pages say | Overlap and implication for Torque |
|---|---|---|
| [SF Compound Engineering](https://github.com/divingsbysangam/salesforce-compound-engineering-plugin) | A free plugin for Claude Code, Cursor, Codex and others, version 4.1.2 (November 23, 2026). It plans, builds, reviews, keeps what a job taught, and writes a [handoff](https://github.com/divingsbysangam/salesforce-compound-engineering-plugin/blob/main/skills/sf-work/references/handoff/references/create.md) that can cover decisions, rejected alternatives, current state, open work and the checks that were run; in a temporary folder unless you name another place. | Like Torque it writes handoffs and keeps lessons, so neither idea is Torque's alone. Torque's own form is one folder per client, in which the record of decisions, open work and checks, as they were reported, grows from session to session. |
| [mtdt](https://github.com/mtdt-io/mcp) | A hosted service with free and paid plans. Its MCP server, [part of the Pro and Team plans](https://mtdt.io/product/ai-and-mcp), lets Claude Code, Codex, Cursor and others compare, check, validate and deploy metadata, with work items. A deployment can take a [snapshot of the target first and roll back to it](https://docs.mtdt.io/blog/salesforce-deployment-rollback/), and [one record can be restored field by field](https://mtdt.io/product/backup-and-restore) from a backup in PostgreSQL. | Undo is not Torque's alone, neither for a metadata deploy nor for a single record. Torque runs on your computer without a service account. It can take back only changes made through it, and only when it saved what that needs, for example the state before and after a deploy of named components, the earlier values of an updated record, or the ID of a record it created. It is not a backup. |
| [sf-preflight](https://github.com/visparashar/sf-preflight) | Free. It compares a change to fields, flows, Apex, rules or permissions with the base branch in Git, finds what the change would touch, including access taken away and the parts that need it, and [plans a partial rollback](https://github.com/visparashar/sf-preflight/blob/v0.14.0/docs/INCIDENTS.md) that it can apply to your local files; you send the pull request, [it deploys nothing](https://github.com/visparashar/sf-preflight/blob/main/docs/AI_AGENTS.md). Version 0.14.0 (October 17, 2026). | Finding access that a change takes away is not Torque's alone, and sf-preflight also names what depends on it. Torque compares with a folder you supply, usually retrieved from the org before the change. Not tried together. |

The differentiator to evaluate is the assembled experience: a consultant carries
business requirements, choices, actual observations and next actions across clients,
sessions and assistant hosts, with portable local artifacts and no Torque service
account. Each attribute has precedent. The combination is worth building only if
independent practitioners can resume and hand over work with less effort and fewer
acceptance omissions than an equally configured baseline.

## Comparison discipline

- Distinguish documented, demonstrated, tested, unavailable and unknown. A missing
  public mention is not an absent feature.
- Use current Salesforce official tools plus the same assistant/model as the first
  baseline. Compare commercial products only with access to the relevant features;
  do not infer inferior results from their pricing or governance approach.
- Use equivalent tasks and counterbalance order. Track setup separately from task
  time, correctness, negative/access coverage, repeat explanations and handoff time.
- Keep failed runs. Separate supplied demo fixtures from live observations and
  independent human trials. Publish methodology before any superiority claim.
- Update this dated review before public positioning or a release comparison.
  The current document is a research baseline, not a live market monitor.
