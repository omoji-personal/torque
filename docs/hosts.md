# Agent hosts

[Try a session on Mac or Windows](first-run.md#try-an-assistant). Start in the
generated demo folder. For OpenAI use Codex, for Anthropic use Claude Code,
and for Google use Antigravity CLI (`agy`). A web chat without access to local
files can discuss the sample but cannot run Torque on your computer.

Torque runs under two agent hosts: Claude Code (`claude`) and Antigravity (`agy`, with Gemini
models). Codex (`codex`) also reads part of a workspace, without the gate. This page says what
works under each one today, what was checked in a live session and what only in tests, and
where the two differ. `src/torque/hosts.py` is the registry: each host's binary, session
markers, playbook folder, hook file and launch options.

## Switch hosts during a task

Use the same private workspace and explicitly select the same client or initiative.
Read `torque context`, check the linked evidence and leave a `torque session add` record
with the remaining work. Native conversation IDs stay in their original host.

`torque workflows show session-resume --workspace . --host codex` selects the local
`.agents/skills` copy. Antigravity (`agy` or `gemini`) uses that same layout.
Use `--host claude` for the workspace's `.claude/commands` copy. A launcher can set
`TORQUE_WORKFLOW_HOST` in its child environment. The flag wins, then the environment,
then the workspace default. An empty variable counts as unset; an unknown value stops only
a recipe read, not `workflows list`. Without a workspace, the selected layout renders the
packaged text. A recipe choice leaves the workspace, permissions, gate and connected
launch identity unchanged. `workflows show --json` still prints the catalogue entry.

## Keep model calls under your control

Set `TORQUE_EXTERNAL_AI=off` in a launcher to disable optional Gemini calls for
prompt replay, browser screenshot analysis and meeting frame analysis. These
helpers skip or refuse the external operation before staging inputs. QA marks
the optional Vision and AI-Prompt checks as manual before inspecting their
screenshots or prompt fixtures. Other QA checks keep their own scope. Local frame
extraction remains available without `--analyze`. Omitting the variable preserves
the previous behavior. This setting applies only to the three helpers. The
interactive host, its tools and independently run programs have their own controls.

Use `torque ai-regression check-output spec.json response.json` for a saved
response from any model. It reads one JSON document per file without a provider,
workspace or client selection. A minimal specification is
`{"target_name":"Review","mode":"Fields","field_paths":["category"],"strict_keys":true}`.
An example passing response is `{"category":"test"}`. Output contains counts and
status. Exit 0 indicates a passing shape check, 1 a failed check and 2 invalid
inputs. Review accuracy, permissions and sensitive content separately.

## What each host loads

| From the workspace | Claude Code | Antigravity | Codex |
|---|---|---|---|
| Instructions | `CLAUDE.md`, which imports `AGENTS.md` and its Torque block (3) | `AGENTS.md` and its Torque block (3) | `AGENTS.md` and its Torque block (1) (3) |
| Standing and mode rules | `.claude/rules/` | `.agents/rules/` | Not loaded; the Torque block carries them in short and names the mode rule (2) |
| Recipes | `.claude/commands/`, as slash commands | `.agents/skills/`, as skills and slash commands | `.agents/skills/`, as skills (1) |
| Knowledge skills | `.claude/skills/` | `.agents/skills/` | `.agents/skills/` (1) |
| Worker roles | `.claude/agents/` | `.agents/agents/` | Not checked |
| Gate (build-only, connected) | Hook in `.claude/settings.json` | Hook in `.agents/hooks.json` | None: Torque writes no `.codex/hooks.json` |
| `torque launch`, `torque doctor` | Yes | Yes | No |

(1) From OpenAI's Codex documentation, Codex reads
`AGENTS.md` from the project root down to the working folder
([AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)) and the skills in
`.agents/skills` from the working folder up to the repository root
([skills](https://learn.chatgpt.com/docs/build-skills)). Start it in the workspace folder.
The [alpha 22 exercise](validation-alpha22.md) ran Codex and Antigravity on a
synthetic field request with a simulated Salesforce CLI. That exercise did
not test a Codex enforcement hook or a live Salesforce connection.

(2) Codex's own rules are command-approval files in `.codex/rules/`, also from its
documentation ([rules](https://learn.chatgpt.com/codex/agent-configuration/rules)). It names
no folder of Markdown rules, so the standing rules, `build-only.md` and
`production-approval.md` reach Codex only if something tells it to read them. The Torque
block in `AGENTS.md` does: it states the standing rules in one line each and tells the agent
to read the mode rule first when one exists.

(3) The Torque block is the same text on all three hosts, at most 60 lines between the
markers `<!-- torque:floor:begin N -->` and `<!-- torque:floor:end -->`: where to start
and how to record, the standing rules, the Salesforce build practice, and which skill to read
and which command to run for which work. Its one source is `floor/AGENTS-floor.md` in this
repository. `workspace init` writes it; `workspace upgrade` adds or replaces it between the
markers and never changes text outside them
([workspace upgrades](workspace-upgrades.md#the-torque-block-in-agentsmd)). From the workspace,
`torque doctor --workspace .` reports the block version and how each host would load it.

Codex can run repository hooks from `.codex/hooks.json` once the owner trusts them, and a
hook there can deny a call ([hooks](https://learn.chatgpt.com/docs/hooks)). Torque ships no
Codex adapter. The instructions check in `torque doctor --workspace .` can inspect the
workspace files for Codex. It cannot verify enforcement or launch Codex.
Do not use Codex for a build-only or connected workspace.

## Choosing the host

- The owner edits `host` in `workspace.json`. Use `claude` (default) or `antigravity`
  (also `agy` or `gemini`). Other names fail in `torque launch` and `torque doctor --workspace W`.
- `torque launch --workspace W --client Acme --host claude` selects Claude for one run.
  Use `--host antigravity` for Antigravity. Omit `--host` to use the workspace choice.
- `torque doctor --workspace W` checks the workspace choice. Without `--workspace`, it checks no
  workspace; started inside one, it names it and prints the command.

## What works today

| Area | Claude Code | Antigravity |
|---|---|---|
| Workspace files | `init` and `upgrade` write rules, recipes, worker roles and skills under `.claude/`. `/help`, `/context`, `/status`, `/security-review` and `/undo` are `/torque-help`, `/torque-context`, `/torque-status`, `/torque-security-review` and `/torque-undo`, because Claude Code answers those names itself; text that mentions them names the new ones. | The same content under `.agents/` in Antigravity's format. A recipe is a skill. `/help`, `/context` and `/undo` are `/torque-help`, `/torque-context` and `/torque-undo`, and text that mentions them names the new ones. |
| Mode rule | `build-only.md` in a build-only workspace and `production-approval.md` in a connected one, in `.claude/rules/`. | The same two in `.agents/rules/`, with the `trigger: always_on` header. |
| Gate hook | In `.claude/settings.json`, wired by `init`, `ai-access full` and `ai-access build-only`, and for connected mode by `torque approval permissions --write --with-hooks`. In full mode it only keeps tools from changing consent, approval and control records. | In `.agents/hooks.json` (`torque.gate_antigravity`), wired by the same commands. The same gate decides. The answer format differs, see below. |
| Connected mode and launch | `torque launch` tests the hook with two made-up calls, then starts `claude`, bound to one client. A hook that is missing, does not cover every call, that the host would not run or not wait for (another `type`, `async`, `if`), or that does not answer as it should stops the start, and the message says how to repair it. `torque doctor` names the same faults. | `torque launch --host antigravity` does the same with Antigravity's hook and starts `agy`. Written and tested offline. Not run in a live session. |
| Approvals | Request, grant, single use. A record of how the approved call ended, when the after-call hooks are wired. | Request, grant and single use run through the same code. No record of how the call ended. |
| Delegated launch | Passes only the listed `claude` options. | Passes only `-p`, `--print`, `--model`, `--add-dir`, `--output-format` and `--print-timeout`. Not run in a live session. |
| Permission rules | `torque approval permissions --workspace W` prints them. Add `--write` to merge them into `.claude/settings.json`. | None. Torque writes no permission rules for Antigravity. |
| Doctor, build-only | Checks the hook and runs it on a made-up client path and on an ordinary read. | The same for the Antigravity hook. |
| Doctor, full | Says whether record protection is in force: the hook is wired and blocks a made-up consent-record write. | The same for the Antigravity hook, which must also allow an ordinary read. A hook that cannot run, exits non-zero, refuses the read or allows the write makes doctor report not ready (exit 3). No hook, or a disabled one, is advice only. |
| Doctor, connected | Checks the hook, the rules, consent and the probes. | Not checked. Doctor says so and reports not ready. |

## Mode rules

A build-only workspace gets `build-only.md` and a connected one gets `production-approval.md`,
for both hosts. `torque workspace ai-access` writes the rule of the new mode and removes the
rule of the old one. `torque workspace upgrade` adds a missing rule, updates an unchanged one
and keeps an edited one, as it does for other packaged files. `--check` shows this without
writing. Two exceptions:

- `.claude/rules/production-approval.md` is written and removed by `ai-access` only, as before.
  `upgrade` does not track it.
- A delegated `ai-access` step writes only the files listed for it. The Antigravity copy of
  the connected rule then arrives with the next `upgrade`.

The rule tells the agent what the mode means. The gate is what blocks a call.

## Doctor

- Host Claude Code, or no host named: as before, in both modes. In build-only the Claude Code
  hook must work. A missing Antigravity hook is only a suggestion. A registered Antigravity
  hook that fails is a fault.
- Host Antigravity, build-only: the Antigravity hook must be registered, block the probe, see
  every tool and run with `-I`. Findings about the Claude Code hook are advice only. They do
  not change readiness.
- Host Antigravity, connected: doctor runs its Claude Code checks and then reports not ready.
  It has no checks for a connected Antigravity session yet.

The probe runs the hook command by itself. It does not show that the host calls the hook.

## What was checked, and how

Seen live on 2026-11-14 with Antigravity CLI 1.5.9 on Windows (Gemini, the CLI's default
model), in made-up workspaces made by `torque workspace init` and wired as `init` and
`ai-access` wire them, with a recorder in front of Torque's hook that logged each call's tool
name, argument names and Torque's answer. Three headless runs (`agy -p`, prompts skipped):

- The session called Torque's hook before each tool call (`PreToolUse`), and Antigravity
  honoured each answer: `deny` stopped the call with the reason shown to the model.
- Build-only: reading a client file, writing one and `sf data query` were refused by the
  hook; reading `AGENTS.md` and a skill was allowed; `torque check metadata project` and
  `git --version` were handed to Antigravity's own flow (`ask`) and ran.
- Full: reading a client file was allowed; writing that client's `consent.json` was refused
  by the hook; `torque context` ran.
- The session loaded the mode rule (`build-only.md`, quoted back) and the other rules under
  `.agents/rules/`, and opened a skill the always-loaded block routes to (it quoted the
  build skill's rule 5 correctly).
- When a rule says a call will be refused, Gemini declined the call itself; the hook was
  reached only when the prompt asked for the call to be made.
- 1.5.9's shapes: `read_file` {`Path`, and `StartLine` and `EndLine`}, `write_file` {`Path`,
  `Content`, `Overwrite`}, `run_command` {`CommandLine`, `WaitMsBeforeAsync`, `toolSummary`},
  no `Cwd`. The hook input adds `cwd`, `hookEventName`, `lastUserInput`, `modelName`,
  `transcriptPath` and `artifactDirectoryPath`. `tests/test_gate_antigravity.py` replays them.
- Command output with non-ASCII characters reached the model garbled (a long dash in a lesson
  became a replacement character), although Torque writes UTF-8: Antigravity decodes a
  command's output in its own way. Torque's shipped lesson text is ASCII.

Not seen live: connected mode and `torque launch --host antigravity` (it needs the owner at a
terminal), `edit_file`, connector and browser tools, worker roles, and macOS or Linux.

Earlier, before any live session called Torque's hook, what was seen live was how
Antigravity treats a hook and those file formats in general. Torque's hook was then run as
a command on that input: 35 made-up calls across build-only, full and connected workspaces.

Recorded earlier as seen with Antigravity CLI 1.3.1 on Windows (see `ai-access.md` and
`workspace-upgrades.md`). This page adds nothing to those observations:

- The format of rules, skills and worker roles in `.agents/`.
- The hook input and the answer format. In that version a hook that crashed, timed out or printed
  nothing blocked the call. Later versions run it: documented in the `hooks.md` that comes with
  1.5.29, and seen with 1.6.4 on Linux on 2026-12-28 with made-up hooks (see
  [ai-access.md](ai-access.md#wiring-the-antigravity-hook)).
- The tool names and arguments the hook rewrites.

Checked only in tests, with no Antigravity session:

- Everything about connected mode under Antigravity: the launch, the host in the launch
  record, the binding, the call ID, approvals and the browser tools.
- The delegated launch list for `agy`. It is not known that `agy` reads each option as written.
- That Antigravity loads the connected-mode rule (the build-only rule was seen loaded, above).
- The three hook fixes in this version (typed input without text, an MCP call without a
  server or tool name, and the scan of `browser_subagent`, `schedule` and `read_url_content`).
- Antigravity 1.4.9's `edit_file` with `Path`, and a connector tool sent as
  `mcp_SERVER_TOOL` (build-only and connected mode block such a call when more underscores in the
  name leave open where the server's name ends). They were seen with another hook on 2026-10-28 and replayed into Torque's
  hook (1.4.9's `read_file`, `write_file` and `run_command` were then seen live in 1.5.9).
- Doctor's readiness by host.
- With Antigravity CLI 1.6.4 on Linux, `read_file`, `write_file`, `edit_file` and `run_command` were
  seen to keep the names and arguments Torque knows. Its names for listing a folder, searching, finding
  files, several edits in one call and connector calls were not seen. If one of them is new, build-only and
  connected mode block it.
- That an `agy` or `antigravity` process counts as an AI session on macOS and Linux. It is not
  known that a running session shows under either name.

The delegated launch and the process checks exist on macOS and Linux only, so their tests run
only there.

## Known differences

- **No "no opinion" answer.** Claude Code lets a hook stay silent. Antigravity does not. A
  call the gate lets through is answered `allow` only when it is a read inside the folders the
  session was started with. Every other such call is answered `ask`, so Antigravity's own
  permission flow decides.
- **The permission mode cannot be seen.** Under Claude Code the gate refuses a call it cannot
  check when prompts are skipped. Antigravity sends no permission mode, and a session started
  with `--dangerously-skip-permissions` would run an `ask`. So when the gate itself asks, the
  Antigravity hook answers `deny` in every session. The reason names the exact command and
  says the consultant runs it in their own terminal. Only the `ask` for a call the gate has no
  objection to is left to Antigravity's own flow, as above. A delegated launch never passes
  that option. An owner launch can.
- **Unattended sessions.** Under `claude -p` an `ask` has no one to answer it, so the call is
  refused. It is not known what `agy -p` does with `ask`. A session launched with a launch
  binding gets the same `deny`, and its reason says the session is unattended.
- **No rules file for permissions.** Under Claude Code the generated permission rules are a
  second layer. Under Antigravity the hook is the only layer of Torque's.
- **A failed hook.** Claude Code blocks the call when a hook with `"onFailure": "block"` fails
  (2.1.295 and later). Antigravity runs it, so Torque's hook command there answers `deny` itself
  when the gate cannot start.
- **The process check is skipped on Windows, for both hosts.** On macOS and Linux a launch
  record binds only when the launched process is the hook's own process or one of its nearest
  ancestors, with the same start time. On Windows that check does not run.
- **File protection on Windows is an access list, not a mode.** The key, grants, consent
  evidence and before-state files are private to you, SYSTEM and Administrators, and a key or
  grant that others can read is refused (see `connected-approval.md`). The launch-binding limit
  above is unchanged.
- **Nothing marks an Antigravity session on Windows.** No environment variable is known that
  Antigravity sets for its commands, so none is listed. On macOS and Linux the process name is
  checked. On Windows the presence check rests on the terminal test and the typed code.
- **A launch record names its host.** A record written for one host does not bind under the
  other host's hook. The Antigravity hook states its host in `TORQUE_HOOK_HOST`. Claude Code's
  hook sets nothing, and unset means Claude Code. This is the hook's own statement. It is not
  proof: whoever starts a hook process chooses its environment.
- **The binding needs the right folder.** Under Antigravity a session stays bound only while
  its first workspace folder is the workspace the launch record names.
- **A launch binding names no host.** With tier 2, a separate agent account chooses
  the host. Each binding works once and lasts up to 15 minutes.
- **Browser tools.** In build-only and connected mode Antigravity's own browser tools are
  refused, as a browser MCP server is under Claude Code. Its web fetch (`read_url_content`)
  is refused for an address on a Salesforce org host and passes for any other.
- **No record after the call.** The Antigravity hook handles the before-call event only.
- **The call ID** is the conversation ID and the step number. It is not known to be unique
  when one step makes several calls.
- **`torque launch` cannot prove that the host calls the hook.** It tests the hook's entry
  and its answers before it starts the host. For either host, run
  `torque doctor --workspace W --client Acme` for the fuller check, using your workspace
  and client. A session without its hook is not gated.
