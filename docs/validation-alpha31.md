# Validation for alpha 31

The [changelog](../CHANGELOG.md) describes what changed since 2.0.0a30. This is a small version: it changes how
`torque check metadata` and `torque check deployed` end when a part of the check did not run.

## Observed results

The full offline suite ran on macOS with Python 3.12 and with 3.14 on the code of this version.
Each time 16,726 tests passed and 66 were skipped. All 12 package self-tests passed every check.

| What | Result |
|---|---|
| New tests for the exits | 53 cases. Each fails on the code of 2.0.0a30 and passes now. |
| Code Analyzer 0.53 on a Mac without Java | On a made-up project the findings of the other engines stay, pmd, cpd and sfge are named with the reason, and the exit is 3. With the three switched off in `code-analyzer.yml` it is 0, and the report names the engines that ran. |
| Code Analyzer not installed | Exit 0, and the last line says that only Torque's own rules ran. With `--analyzer required` the exit is 3. |
| Real deploy results from the practice org | 218 saved results with 653 created or changed components of types that Torque has rules for. In the 198 results that list local files, each of these components has one, so an ordinary deploy does not end with 3 for this reason. |
| Practice org, reading only | `torque check deployed` on three earlier deploys with layouts, flows, validation rules and permission sets, 54 compared components: exit 0, as before. With a component that has no file, and with a broken permission set file, exit 3 and the name. |
| Release files | The wheel and the source archive pass the distribution check. The installed wheel passes the smoke test in a new environment. |

## Remaining acceptance

- `torque check deployed` when a real org refuses a part of the answer, such as field access. That was tried against a
  stand-in for the Salesforce CLI.
- `torque logs` can give 100/100 for a log that was cut off, and reads at most ten logs even with a higher `--limit`.
  The browser test `smoke_login` can pass on an error page or with an unconfirmed user. Both will be repaired in the next version.
- Everything still open in [alpha 30](validation-alpha30.md#remaining-acceptance).

No package-index release and no demo readiness is claimed.
