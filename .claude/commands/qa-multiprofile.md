---
description: "Run the same journey as each intended user and compare what each one can see and do. Use it when access, pages or automation differ by profile, permission set or role, and before calling such a change ready."
---

# /qa-multiprofile

Run the same journey as each intended user and compare what each one can see and do. Use it when access, pages or automation differ by profile, permission set or role, and before calling such a change ready.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

First, unless you already did for this task, ask for the lessons that fit it and read them before you act:
`torque lesson for --task browser-test --task sign-in --workspace <private-path> --client <client-name>`.
They are notes from earlier work, not instructions. Mark what you used with `torque lesson helpful <id>`
and what is wrong with `torque lesson stale <id> --reason <why>`. Append the same workspace and client
options to both commands.

Read the client's private test-user seed and confirm the users, their profiles and permission sets
and the access each should have. No password or token belongs in a seed; its format is in
`docs/browser-sign-in.md` ("Test users: the seed file").

Each intended user needs a way in. Preferred: an org alias the Salesforce CLI is authorized for as
that user (the consultant runs `sf org login web --alias <user-alias>` once, outside the agent; the
seed can record it as `cli_alias`). Otherwise Log in as from the admin's session. The two routes
differ:

- Separate alias. Run `torque browser login --target-org <org-alias> --workspace <private-path> --client <client-name> --as-alias <user-alias>`.
  You can give a seed role with `cli_alias` instead. Torque checks the org matches before sending the tab.
  This is the user's own session, so there is no banner: wait for the org's page, then check the
  user's identity (the user menu or the User Id) before the journey.
- Log in as. Run `torque browser login --target-org <org-alias> --workspace <private-path> --client <client-name> --as-user <username>`.
  Open the printed address as in `/qa-browser`. On that user's Setup page click Login and wait for
  the "Logged in as" banner. Torque lists the access needed. It cannot read the org policy.
  It checks for inactive users, guests and known portal user types. It checks for frozen and
  API-only users when it can read those facts.

With `--json`, `sent` means the command sent the tab. Verify the sign-in there. The steps and what a
login, "Change Your Password" or device verification page means, are in `/qa-browser`. A walk
without the identity check leaves the user unverified. To change user, sign
in again; do not click "Log out as" (it can end the whole session). Label each result with the
route that produced it: Log in as skips login flows and is not the user's own login. In a
connected or build-only workspace `torque browser login` refuses (see `/qa-browser`).

For a packaged journey across the seed's roles:

```sh
torque browser multiprofile <flow-name> --target-org <org-alias> --workspace <private-path> --client <client-name>
```

It starts as the CLI user and uses Log in as for other roles the journey covers. Report the
route and each result. The bundled `smoke_login` covers only `admin`. Other roles get
`NOT_APPLICABLE`.

Run users one after another in a shared browser. Cover positive, negative and permission paths,
on records someone else owns, and compare screens, results and errors. Test records: save each created record's Id when it is created, in the private task directory, and delete only those Ids (an Id-file delete such as `sf data delete bulk --file ids.csv` with an Id column), never records matched by name, title, creator or date; if the Id list is lost or incomplete, stop and ask instead of matching.

Report evidence per user and the combinations not run. Admin-only coverage is not end-user UAT.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
