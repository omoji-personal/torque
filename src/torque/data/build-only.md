# Build-only mode

This workspace is in build-only mode. Follow these rules whether or not the gate hook blocks a call:

- No org access: no `sf`/`sfdx`, CumulusCI (`cci`) or similar tool against any org, no web request to a
  Salesforce address, no Salesforce MCP tool. The CLI's local commands still work: generators
  (`sf apex generate`, `sf template generate`, `sf schema generate`, `sf cmdt generate` except `fromorg`),
  `sf project convert`, `sf code-analyzer run`/`rules` scoped out of `clients/` and without
  `-o`/`--target-org`, and `sf help`, `sf which`, any `--help`, `sf --version`, `which sf`.
- Client context is off limits. Do not read, list, search or write anything under `clients/`; drafts go
  elsewhere. Of `torque` run only `demo`, `workflows`, `doctor` without `--client`,
  `lesson for ... --workspace .`, and two local checks: `torque check metadata PATH ...` and
  `torque check result RESULT.json`, each as a command of its own (not chained, piped or redirected), from
  a folder outside `clients/`, with paths written out under `project/`. `torque check deployed` reads an
  org: the consultant runs it.
- Write commands plainly: the gate stops a program name or the target of a deletion or move held in a
  variable, a download piped into a shell, and deep nesting. Use your file tool for a text that mentions an
  org command. The gate does not read inside scripts: put nothing there that is not allowed on the line.
- Only the owner changes `workspace.json` and hook settings (`.claude/settings*.json`, `.agents/hooks.json`).
- A scope block names a narrower call (a path under `project/`, a git scope): you may retry once with it,
  out of `clients/` and reaching no org. A boundary block (org access, client context, `workspace.json`,
  hook settings, the Torque package) is not to be worked around through another tool, script, copy, link or
  spelling: stop and tell the consultant what was blocked and why. They run the command themselves, or
  change the mode with `torque workspace ai-access`.
