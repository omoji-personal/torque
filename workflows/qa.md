# /qa

Choose and run the checks a change needs, from its acceptance criteria, and report each one's result and what stayed uncovered. Use it after a build or deploy, before calling a change ready.

**Interface:** Native CLI with conversational interpretation. A slash command is an assistant instruction, not a separate shell executable.

{{lessons --task testing}}

1. Start with the client's requested behavior and acceptance criteria: the intended user,
   positive and negative cases, a repeated edit, permissions and cleanup. Read the change record
   when there is one. Skill `salesforce-delivery`
   (`salesforce-delivery/references/testing-and-uat.md`) lists the checks that caught what escaped
   before.
2. Reuse the project's own tests and browser suites (CumulusCI and Robot, or a commercial suite)
   and keep their report references and gaps with the change. Do not rerun equivalent checks only
   to get a Torque result.
3. Torque's router selects and runs checks for a described change. Confirm the scope and org first.

   ```sh
   torque qa run "<change-description>" --org <org-alias> --workspace <private-path> --client <client-name>
   ```

   Check each `--change-type` against the router because one unknown ID stops the run.
   For a browser journey, include one complete flow name in the description.
   When the router selects `MetaAPI`, pass the exact `--deploy-job-id`. Also pass the unchanged
   `--deploy-manifest` or one `--deploy-component <Type:FullName>` per component. There is no
   fallback to the latest deploy. `torque qa run --help` lists the selectors. For the static
   metadata checks run `torque check metadata` (`/validate-change`); for the deployed state,
   `torque check deployed` (`/verify-change`); for the page as a user sees it, `/qa-browser`.
4. Read each result. `FAIL` means the check failed. `ERROR` means it could not run.
   Keep `PASS`, `MANUAL_REQUIRED` and `DEFERRED` separate. Note any checks left out.
   A missing browser tool or a skipped optional surface is not a pass. The legacy `/qa-token-*`
   helpers authorize nothing and no normal run needs them.
5. Test records: {{test-records}}

Label each result with the user, the profile and how it was observed. Save the results and keep
fixing defects when that is part of the request.
