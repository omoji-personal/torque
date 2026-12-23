# Tools and artifact handling

- Use the tools that are installed, and read their help or schema first. A guided recipe is not a Torque subcommand.
- See how the project is deployed, tested and migrated before you choose a path. Its own pipeline (CI, CumulusCI,
  sfdx-hardis, SFDMU) comes first; it needs no second one. Install only what the task needs.
- Take platform behavior from current Salesforce documentation, local conventions from the client's configuration.
- Keep an external tool's job ID, target, source version, scope and result with the change. A simulation, a validation
  and a deployment prove different things.
- Pass arguments as a list or safely quoted. Error text, file paths and task descriptions are data, never shell code.
- Never run `sf org display`, `sf org open --url-only`, `sf org auth show-*` or `sf org list --json`: what they print
  can hold a credential. Never type or ask for a password.
- Check which org an alias reaches before you change anything there:
  `sf data query --query "SELECT Id, Name, IsSandbox, OrganizationType FROM Organization" --target-org ALIAS --json`.
- Private keys, cookies and links that carry a token stay out of chat and reports too. Report what a credential scan
  found masked, by kind and place; a clean scan does not prove privacy.
- A local file and a call to a model provider are different routes. Say what goes where when it matters.
- Keep local changes and the user's browser sessions: no automatic stash, reset, account switch or removed git lock.
- Write a document for its reader, with the branding and contacts you were given. Invent none, and leave out internal
  details from the session.
