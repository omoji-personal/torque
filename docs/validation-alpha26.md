# Validation for alpha 26

Alpha 26 shortens the way in for someone new, installs in one line, and adds two optional parts: a copy of a text
without personal details, and a workspace upgrade that asks for no merge. The changelog lists each change. This
record separates what was run, what the tests cover, and what was not run.

## Observed results

Run on macOS. No Salesforce org was used: a stand-in answers in place of the Salesforce CLI.

| What | Result |
|---|---|
| First ten minutes | An AI assistant in the role of someone new, with nothing but the page, walked the first-run guide from an empty folder on a Mac, twice, with uv and from the ZIP; what stopped it is changed. A test runs the review and the handoff as the page has them |
| Install in one line | CI installs the wheel of its own run with pipx and with uv on Linux, macOS and Windows and starts the demo from it; on Windows it also looks for `torque` in the PATH of a new window |
| Install from source | 22 lines on the screen, from 514 with pip 26.3; the installed files are the same |
| Personal details | In 240 made-up documents, written by a separate AI that had not seen the code, 16 of 3,072 details stayed readable: 14 initials standing alone, one first name and one day. Measured on a Mac with Apple silicon |
| Python 3.10 | The finder's patterns load there and find the same as before in 400,000 random texts. A test names every pattern that needs a newer Python |
| Upgrade without a merge | Tests cover the dry run, edited and unedited files, files no longer shipped, and the way back |
| Release files | The wheel and the source archive pass the distribution check; the installed wheel passes the smoke test in a new environment |

The full offline suite on macOS: 11,701 passed, 58 skipped, 0 failed with Python 3.12 on the content of this
release, and 11,696 passed, 63 skipped, 0 failed with Python 3.10 before the version number and the pages moved. CI
runs the whole suite, the drift check, the provenance check and the distribution checks on Linux, macOS and Windows
with Python 3.10, 3.12 and 3.14 on the pull request of this release.

## Remaining acceptance

Not verified in this release:

- The first-run guide with a person who is new to Torque.
- The first-run guide on Windows by hand, uv from winget, and the installer from python.org.
- The two language models of `torque mask` on Windows and Linux. The tests there use stand-ins.
- Real documents with `torque mask`. They can be harder than made-up ones; a person has to read each copy.
- The new Gemini models with real screenshots.
- `--overlay` on a real workspace with many local edits.
- Undo and the checks after a deploy in a real org: done after the release, see below.
- The sign-in after Logout As in a real org.
- Everything alpha 25 lists as not verified, except the list of Gemini models, which is current again.

No package-index release and no demo readiness is claimed.

## Added after the release, 24 December 2026

This version then ran in a Salesforce Developer Edition org with made-up data: one object with two fields and a tab,
one permission set and one record, all made for this. A script ran the same 20 steps from start to end and compared the
org with its starting point.

| What | Result |
|---|---|
| Undo of a changed field label, a permission set that had lost a right, and a tab's picture | The old state was back each time |
| Undo after someone else had changed the same label, or edited the same field of the record | It stopped, wrote nothing and left the other person's value |
| Undo after someone else had edited another field of the record | Our field came back, theirs stayed |
| Undo of a value with double quotes (`6" pipe, 4" wide`) | The value came back unchanged |
| The check before the deploy | It named the right the file would remove |
| The check after the deploy | It saw the missing right, and named a field that was never sent as not in the org while it still compared the rest |
| A deploy whose answer was lost, because the line dropped while Torque waited | Torque said the outcome was unknown. `torque revert post-deploy poll` read the same job in the org and recorded it as complete |
| Object, fields, tab, rights and record at the end | The same as at the start |

Everything was done as one administrator; "someone else" was the same user working past Torque with the Salesforce
CLI. Not covered: an org that tracks source changes, flows, Apex, bulk loads, deleting, a second user, a sandbox or a
production org, and the sign-in after Logout As.
