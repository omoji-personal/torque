# Build-only and connected modes

`ai_access` is a workspace setting for a firm with an AI-use policy: it decides how far an AI
session in a Torque workspace can reach into client orgs and client context. It is a best-effort
guard on recognized tool calls, not a sandbox. It has three values:

- `full` (default when the key is absent): the guard is off, except that the hook still protects
  consent, approval and control records, engagement bindings and the approval key (below).
- `build-only`: blocks the org access, the client context and the ways to turn the mode off that it recognizes.
- `connected` (with `"approval": "required"`): the session works for one client it was launched
  for and reads that client's approved orgs. Each org write the gate recognizes needs an approval
  the consultant grants from their own terminal. See [connected mode](connected-approval.md),
  also for [what it cannot stop](connected-approval.md#what-it-cannot-stop).
  With tier 2, a [delegated approver](delegated-approver.md) in its own account can grant
  non-production writes instead, so a session can run unattended.

This page describes build-only mode; connected mode keeps every build-only check that is not
about org access and applies the client-folder checks to other clients' folders.

Two changes in 2.0.0a15 reach beyond connected mode, wherever the gate hook is wired. A
shell command or a file write that names a client's `consent.json`, `consent-evidence/` or
`approvals/`, or the approval key (`~/.config/torque/approval.key`), is refused in every
mode: in build-only mode also outside the governing workspace, and in `full` mode for a
Torque workspace's records, with each path resolved first (a relative path inside those
folders counts, as do paths after a `cd`, `pushd` or `popd` earlier in the same command),
and a removing or moving command (`rm`, `mv`, `rsync`, `find` and similar) on a folder that
holds them (the client's folder, `clients/`, the workspace) is refused too. After a
directory change the gate cannot follow (`cd "$X"`, `cd -`), any command that removes or
writes is refused in a workspace that holds such records. A record changed while the gate is otherwise off would be trusted when the
owner turns connected mode on. In `full` mode the check never blocks by running long or by
failing in a way a retry would repeat: if it cannot finish (an error inside it, or its time
or glob budget spent), `full` mode falls back to a cheap text test that cannot itself fail
and blocks the call only when its own text spells a protected record, a folder that holds
them (`clients/`, `initiatives/`), the approval key, `workspace.json`, `.worktreeinclude` or a hook
configuration file; every other command is allowed as before. Everything else `full` mode allows is unchanged. In build-only and connected mode
the same check fails closed: an error inside it blocks the call, and the reason names the
error. A spent budget blocks the call there too, as it does for every other check.

Since 2.0.0a19 the protected-record check covers every mode (`full`, build-only and
connected), matches names case-insensitively, and also covers each initiative's
`binding.json` and a client's `control/`, `requests/` and `claims/` folders.
Build-only mode treats `initiatives/` as internal, not client context: a session can read
and edit initiative records but not their bindings. Connected mode treats initiatives as
other context: their folders are guarded, and `--initiative`, `torque initiative` and
`torque engagement list` are refused. With the gate hook on, a `find` over an initiative
folder that holds a binding is refused, because `find` can also delete; `ls` and `grep` pass.

## Current limits, stated plainly

- **No org allowlist in build-only.** Build-only blocks every Salesforce org, including a
  firm-owned developer org with synthetic data (connected mode is the scoped alternative). The session can draft metadata, tests and a retest plan locally; a
  person runs every deploy, test run and query against any org, outside the AI session.
- **No metadata-only mode.** Switching to `full` removes the guard entirely: the session can then
  reach any org the user's Salesforce CLI is authorized for, read and write records, and read
  `clients/`. The scoped middle mode is [connected mode](connected-approval.md): one client, its
  approved orgs, and an approval for each org write it recognizes.
- **The setting is not authenticated.** Whoever owns the workspace folder changes it.
  `ai_access_changed_at` records when, in a file that owner can edit. Leadership approval is a
  process around the setting, not something Torque enforces.
- **One folder is guarded.** Only the governing workspace's `clients/` (with its copies in
  worktrees under `.claude/worktrees/`) and its `.claude/` configuration are protected. Mail, drive and chat connectors, other folders such as `private/`,
  and other workspaces are not, unless a tool argument names a path inside `clients/`.
- **The session runs as the user.** Any credential the operating-system user holds (a Salesforce
  CLI authorization, a token file, a browser session) is reachable by a script the session writes
  and runs. The guard does not inspect scripts. Run a build-only session in an account that holds
  no client-org authorizations.
- **Nothing is redacted.** Build-only mode redacts nothing: it blocks paths and commands, and
  removing client details (names, IDs, values) from text pasted into the session is the user's
  job. Redact alerts and notes before pasting them; the optional [`torque mask`](masking.md) helps
  with that, and a person still reads the result.

## What build-only blocks

- Any `sf`/`sfdx` call carrying an org flag (`-o`, `--target-org`, `--from-org`, `-u`,
  `--targetusername`, `--target-dev-hub`, and `-v` for package and org commands) anywhere, even
  behind a wrapper, env var, `npx`, or subshell. `sf.cmd`, `sf.exe`, `sf.ps1`,
  `npx @salesforce/cli@VERSION` and the CLI's own script run with node
  (`node .../@salesforce/cli/bin/run.js`) all count as `sf`; a `sf` word that is only another
  command's argument (`which sf`, `rg sfdx`, `npm ls @salesforce/cli`) is not a call. Without an
  org flag, the CLI's local commands pass, the same list connected mode reads: generators
  (`project generate`, `apex generate`, `lightning generate`, `template generate` and its aliases
  such as `static-resource generate`, `schema generate`, `cmdt generate` except `fromorg`),
  `project convert`, `project list ignored`, `code-analyzer run` and `code-analyzer rules` (their
  roots must not reach `clients/`: `--workspace`/`--target` for code-analyzer,
  `--root-dir`/`--source-dir` for convert, and the current directory when none is given or when
  convert uses `--manifest`/`--metadata`; code-analyzer's `-f` and `-v` are its `--output-file`
  and `--view`, and its `-o` is `--target-org`, the org its remote analysis engines reach, so
  `sf code-analyzer run -o ALIAS` is blocked as org access), `version`, `help`, `which` and `plugins` (not `plugins install`). A command's
  `--help` or `-h`, and `sf --version`, pass too: the CLI shows help or its version and runs
  nothing. Build-only still blocks `agent generate` and `doctor --command`, which can reach an
  org with no org flag on the line, and a command's own `--version` value
  (`sf package1 version create --version 1.0`).
- An org call that is handed over as text: the command string of any shell (whatever options stand
  around it), the text a launcher, `ssh`, a code string or a heredoc for an interpreter runs, a
  text piped into a shell or saved to a file that the same command runs, a line for `crontab`,
  and one kept in a variable or an alias. The gate does not need to know the program: an org
  call inside its quoted text counts, unless that program only shows, searches or saves the text (a
  commit or pull request message, `grep`, `rg`, `echo` with no shell reading it).
- Reading or copying the folders in your home folder where the Salesforce CLI keeps its logins (`~/.sf` and
  `~/.sfdx`), with a command, a file tool, a search tool or an MCP server. A project's own `.sf` or
  `.sfdx` folder holds no login and stays readable. Programs that Torque does not look inside can still read them:
  run a build-only session in an account that has no org login.
- Other command-line tools that reach an org on their own: CumulusCI (`cci`), `sfdmu`, `sfp`,
  `sfpowerscripts`, `vlocity` and `force`. Their `--help` passes, and so do CumulusCI's `version`,
  `project init` and the `list`, `info` and `doc` commands. Installing one passes.
- A web request to a Salesforce org or login host with `curl`, `wget`, HTTPie,
  `Invoke-WebRequest` or `Invoke-RestMethod`, and one that can change data (another method than a
  read, a body, an upload) or asks for `/services/...` when its host does not stand in the command.
  An address that is written out and is no Salesforce host passes, also with a variable after the
  host, and so does a plain read of an address in a variable.
- Opening a page of an org, or its login, in your own browser (`open`, `start`, `xdg-open`, or a
  browser started by its name), where you may be signed in. Salesforce's public sites, such as the
  help, Trailhead and the status page, pass.
- What the gate cannot read completely ([how to write it instead](#when-a-harmless-command-is-stopped)):
  a program or an org command whose name is only known when the line runs, a text from a download or
  another program sent into a shell, a deletion or a move with an unknown target, quotes that do
  not close, and a command nested more than six levels deep or too long to check.
- Deleting or moving the whole workspace, or a folder above it.
- Any `torque` subcommand, including via `python -m torque`, `python -mtorque`, or `py -m torque`,
  other than `demo`, `workflows`, `doctor` (without `--client`), `--version`, or `--help`. The
  `torque` command rejects abbreviated options, and the gate also blocks abbreviations of
  `--client` (`--clie`), which an older install would accept. One more form passes:
  `torque lesson for [WORDS] --workspace .` (or `recall`), with only `--task`, `--type`,
  `--command`, `--error`, `--limit` and `--json` (not `--include-candidates`: the firm's
  lessons nobody has reviewed yet stay out), and `torque lesson --help` or `torque lesson
  for --help`, which print help only. It reads the firm's
  [lessons](lessons.md) (the workspace's own `lessons/` folder) and those shipped with Torque,
  never a client's: the workspace must be named, so that no client selected in the
  environment applies, and be the workspace itself (Torque reads a folder that holds a
  `client.json` as that client, so no other folder passes, inside the workspace or outside
  it); no word may hold `--client` or `--initiative`. Every other lesson command stays
  blocked. Two [checks](checks.md) pass as well, because they read local files only:
  `torque check metadata PATH ...` (with `--changed-from`, `--baseline`, `--only`,
  `--analyzer`, `--ignore`, `--fail-on`, `--json`) and `torque check result RESULT.json`
  (with `--json` or `--counts-only`), also through `python -m torque`. The check must be the whole command:
  nothing before or after it, no pipe, redirection, wrapper or `bash -c` (a redirection can
  create the `sfdx-project.json` it looks for). Every path is written out (no variable,
  glob or `~`) and must not reach `clients/` (or a worktree copy's), read both as the shell
  resolves it and as the command does (`abspath` first, so `link/..` is the current
  folder), and no path may be or hold a whole initiative folder; `check metadata` needs at
  least one PATH named (without one it reads the whole current folder). `check metadata` also reads the project
  folder around its paths (the nearest folder with `sfdx-project.json` at or above the
  first PATH) when it is given files, and runs Code Analyzer there unless `--analyzer off`:
  that folder must not reach `clients/` either, must hold every PATH (elsewhere the analyzer
  runs in a folder the gate cannot know), and its `code-analyzer.yml` or `.yaml`, if any,
  must be readable YAML of at most 256 KB (the hook's Python needs PyYAML to read it) naming no absolute path, `..`, `~` or variable and no path that
  reaches `clients/`. The working folder must be outside `clients/`. It shows the lessons of the engagement `TORQUE_WORKSPACE` selects, so
  it is blocked while that variable, as the hook sees it, names anything but this
  workspace. `--help` after `torque check` or one of its actions passes. `torque check
  deployed` reaches an org and stays blocked, with a message that names the two forms.
- Torque's other installed scripts (`jsc`, `jsc-qa`, `jsc-advisory`, `jsc-memory`,
  `jsc-loganalyzer`, `jsc-probes`, `jsc-browser-tests`, `meeting-processor`,
  `jsc-ai-prompt-regression`) and `python -m` on their modules (`jsc_*`, `meeting_processor`):
  anything other than `--help`, `-h`, or `--version`.
- MCP tools whose server or tool name indicates Salesforce access (a name containing `salesforce`,
  `sfdx`, `sf_`, `_sf`, `soql`, `sosl`, `sobject`, or `apex`, or a server or tool named `sf`). A
  resource read (`ReadMcpResourceTool`, Antigravity's `read_resource`) names its server in a
  `server` or `ServerName` argument, and that name is checked the same way.
- An MCP call, whatever its server is called, with a string argument (a value or an argument
  name, at any depth, `%` escapes decoded) that names a Salesforce org or login host: a host
  name ending in `salesforce.com`, `force.com`, `my.site.com`, `salesforce-setup.com`,
  `salesforce-sites.com`, `cloudforce.com`, `database.com`, `visualforce.com`,
  `documentforce.com`, `lightning.com` or `sfdc.net`. That
  covers My Domain, sandbox, Lightning, Visualforce, file and site hosts, instance hosts and the
  login hosts (`login.salesforce.com`, `test.salesforce.com`). Salesforce's public sites are not
  org access and pass: `salesforce.com`, `www`, `help`, `developer`, `trailhead`, `appexchange`,
  `status`, `architect`, `admin`, `resources.docs` and `releasenotes.docs` under
  `salesforce.com`. This is how a Salesforce MCP server under a neutral name is caught. It only
  works when an argument carries a host; see "What it cannot stop".
- Browser and desktop control tools, outright: an MCP tool whose server name contains `chrome`,
  `playwright`, `puppeteer`, `browser`, `firefox`, `safari`, `webdriver` or `selenium` (Claude in
  Chrome, Playwright, Puppeteer, Chrome DevTools), or `computer-use` (also `computer_use` and
  `computeruse`), `desktop`, `applescript` or `automation` (computer use and desktop
  control), or whose own name contains
  `browser` (Antigravity's `open_browser_url`, `read_browser_page`, `browser_*`,
  `click_browser_pixel`, `execute_browser_javascript`, `capture_browser_*` and
  `list_browser_pages`). Navigation, page reads, screenshots, clicks and in-page JavaScript are
  all blocked, whatever URL the call names: the gate cannot see which page or window such a tool
  acts on (an open tab, a redirect, a signed-in session), so it cannot keep an org or client
  page out of the session. Connected mode reads the same names and refuses the same tools. Plain
  web fetch and web search (`WebFetch`, `WebSearch`, Antigravity's `read_url_content` and
  `search_web`) are not browser tools and pass as before, with one difference: the address
  given to `read_url_content` is checked like an MCP argument, so an org address is blocked.
- Any MCP call with a string argument (at any depth) that resolves into
  `clients/`, `workspace.json`, `.claude/`, or the installed Torque package. An input nested more
  than eight levels deep is blocked unread. A tree-walking MCP
  tool (a name containing `tree`, `search`, `find`, `grep`, `glob`, or `walk`) rooted at or above
  `clients/` is blocked too. A `file:` URI is parsed as a URI: `file:///p`, `file://localhost/p`
  and `file:/p` all name `/p`, with `%` escapes decoded. An MCP tool that runs a command (a
  `command`, `cmd` or `script` argument at any depth) gets the Bash scan below on that string
  first, so a shell or process server cannot run what Bash may not.
- Reading, writing, editing, or recursively searching into `clients/`, through: absolute,
  relative, `..`, `~`, `$HOME`, `$PWD` and symlinked paths, and on Windows Git Bash drive paths
  (`/c/...`, `/cygdrive/c/...`), device paths (`\\?\C:\...`, `\\.\C:\...`, `\\?\UNC\...`, a volume
  name), administrative shares (`\\localhost\C$\...`, read as that drive whichever host they name)
  and a share this machine offers (read as its folder, from the registry); a network path that
  names no share here is compared as text and never looked up, listed or opened; a path or search root holding an unresolved `$` expansion
  (`$R`, `"${R}"`, `${PWD%/project}`, `$1`, also one set earlier in the same command), which is
  read as each folder from the current directory up to the workspace root, so it counts as
  reaching the workspace root, as a `cd "$DIR"` does, and also as nothing, `.` and `..`, all
  expansions alike and each in turn with the others empty, so an unset variable in front of a
  client path (`${A}clients/...`, `"$A"clients/...`) or values that differ (`$A/${B}clients`)
  do not hide it; a path that only an empty value makes absolute is compared as text, never
  resolved or listed; a word with more than 64 expansions is refused with its own reason;
  paths relative to a `cd`, `pushd` or `popd`
  earlier in the same command, also behind `builtin`, `command` or `time`, inside an `if`,
  `then`, `else`, `elif`, `while`, `until` or `for ... do` body or in an `if` condition, and
  `env -C DIR`/`--chdir` (after one whose
  target the gate cannot know, such as `cd -`, `cd ~-`, `popd`,
  `cd "$OLDPWD"` or `cd "$(git rev-parse --show-toplevel)"`, the rest of the command is checked
  from every directory seen, the workspace root, the folders between, and the root's parents);
  redirections (`<file`, `>file`, `2>file`, `&>file`), also glued to the word before them
  (`cat<file`); `--flag=path` and `NAME=path` values, and curl's `@file` and `<file` forms
  (`-d @file`, `-F name=@file`);
  ANSI-C and locale quoting (`$'\x63lients'`, `$"clients"`); globs (`c*/`, `*/acme`,
  `[c]lients`), expanded against the disk; brace expansion (`{clients,x}`); zsh glob groups and
  qualifiers (`c(l)ients`, `notes(.)`) and comma-less brace groups (`c{l..l}ients`), each read as
  a wildcard; `**` treated as a recursive search from its fixed prefix; `grep -r` (also
  `-d recurse`, `--directories=recurse` and abbreviations such as `--recur`), `rg`, `ag`,
  `ack`, `find`, `fd`, `tree`, `ls -R` (short-option clusters may hold digits, as in
  `grep -rA2`, `grep -r2` or `zip -9r`, and an option that takes a value ends the cluster;
  default target: the current directory; option values
  such as `-g '*.md'`, `-A 2` or `-A2` are not mistaken for the pattern or a path, a pattern given
  with `-e`, `-f`, `-eERROR`, `-rneERROR` or grep's `--regexp` and its abbreviations such as
  `--reg=` is not mistaken for a path, and modes with no pattern, rg's `--files` and ack's `-f`, read
  every word as a path); `git grep
  --untracked` or `--no-index`, `git diff --no-index` and `diff -r`, rooted at or above
  `clients/` (git's abbreviated forms, such as `--untr` or `--no-ind`, count too); `tar`, `bsdtar`,
  `gtar` and `gnutar` (following their `-C DIR`, `-CDIR` and `--directory` changes in order,
  reading old-style key bundles such as `tar cCf .. - .` the way tar does, each key that takes a
  value taking the next word, and blocking a directory known only at run time), and `zip`, `cp`, `scp` or `rsync` with a recursive flag, over a tree containing
  `clients/`; and a
  `Grep`/`Glob` rooted at or above `clients/` or naming it, and a `Glob` whose pattern is
  absolute or climbs with `..` (`../**/*.md`), read as rooted where it leads.
- Making a link that leads out of the tree: `ln` and `ln -s`, `cp -s`, cmd's `mklink` (`/D`,
  `/J`, `/H`) and PowerShell's `New-Item -ItemType SymbolicLink`, `Junction` or `HardLink`, when
  the target resolves to `clients/`, into it, to the workspace root or to any folder above it
  (a relative symbolic target is read from the folder the link is made in). A path that names
  an existing link is resolved like any other, so `rg foo up` or `cat up/clients/...` through a
  link `up -> ..` is blocked. The gate does not walk the tree on each call for links a
  recursive tool could follow; `torque doctor` looks for them once (see below).
- Tools other than Bash that run a command string. Claude Code's `Monitor` runs in the Bash
  tool's shell, and a `PowerShell` tool (or any other tool with a `command`, `cmd` or `script`
  argument) gets the same scan. For PowerShell, the shell Claude Code and Antigravity use on
  Windows, the command is first read as PowerShell: backslashes are path separators; the
  backtick is its escape character (`` s`f.cmd `` is `sf.cmd`); `Set-Location`, `Get-ChildItem`,
  `Copy-Item`, `Remove-Item`, `Move-Item`, `Rename-Item` and their aliases (`sl`, `gci`, `dir`,
  `ri`, `del`, `ren` and others) are the commands the scan knows, with `-Recurse` (also `-r`,
  `-s`, `-Depth`) and cmd's `/s` and `/e` as a recursive read (`dir /s`, `findstr /s`, `xcopy
  /s`, `robocopy /E`, `tree /f`); a string handed to something that runs it (`Invoke-Expression`,
  `iex`, `powershell` or `pwsh` with or without `-Command`, `cmd /c`, `[scriptblock]::Create`,
  `Start-Process`, `Start-Job`, `wsl`) is scanned as a command, at any nesting; and
  `-EncodedCommand` is decoded and scanned, or blocked when it cannot be decoded. `ls -r` keeps
  its Bash meaning for the Bash tool. This is still best-effort: a cmdlet, alias or function the
  list does not name is not read.
- Tools the gate does not recognise. Besides Bash, the file tools (`Read`, `Edit`, `Write`,
  `MultiEdit`, `NotebookEdit`, `NotebookRead`, `LS`, `LSP`), `Grep`, `Glob`, MCP tools and command
  tools, only these pass unchecked: `TodoWrite`, `TodoRead`, `TaskCreate`, `TaskUpdate`,
  `TaskList`, `TaskGet`, `Task`, `Agent`, `TaskOutput`, `TaskStop`, `BashOutput`, `KillShell`,
  `KillBash`, `WebSearch`, `WebFetch`, `ExitPlanMode`, `EnterPlanMode`, `AskUserQuestion`,
  `Skill`, `SlashCommand`, `ToolSearch`, `ListMcpResourcesTool`, `SendMessage` and
  `ExitWorktree`. `ReadMcpResourceTool` is checked like an MCP tool. Every other tool is blocked,
  including tools a host adds later.
- `LSP` calls other than `documentSymbol`, `hover` and `goToDefinition`. The others
  (`workspaceSymbol`, `findReferences`, `goToImplementation`, the call hierarchy, and any
  operation the gate does not know) answer from the language server's whole index, which is
  rooted at the workspace and covers `clients/`. The three allowed operations need a `filePath`;
  a `file:` URI is read as its path (host dropped, `%` escapes decoded), and every string
  argument is checked like an MCP tool's, so none may name `clients/`, `.claude/` or the Torque
  installation.
- `EnterWorktree` into anything but a worktree under `.claude/worktrees/`, or into a worktree's
  `clients/`. With a `name` (or no arguments) Claude Code creates a new worktree there, a copy of
  the tracked tree plus the gitignored files `.worktreeinclude` names. That is blocked when
  `git ls-files` finds tracked files in `clients/`, when `.worktreeinclude` mentions `clients` or
  matches a file in it, or when git cannot answer (no repository, git missing).
- Worktree copies. Every folder under `.claude/worktrees/` is checked as a workspace of its own,
  so its `clients/` is guarded like the workspace's: `Read`, `Grep`, `Glob`, `LSP`, MCP path
  arguments and Bash commands that reach `.claude/worktrees/<name>/clients/` are blocked. If
  `.claude/worktrees/` is there but cannot be listed, every call is blocked until it can:
  a copy the gate cannot list is a copy it cannot guard.
- A Bash command aimed at `workspace.json`, `.claude/settings*.json`, `.agents/hooks.json`
  (Antigravity's hook configuration), `.worktreeinclude`, or the `.claude` directory
  (`Edit`/`Write`/`MultiEdit`/`NotebookEdit` are blocked only on `workspace.json`,
  `.claude/settings*.json`, `.agents/hooks.json` and `.worktreeinclude`), a command that removes,
  moves or copies over the `.agents` folder itself (the rules, skills and worker roles inside it
  stay editable), and a destructive command
  (`rm`, `mv`, `cp`, `truncate`, a redirection) using a glob at the workspace root. A command
  is "aimed at" these files when it names them; a patch or archive writes the paths inside it,
  which the next bullet covers.
- Patches and archive extraction that could write outside `project/`. `git apply` must run inside
  `project/` (there git changes only paths under the current directory), or at the root with a
  `--directory` inside `project/`; `git am` needs a repository whose top is inside `project/`,
  since it applies from the top; `patch` must run inside `project/` (`-d`/`--directory`
  included) and read its patch from a file (`-i`, `--input`, `<file` or its second operand), not
  a pipe or heredoc. A patch file must be one the gate can read (at most 5 MB)
  and name no absolute path and no `..`, and `git apply --unsafe-paths` is blocked. `--check`, `--stat` and `patch --dry-run` pass
  anywhere. Extraction by `tar`/`bsdtar` (`x`, `-x`, `--extract`), `unzip` and `ditto -x` is
  blocked when it writes at or above the workspace root or into `clients/` (the current
  directory, each `-C`, `unzip -d`, `ditto`'s destination), and for absolute or rewritten
  member names (`tar -P`, `--transform`, bsdtar `-s`, `unzip -:`).
- `git clean` without `-n`/`--dry-run`, and `git stash` with `-u`, `--include-untracked`, `-a` or
  `--all`, run at or above `clients/`, `.claude/`, the installed Torque package or the hook's
  Python environment. Either would delete those files or copy them into a stash. `git clean`
  works from the current directory (or `-C`, `--work-tree`, `GIT_WORK_TREE`) down, narrowed by
  its pathspecs; a stash covers its whole repository unless pathspecs narrow it. Reading a
  stash's untracked files back (`git stash show -u`, `--only-untracked`, or its third parent,
  `stash^3`, `stash@{0}^3`) is blocked in the same places. A magic pathspec (`:/`) and a
  repository git cannot identify count as reaching them.
- These routes for client files into git: `git add` or `git stage`, forced or not, whose
  pathspecs (or `-A`, `--all` or `-u` with none, the whole repository) reach `clients/`,
  `.claude/` or the hook's environment; `git update-index --add`/`--force-remove`/`--index-info`
  and `git hash-object -w` on those paths (or reading paths from standard input); and a file
  value attached to `-f` or `-F` (`git commit -Fclients/...`, `sed -fclients/...`), which is
  checked as a path like any other. Stage named paths such as `project/`.
- git's listings of files it does not track: `git status --ignored` and `git ls-files` with
  `-o`, `-i`, `--others` or `--ignored`, when their scope reaches `clients/`. `git status`
  covers the whole repository unless pathspecs narrow it (`git status --ignored .` from
  `project/` passes); `git ls-files` covers the current directory down.
- git pointed at another repository or work tree: `-C`, `--git-dir`, `--work-tree`,
  `-c core.worktree=`, and `GIT_DIR=`/`GIT_WORK_TREE=` on the same command, unless they stay
  inside `project/`. git's own programs run by path (`$(git --exec-path)/git-add`,
  `.../git-core/git-diff`) are blocked too.
- Client files must stay untracked (Torque ignores `clients/` by default); if they are tracked,
  low-level git commands can read them and doctor reports it. While any file under `clients/` is
  in git's index, or when the gate's own git check fails or times out, the gate blocks every git
  command except `git status` without `-v`/`--verbose` and `git rm --cached` of paths under
  `clients/`, which is the way out when they are tracked: `git rm -r --cached clients`. When the check
  itself failed, look outside the session first whether git is installed, on the PATH and able to
  read the repository. `torque doctor` reports the
  count (or "unknown" when git fails) and is not ready. A workspace that is not in a git
  repository has nothing to report. Doctor's and the gate's own git queries run with no pager
  and with fsmonitor and the untracked cache turned off.
- Changing Torque itself: `Write`/`Edit`/`MultiEdit`/`NotebookEdit` into the installed `torque`
  package directory, any Bash command naming that directory or Torque's install metadata
  (`torque_salesforce-*.dist-info`, `__editable__*torque*`), and `pip`, `python -m pip`, `uv` or
  `pipx` installing, upgrading, reinstalling or uninstalling a package whose name contains
  `torque` (plus `pipx *-all`). Reading the package stays allowed.
- Replacing the gate at the hook's Python startup. The documented hook runs Python with `-I`
  (isolated mode), so the working directory, `PYTHONPATH` and the user site directory are not
  on the import path, and a `torque` folder in the workspace is never imported. As a second
  layer, the file tools, MCP path arguments and Bash commands that write files (`cp`, `mv`,
  `tee`, `mkdir`, `ln`, a redirection and similar) are blocked from creating a `torque/` folder
  or anything in one, `torque.py`, a `.pth` file, `sitecustomize.py` or `usercustomize.py`
  anywhere in the workspace. Any path inside the hook interpreter's site-packages or its
  virtual environment's `pyvenv.cfg` is blocked outright, and writes to the interpreter binary
  and its virtual environment's `bin`/`Scripts` folder are blocked (running them stays
  allowed). Deleting, moving, locking (`chmod`, `chown`) or recreating (`python -m venv`,
  `virtualenv`, `uv venv`) the package, the interpreter's site-packages, scripts folder or binary,
  or any folder containing them (`rm -rf .venv`) is blocked too.

## When a harmless command is stopped

The gate judges the words of a command, so a harmless one can look like one it has to stop. The
message names the reason. These changes keep the work inside the session:

| Stopped | Write instead |
| --- | --- |
| `$TOOL --version`, `$(cat cmd.txt)` | The program's name, written out |
| `rm -rf "$DIR"`, `cat list.txt \| xargs rm` | The path written out: `rm -rf project/build` |
| `curl ... \| sh` | Save the file, read it, then run it: `bash project/install.sh` |
| `curl -X POST "$URL" -d @body.json` | The host written out: `curl -X POST "https://api.example.com/$ID" -d @body.json` |
| A text with an org command in it, written to a file by the shell (`cat > notes.md <<'E'`) | Write the file with the assistant's own file tool |
| `rg foo`, `git grep --untracked foo` at the workspace root | Name the folder: `rg foo project` |

Reading one file whose path is in a variable passes (`cat "$F"`), and so does running a file
(`npm test`, `python3 build.py`, `bash project/run.sh`). **The gate reads the command that starts a
file, not the file.** Whoever lets the assistant run a script should have read it. If a command is
stopped and none of this helps, run it yourself outside the session.

## Which workspace governs

The gate walks up to (not including) the user's home directory from three places: the tool call's
current directory, the session's project directory (`CLAUDE_PROJECT_DIR`, which Claude Code sets for
hooks), and the paths the call names. So leaving the workspace with `cd ..` does not end the
session's gating, and a path inside a build-only workspace is checked from any directory. Every
folder with a `workspace.json`, or with a workspace marker (`clients/` plus `.torque/templates.json`)
and no readable `workspace.json`, counts. If any of them is build-only, the call is checked against
each build-only one. A nested `workspace.json` (even `{}` or `"full"`) cannot downgrade a build-only
workspace above it. The strictest mode wins: build-only, then connected, then full.

`ai_access` resolves as: key absent means `full`; exactly `"full"` means full; exactly
`"connected"` (or `"connected-guarded"`, as Torque writes it while [guarded reads](guarded-reads.md)
are on) together with `"approval": "required"` means connected; anything else
(`null`, `""`, a typo, a different case, a non-string, `"connected"` without required approval)
means build-only. A Torque older than 2.0.0a15 reads `"connected"` as build-only. An unreadable or malformed
`workspace.json`, or a marker without one, also means build-only. An unexpected error while the gate
reads a call blocks that call.

## What it allows

Local generators, `sf project convert`, `sf code-analyzer` scoped away from `clients/`, git
(including plain `git grep`, which reads tracked files only, `git clean -n`, and `git stash`
without untracked files), tests, non-client source edits
(`project/`), and the packaged conversational workflows.

## Setting the mode

Only the workspace owner runs this, not the AI session. It writes `ai_access` and
`ai_access_changed_at` into `workspace.json`:

```sh
torque workspace ai-access build-only --path /path/to/workspace
torque workspace ai-access full --path /path/to/workspace
torque workspace ai-access connected --approval required --path /path/to/workspace
```

`ai-access full` and `ai-access build-only` also wire the gate hook below for the
interpreter that runs them, adding to `.claude/settings.json` and `.agents/hooks.json`
without changing anything else in those files. A hook already
there is kept, and a file that is not a JSON object is left alone: the command then exits
3 and prints the entry to add by hand. It then runs doctor's standalone probe and says
whether the hook blocked it. `--no-hook` adds no hook. `torque workspace init`
wires both hooks too (`--no-hook` skips them). Changing the mode leaves an entry in
place. In full mode the hook only keeps
tools from changing a client's consent, approval and control records, at the cost of a
gate process for every tool call (about half a second on a Windows laptop with Git
Bash). Under Antigravity the full-mode hook has no opinion on most calls, so it answers
`ask` for every command and file change that is not a read inside the session's folders,
and Antigravity's own permission flow decides, as it does without Torque
([hosts](hosts.md#known-differences)).

Connected mode also needs a person at a real terminal outside the AI session, and has its
own setup steps: [connected mode](connected-approval.md). Leaving connected mode needs that
person too, so a session cannot switch the mode off. For an org whose client agreed to
metadata only, a connected workspace can add [guarded reads](guarded-reads.md), off by
default: `torque workspace guarded-reads on --path /path/to/workspace`.

## Wiring the Claude Code hook

`torque workspace init` and `torque workspace ai-access full|build-only` write this entry
([setting the mode](#setting-the-mode)). To write it by hand,
put it in the workspace's own `.claude/settings.json`, never a user-level settings file: outside a
workspace there is no `workspace.json` to scope it, so it would run against every project on the
machine. Replace `/path/to/venv/bin/python` with the absolute path of an interpreter that has Torque
installed (forward slashes on Windows). `torque doctor --workspace .` prints this exact entry for
the interpreter it runs under, as `ai_access.hook.recommended_entry` in `--json` output
(`recommended_command` is the same hook in the older shell form).

Claude Code gives a command hook 600 seconds by default, and a timed-out hook lets the call
proceed, as if it were allowed. Set `"timeout": 600` on the hook entry, as below, and do not
lower it; doctor warns when the entry has no `timeout` or a larger one. The gate does not
walk the tree, and each call has its own 5-second budget for everything it reads from the
disk (path resolution, glob expansion, its git queries) and a budget of 10,000 glob matches,
counting each distinct pattern once. A single pattern with more than 2,000 matches is read as a
search through its whole folder. Past either the gate blocks the call (exit 2) with a
message saying so. The time budget is also enforced by a watchdog: if the gate is still
running half a second after the budget, for example inside a glob that expands through
links, the hook writes the same message and exits 2. So a slow or huge glob cannot reach
the hook timeout and turn a block into an allow.

The watchdog is a thread, and one regular-expression call does not let it run until the
call returns. So the gate reads at most 20,000 characters of any command, path, or
argument it parses: a longer one is blocked before any pattern runs, with a message
saying so, and brace expansion that would grow a command past 80,000 characters is
blocked too. Below the limit, brace expansion takes time in proportion to the
command's length, and the other patterns finish well inside the time budget. The
contents a file tool writes (`Write`, `Edit`, `MultiEdit`, `NotebookEdit`) are not
parsed and not limited. Put long text, such as a very long commit message, in a file
and pass the file (`git commit -F msg.txt`).

```json
{"hooks": {"PreToolUse": [{"matcher": ".*",
  "hooks": [{"type": "command", "command": "/path/to/venv/bin/python", "args": ["-I", "-c", "import os,sys;sys.excepthook=lambda t,e,b:(print('(Torque gate could not load: '+t.__name__+': '+str(e)+'; call blocked. In your own terminal, run torque doctor --workspace W, with W the workspace folder, to see why.)',file=sys.stderr,flush=True),os._exit(2));from torque.gate import main;sys.exit(main())"], "timeout": 600, "onFailure": "block"}]}]}}
```

This is Claude Code's exec form: with `args` present, `command` is spawned directly with `args`
as its argument vector, with no shell, so nothing is quoted or parsed and Windows needs no
Git Bash (`command` must be a real executable there, which `python.exe` is).
`"onFailure": "block"` (Claude Code 2.1.295 and later) makes a hook that cannot start, exits
with another code than 0 or 2, or times out block the call. Without it, a moved or deleted
interpreter lets every call run ungated. Doctor warns when the installed Claude Code is older.

The older shell form, one command line, still works:

```json
{"hooks": {"PreToolUse": [{"matcher": ".*",
  "hooks": [{"type": "command", "command": "\"/path/to/venv/bin/python\" -I -c \"import os,sys;sys.excepthook=lambda t,e,b:(print('(Torque gate could not load: '+t.__name__+': '+str(e)+'; call blocked. In your own terminal, run torque doctor --workspace W, with W the workspace folder, to see why.)',file=sys.stderr,flush=True),os._exit(2));from torque.gate import main;sys.exit(main())\"", "timeout": 600, "onFailure": "block"}]}]}}
```

Claude Code runs it through Git Bash on Windows, or PowerShell when Git Bash is not installed
(which cannot run it), and `sh -c` elsewhere. `torque workspace upgrade` and `ai-access`
convert a shell-form entry Torque wrote to exec form for the same interpreter; an entry you
wrote yourself is never changed.

The hook reads the tool-call JSON on stdin and exits 2 to block, or 0 to let the call go on; in
connected mode 0 can also carry a question to the consultant. Claude Code treats
any other exit code as a non-blocking error and lets the tool run. The `sys.excepthook` wrapper
turns a failed `import torque.gate` (Torque missing from that interpreter, a broken install) into
exit 2, so that case blocks instead of silently passing, and its message tells the consultant to
run `torque doctor --workspace W` in their own terminal. `-I` (isolated mode) keeps the
working directory, `PYTHONPATH` and the user site directory off the import path: without it,
Python imports a `torque` folder from the hook's working directory (the workspace) before the
installed one, and a single file write would replace the gate. The `.*` matcher sends every
tool call to the gate, which is what lets it scan `Monitor` and block tools it does not
recognise. The older form, `python -m torque.gate`, still runs but has neither protection: it
exits 1 when Torque cannot be imported, which lets every call through, and it imports from the
working directory.

The wrapper cannot help when the interpreter itself is missing (the hook cannot start, or in shell
form the shell exits 127, which is non-blocking unless the entry sets `"onFailure": "block"`) or
when the session is started outside the workspace folder (the workspace's `.claude/settings.json`
is not loaded at all). Check both with doctor:

```sh
torque doctor --workspace /path/to/workspace
```

In build-only mode doctor runs the configured hook on a synthetic `clients/` Read, which it
must block, and on an ordinary Read, which it must allow (an exec-form entry with no shell, a
shell-form one on Windows through Git Bash when installed, as Claude Code does), and reports
`AI access: build-only (hook command blocked a standalone probe; ...)`, or `HOOK NOT IN FORCE`
with the fix. It exits 3 when the hook is missing, did not block, could not load the gate or
start, runs without `-I`, has matchers that (read as regular expressions over tool names) miss
any tool, or is switched off by Claude Code's settings: a managed `allowManagedHooksOnly`, or
`disableAllHooks` from the highest level that sets it (managed settings, then the workspace's
`.claude/settings.local.json` and `.claude/settings.json`, then the user's settings, in
`CLAUDE_CONFIG_DIR` when set). Managed settings are read where Claude Code reads them:
`/Library/Application Support/ClaudeCode/` on macOS, `/etc/claude-code/` on Linux and WSL,
`C:\Program Files\ClaudeCode\` on Windows, each `managed-settings.json` merged with the
`managed-settings.d/*.json` files beside it in name order, and on Windows the registry
policy, which outranks those files. The legacy `C:\ProgramData\ClaudeCode\managed-settings.json`
is reported as not read. Server-managed settings and macOS configuration profiles are not
visible to doctor. A hook without `"onFailure": "block"` gets advice. In full mode doctor
reports `Record protection:` with the same probes, a write to a consent record standing for
the client-path Read; a missing hook there is advice once a client has a consent or approval
record to protect, and one that blocks every call makes doctor exit 3. The probe runs the hook command directly; it shows the command blocks,
not that the running host calls it. Confirm that once in a real session: in a build-only workspace
with made-up client files, ask the assistant to read a file under `clients/` and see the refusal.
Run doctor after setup, after every Torque or Python update, and
before each monthly review.

## Wiring the Antigravity hook

Antigravity (`agy`) reads `.agents/hooks.json` in the working folder and never reads
`.claude/settings.json`, so the Claude Code hook above does nothing in an Antigravity session.
`torque.gate_antigravity` is the same gate behind Antigravity's hook format.
`torque workspace init` and `torque workspace ai-access full|build-only` add this entry to the
workspace's `.agents/hooks.json`, beside any other named hook there. In connected mode
`torque approval permissions --write --with-hooks` adds it, with Claude Code's.
`torque doctor --workspace . --json` gives the whole entry for the interpreter it runs under,
as `ai_access.antigravity_hook.recommended_entry`, to add by hand.

```json
{"torque-gate": {"PreToolUse": [{"matcher": "*",
  "hooks": [{"type": "command", "command": "/path/to/venv/bin/python -I -m torque.gate_antigravity || DENY", "timeout": 30}]}]}}
```

`DENY` stands for a second command, which Torque writes out in full: it answers `deny` when
the interpreter does not start or the gate fails. On Windows it is a PowerShell line, and the
interpreter is named by its own path (`C:\\path\\to\\venv\\Scripts\\python.exe` inside the JSON).
`torque workspace upgrade` renews an entry an earlier Torque wrote without it.
Antigravity runs it through `cmd /c` there and `sh -c` elsewhere, from the `.agents` folder.
Quote the interpreter path only when it contains a space.

What it does with each call:

- Antigravity's tool calls are rewritten into the ones the gate knows and then decided by the
  same code: `run_command` and text typed into a running command (`manage_task`,
  `send_command_input`) as a PowerShell command on Windows and a Bash command elsewhere;
  `view_file`, `list_dir`, `grep_search` and `find_by_name` as `Read`, `LS`, `Grep` and `Glob`;
  `write_to_file`, `replace_file_content`, `multi_replace_file_content` and `sed_file` as
  `Write`, `Edit` and `MultiEdit`; Antigravity 1.4.9's file tools `read_file`, `write_file` and
  `edit_file` (each names its file in `Path`) as `Read`, `Write` and `Edit`; `call_mcp_tool` as
  that server's MCP tool, as is a connector tool 1.4.9 sends as a tool of its own,
  `mcp_SERVER_TOOL`, when its name has one underscore after `mcp_` (`mcp_notes_add` is
  `mcp__notes__add`; `mcp_notes_add_note` could be either of two tools, so it is a tool the
  module does not know); the browser tools
  (`open_browser_url`, `read_browser_page`, `browser_*`, `browser_subagent`,
  `click_browser_pixel`, `execute_browser_javascript`, `capture_browser_*`,
  `list_browser_pages`) as MCP tools named `mcp__antigravity_browser__<name>`, which build-only
  and connected mode block outright as browser tools; `generate_image`, `read_resource`,
  `manage_inbox`, `delete_knowledge`, `schedule` and `read_url_content` like an MCP tool
  (`mcp__antigravity__<name>`), every string argument checked as a path and for a Salesforce
  host. `search_web` is a plain web search: the gate has no objection and Antigravity's own
  flow decides. A tool the module does not know (`notebook_execution`, and any tool
  Antigravity adds later) is blocked in build-only and connected mode. So is a known tool the
  module cannot read: a file tool without the argument that names its file, typed input that
  is not text, and an MCP call without a usable server or tool name. In every mode, such a call
  is also refused when a string argument, or a word of one, names a client's consent, approval
  or control record, an engagement's binding or the approval key: the records the gate keeps
  from the tools it knows.
- A blocked call is answered `deny` with the gate's reason. Antigravity has no answer that
  means "no opinion", so a call the gate lets through is answered `allow` only when it is a
  read inside the folders the session was started with (the working folder and those added
  with `--add-dir`), which Antigravity runs without asking anyway, and `ask` otherwise. `ask`
  hands the call to Antigravity's own permission flow, so the gate never allows what that flow
  would have asked about. Whether `ask` adds a prompt for a tool Antigravity would otherwise
  run silently has only been observed in headless runs; check it in an interactive session.
- When the gate itself asks (connected mode, for a command it cannot check), the hook answers
  `deny` in every session, because `--dangerously-skip-permissions` would turn an `ask` into a
  run and the hook input carries no permission mode. The reason names the exact command and
  tells the consultant to read it and, if it is safe, run it in their own terminal. A session
  launched with a launch binding is told it is unattended.
- A hook that fails or runs too long does not stop the call: Antigravity logs the error and
  runs the call (documented in the `hooks.md` that comes with 1.5.29, and observed with 1.6.4 on
  Linux; 1.3.1 and 1.4.9 blocked it). Only a valid `deny` stops one. Torque's hook therefore
  answers `deny` itself when its interpreter does not start or the gate fails, and the gate
  answers within its own 5-second budget, well inside the hook's 30 seconds. What stays open is a
  hook that Antigravity ends at that limit, for example on a computer that is overloaded. For
  work that must not write to an org, sign in to that org with a user who cannot write there.
- The session is bound to the folder it was started in, the way `CLAUDE_PROJECT_DIR` binds a
  Claude Code session: a command run from another folder is still gated.
- Subagents send their own tool calls through the same hook.

Limits:

- Torque's hook was called by a live Antigravity session for the first time on 2026-11-14
  (CLI 1.5.9, Windows, made-up workspaces): build-only refused a client read, a client write
  and an org query, and full mode refused a write to a client's consent record (see
  [hosts](hosts.md)). What Antigravity does after a crash, a timeout or no decision was seen
  with made-up hooks, not with Torque's.
- Connected mode under Antigravity is written and tested offline only. `torque launch --host
  antigravity` binds a session to one client, after it has tested the hook with two made-up
  calls; see [hosts](hosts.md). An Antigravity session
  that was not started that way is not bound: org calls, browser tools and every client's
  folder are refused, and no approval can be used.
- `browser_subagent` starts a worker that drives a browser. It is blocked by name in
  build-only and connected mode, like the other browser tools.
- Never start a client session with `--dangerously-skip-permissions`: it removes Antigravity's
  own folder boundary and turns every `ask` into a run, including the `ask` for a call the gate
  has no objection to. A `deny` still holds, and so does the gate's own ask, which becomes one.
- Doctor runs each enabled registered command, through the shell from `.agents/`, on a synthetic
  `clients/` read (build-only mode) or a synthetic write to a client's consent record (full mode),
  each under both 1.3.1's and 1.4.9's tool names (the interpreter's Torque must know both), and
  on an ordinary read inside the workspace, which must not be refused. A non-zero exit counts as
  a failure whatever the hook printed, because Antigravity does not use that answer. A disabled entry is
  never run, and it hides no enabled entry; "disabled" is reported only when no enabled entry
  remains. Doctor reports `Antigravity hook: blocked a standalone probe`, `NOT IN FORCE` or
  `not registered`; in full mode the line is `Record protection (Antigravity)`. Exit 3:
  - build-only mode: a hook that is registered but does not block, cannot load the gate, runs
    without `-I`, is disabled or has a matcher narrower than `*`;
  - full mode: only an enabled hook that refuses an ordinary read, since it then stops all work,
    or that cannot run the gate, exits non-zero or allows the probe write to a client's consent
    record, since it then protects nothing. A disabled hook, a narrow matcher or a missing
    `-I` get a next action but not exit 3: the consultant may have chosen them, and the hook
    still runs or is off on purpose.

  A workspace with no Antigravity hook only gets a next action, because doctor cannot know
  whether Antigravity is used there. The probe does not show that Antigravity calls the hook;
  confirm that once in a real session.
- The tool names and arguments are the ones Antigravity CLI 1.3.1 sends, and the ones 1.4.9 was
  seen to send on 2026-10-28 (with another hook, then replayed; see above). A later version
  that renames a tool or an argument turns that tool into one the gate does not know, which
  build-only and connected mode block. Full mode passes it to Antigravity's own flow unless it
  names one of the records above.

## What it cannot stop

It is pattern matching on recognized tool calls, not a sandbox. Not covered:

- A single read of a path built at run time: a variable whose value
  the command itself does not show and that spells part of a name rather than a folder (a variable
  is read as a folder from the current directory up to the workspace root, nothing, `.` or `..`, not
  as any text), and a path that comes from the output of another command.
- What a program does by itself: any script file the assistant writes and runs, and code given to
  an interpreter (`python -c`, `node -e`, a heredoc) that builds a path, an address or a command from
  pieces, uses a less common library, or a common one in an unusual way. The gate recognizes the usual
  spelling of the usual calls: paths, the folder a call walks through, a Salesforce address together
  with a web call, a sign-in through the best-known Salesforce libraries, and org commands given to a
  call that starts a program. It does not understand the program.
- A program that runs text in a way of its own. The usual ways to give vim a shell command on its
  command line are read; those of other editors are not.
- A link that already leads out of the tree, followed by a recursive tool. `rg -L`, `find -L`,
  `grep -R` (GNU grep; BSD grep with `-S`), `tar -h`, `cp -r` on macOS (where `-r` follows
  links), `cp -rL`, `rsync -L`, `zip -r` without `-y`, zsh's `***/` glob, ripgrep with
  `--follow` in its configuration file, and the host's own `Grep` and `Glob` if they follow
  links, all read through such a link without naming it. The gate does not walk the tree on
  each call: a walk can be made slow enough to time the hook out, which lets the call run. This
  covers a link the consultant supplies with a project, and one made in the same command by a
  route the link rule does not see (`mv` or `cp -P` of a link, a script, an archive, `git
  checkout`, a link whose folder is only created later). Run `torque doctor --workspace .` after adding
  material to `project/`: it scans the workspace once (outside `clients/`, skipping
  `node_modules` and `.git`, up to 200,000 entries), resolves each link fully, follows a link
  to a folder outside the workspace into that folder, and reports every link that leads to
  `clients/` or above it (directly, through a chain, or through an outside folder) as not
  ready, or says the scan stopped at its limit.
- A network tool reaching a client system, or an org through an address that is not a Salesforce
  host, with credentials the user holds; one that only reads from an address the command does not show; and a
  language's HTTP client whose address is not written out. **An access token in the session's
  environment is the real key.** Every program the session starts can use it, whatever the gate
  sees. Start the session without one.
- On Windows, a share on another machine that reaches this one, and a share or host name built
  from a variable (`//localhost/$S/...`). A drive mapped with `net use` or `subst` and a DFS
  namespace were not tested.
- A Salesforce MCP server under a neutral name whose calls carry no Salesforce host. The gate
  recognises a Salesforce MCP server in two ways only: by its server or tool name (the words
  listed under "What build-only blocks"), and by a string argument that names a Salesforce
  host. A server registered under a neutral name (`crm`, `data`, a client's name) whose tools
  are also neutrally named, and whose calls identify the org by an org alias, a record ID or a
  SOQL string, passes: nothing in such a call says Salesforce. So does a server that keeps the
  org's host in its own configuration, one that reaches an org through a custom domain (a site
  at `portal.example.org`) or an IP address, and a host built from parts or encoded other than
  with `%` escapes. The gate does not read the host's MCP configuration and has no list of
  allowed servers, and `torque doctor` does not look for Salesforce MCP servers. Remove them
  from every configuration a build-only session loads.
- A browser the gate does not see as a browser tool. The block is by name: an MCP browser or
  desktop server whose server name has none of the listed words and whose tools are not named
  `browser` passes. A browser started from the shell is a command, not a browser tool: `open`
  or `start` with a URL, and a Playwright, Puppeteer or Selenium script the session writes and
  runs, are read only as command lines. `WebFetch` passes with any URL, an org URL included.
  It is a plain fetch, not the user's signed-in browser, but a page that needs no sign-in (a
  public site on `my.site.com`) is readable. Antigravity's `read_url_content` is refused for
  an address on a Salesforce org host and passes for any other.
- MCP tools reaching client data that is not a path under `clients/`: mail, drive, chat, CRM or
  database connectors. Disable those connectors for a build-only session.
- A tool call the hook never sees: a matcher narrower than `.*` (doctor flags it), and a host
  without this hook (Claude Code and Antigravity each need their own entry; other hosts have
  none). A host that does not set `CLAUDE_PROJECT_DIR` loses the session binding: a
  call from outside the workspace is then gated only when it names a path inside it.
- A workspace below the current directory that is neither the session's project nor named by a
  path in the call (for example `rg foo` run from the parent of another workspace).
- Breaking the hook's environment by a route the checks do not parse, such as a script, or `cp`
  over its interpreter from a path given at run time. When the interpreter is missing the hook
  cannot start (in shell form it exits 127), which Claude Code treats as a block only when the
  entry sets `"onFailure": "block"` (2.1.295 and later), as the entries Torque writes do.
- Replacing the gate by a route the write checks do not parse. A script or `python -c` code the
  assistant runs, `git checkout` of a tracked `torque/` folder, a patch applied or an archive
  extracted inside `project/`, or a download tool writing a file (`curl -o`) can still create a
  `torque/` folder, `sitecustomize.py` or a `.pth` file under `project/`. With the documented `-I` hook none of
  those in the workspace is imported. A hook without `-I` (including `python -m torque.gate`)
  would import them; doctor flags such a hook. A script can also write into the hook
  interpreter's site-packages, its binary or a system site directory it loads, since the gate
  does not inspect scripts; that interpreter should live in a folder the session's account
  cannot write to.
- `pip install -r` of a requirements file, or `pip install .` from a Torque checkout, that
  replaces Torque without naming it on the command line.
- Copy or archive tools other than `tar`, `zip`, `7z`, `ditto`, `robocopy`, and `cp`, `scp`, `rsync` and
  `xcopy` with a recursive flag run over the workspace, extractors other than `tar`, `bsdtar`, `unzip`, `7z` and `ditto -x` (for example
  `cpio -i`), and a tool that walks folders under a name the list does not hold. A patch that `git
  apply` reads from standard input inside `project/` is left to git's own path checks, which
  reject `..` and absolute paths. An archive whose members are links that a later member
  writes through is left to the extractor's own checks.
- An MCP tool that runs code from an argument other than `command`, `cmd` or `script` (for
  example an `args` list or a `code` string). Only those three are scanned as commands; disable
  shell and process MCP servers in a build-only workspace.
- `SendMessage`. It passes unchecked. Within the session it reaches subagents and teammates whose
  own tool calls are gated, but a message to a peer session that is not gated can ask it to read
  `clients/` and reply. `ListAgents` is blocked, and the gate cannot tell a subagent from a peer.
  Do not run other Claude Code sessions with access to the workspace alongside a build-only one.
- What a language server returns for an allowed `LSP` call. Its index covers `clients/`, so
  `hover` or `goToDefinition` on a project file can still show a location or text from
  `clients/` when project code refers to it. Exclude `clients/` in the language server's own
  configuration where it has one.
- What the host does on `EnterWorktree` beyond the checks above: the gate assumes Claude Code
  creates worktrees under `.claude/worktrees/` and copies only the tracked tree and what
  `.worktreeinclude` names. A `WorktreeCreate` hook that copies more is not inspected.
- Git routes other than the ones named. The checks above cover how client files get into git in
  ordinary use; they do not cover every way git can read data it already holds. Not covered: an
  alias (`git -c alias.x=clean x`); a stash's untracked files read by object hash; `git
  checkout` or `git reset` of tracked files under `.claude/` from history; a repository or work
  tree set in an earlier command (`export GIT_WORK_TREE=..`) or in the repository's own
  configuration (`core.worktree`, a separate git directory); client files already in commit
  history but no longer in the index (`git show HEAD~3:clients/...`); a stash of client files
  the owner made (`git log --all -p`, `git show 'stash^@'`); and git's programs reached by a
  bare name on `PATH` or a path built at run time other than `$(git --exec-path)`. The real
  control is an agent account that holds no client material.

It also over-blocks: a `Grep` whose pattern mentions `clients` (for example a custom object named
`Clients__c`) from the workspace root; an MCP string argument that is exactly `clients`, or `.`
for a tree-walking MCP tool; an MCP argument that only mentions an org host (a note, a search
query, an email address at an org host); an MCP server whose name contains `desktop` or
`automation` without driving the desktop (Desktop Commander, a marketing automation
connector), and any MCP tool whose own name contains `browser`; a glob at the workspace root
that matches `clients/`, such as
`echo *`, `ls *`, `grep foo *`, `git add *` or `npx prettier --check '**/*.ts'` (these would list,
stage, read or rewrite client files; name the files or run them from `project/`); a regex
argument that also works as a glob matching a root entry (`.*` matches `.claude`);
`cd project; rg foo` and similar chains (after `;`, `||` or `|` the `cd` may have failed, so the
gate also checks the directory before it; use `cd project && rg foo`); a recursive search after
a `cd` the gate cannot resolve (`cd "$DIR" && rg foo` is checked from the workspace root too; use
a literal path); a recursive search, archive or git pathspec whose path holds a variable
(`rg foo "$DIR"`, `git add "$f"`), which is read as the workspace root; `git status --ignored`
from `project/` with no pathspec, which covers the whole repository; `git apply` at the workspace root without `--directory` inside `project/`, `git am`
when the repository's top is the workspace root, and `patch` fed from a pipe
(`git diff | patch -p1`; use `git apply` or a patch file); extracting an archive at the
workspace root; Bash reads under `.claude/` or of the installed Torque package; writing any
`torque/` folder, `torque.py`, `.pth` file or `sitecustomize.py` in the workspace; tools missing
from the recognised list above; a command that merely mentions a script name as an argument
(`rg jsc-qa`); nearly every Bash command run from inside a worktree under `.claude/worktrees/`
(its relative paths are under `.claude/`; use absolute paths to `project/` or leave the
worktree); `EnterWorktree` with a `name` in a workspace that is not a git repository; every git
command but `git status` and `git rm --cached` of `clients/` while client files are in git's index
or while the gate's git check fails; `git add .`, `git add -A` or `git add -u` from the
workspace root, and `git add -A` or `-u` from `project/` (both cover the whole repository), even
when `clients/` is ignored (stage named paths); `git -C`, `--git-dir` or `--work-tree` pointing
outside `project/`, including `git -C .` from the workspace root; `git clean` from the workspace
root, even when `clients/` is ignored; a short-option group containing `f` or `F` whose remaining
letters happen to name a protected path; and `LSP` on a path under `.claude/` or
in the Torque installation. Run those from `project/` or yourself.
