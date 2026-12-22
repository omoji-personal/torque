# Validation for alpha 25

Alpha 25 repairs undo, the checks around a deploy and the gate, shortens what an assistant reads at the start, and
adds a first permission review that needs no Salesforce account. The changelog lists each change. This record
separates what was run, what the tests cover, and what was not run.

## Observed results

Run on macOS with Python 3.12. No Salesforce org was used: a stand-in answers in place of the Salesforce CLI.

| What | Result |
|---|---|
| Undo of a record update | Values with double quotes, no-break spaces, `true` and JSON text come back as captured, or are left for a manual restore and named. The record is read before and after; a field someone changed since the update stops the undo |
| Undo of a metadata change | The deploy passes `--ignore-conflicts` after Torque's own check for later changes, so an org that tracks source changes no longer stops it |
| Access a permission set deploy removes | Custom metadata types, custom settings, external credential principals and external data sources are compared like field and object access |
| Check after a deploy | Each batch of 100 components is compared with its own answer; what could not be compared is listed, and a run that compared nothing ends with exit 2 |
| Closing line | `torque check metadata`, `torque check deployed` and `torque qa run` end with what was checked and the names of the rest |
| Start text | The Torque text Claude Code loads at the start of a session is about 27,600 characters, from about 33,600 |
| Recipes | 54 recipes, generated files in step with their sources (210 files); package provenance passes (177 files) |
| Getting started guide | A test follows the page from an empty folder against the stand-in, all but `torque deploy` and `torque browser login`, which have their own tests |
| Release files | The wheel and the source archive pass the distribution check; the installed wheel passes the smoke test in a new environment, the permission review included |

The full offline suite on macOS, at the last change of the program: 11,500 passed, 59 skipped, 0 failed. CI runs the
whole suite, the drift check, the provenance check and the distribution checks on Linux, macOS and Windows with
Python 3.10, 3.12 and 3.14 on the pull request of this release.

## Remaining acceptance

Not verified in this release:

- The repaired undo, the checks after a deploy and the sign-in after Logout As in a real org. An offline test shows
  what Torque does with an answer, not what an org would answer.
- A real assistant working with the shorter start text. Its length was measured; the behaviour runs of
  [alpha 22](validation-alpha22.md) used the longer text.
- The default Gemini models of the screenshot check and the prompt replay. Google has retired some of them;
  `TORQUE_GEMINI_MODELS` names others for a run.
- A workspace upgrade on a real workspace (unedited copies are replaced, edited ones kept, as in every release). A
  connected session started before the upgrade has to be launched again.
- Everything alpha 24 lists as not verified.

No package-index release and no demo readiness is claimed.
