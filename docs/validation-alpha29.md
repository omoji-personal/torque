# Validation for alpha 29

Alpha 29 repairs most of what a review of the whole code, tests and guides found. AI reviewers read all of it and wrote 423
notes. Each note was tested against the code: 353 held, 26 were duplicates, 8 were wrong, and 36 could not be settled
from the code or were set aside. The changelog lists what changed for you. This record separates what was run, what
the tests cover, and what was not run.

## Observed results

Run on macOS. The gate judged every command below as text; none of them ran, and no org was used.

| What | Result |
|---|---|
| The 353 faults | Each was first shown with an example that fails on the code of 2.0.0a27 or 2.0.0a28. 351 are repaired. Another AI model went through the repairs to the engine, the bundled tools and the guides, and corrected five of them |
| A second reading of the finished version, without the command gate | The same other model compared the change list and this record with the code and tried the repairs. It wrote 78 notes. 42 led to a repair with a test, 11 to a more exact sentence in the change list or here. 25 are set aside: the answer from Salesforce does not allow a decision, two programs would have to write in the same instant, or the change belongs in a later version |
| The notes set aside, most of them about build-only and connected mode | Looked at one by one afterwards; what held is repaired, with tests |
| Commands that build-only mode has to stop | All 2,682 on the fixed list are stopped. Nothing was removed from the list of alpha 28 |
| Ordinary commands that have to pass | All 1,326 on the fixed list pass |
| Connected mode beside 2.0.0a28 | 8,016 decisions on the lines of both lists, for Bash and PowerShell. 150 are stricter and 28 are less strict. The 28 are two kinds of line, freed on purpose: a `case` with a pattern for everything else, and an HTTPie request with the method PATCH. Each is now decided like its plain form |
| 132,504 command texts from the tests, the reviews and random mixes, in both modes beside 2.0.0a28 | Nothing crashed. Less strict are the two kinds of line above, and lines with a program that is now known under another name: they get the answer of the plain name |
| Web requests, 144 forms, in both modes | Decided as in 2.0.0a28 |
| 1,095 commands from the maintainer's own sessions with a coding assistant | Read with both versions. One is newly stopped: a harmless line that writes a note, read too strictly. No line that 2.0.0a28 stopped passes now |
| A separate reading of the changes to the command gate and to the start of connected mode | A fresh AI reviewer read them in three rounds and wrote 27, 19 and 13 notes. Seven places had become looser than in 2.0.0a28, and seven harmless kinds of script were stopped by mistake; all fourteen are repaired, and tests keep them. Most of the rest is repaired too. What needs a broader rule waits for a later version |
| Starting connected mode | `torque launch` was tried with a working hook, with none, and with one whose Python is gone, that answers nothing or too late, that lets everything through or that covers only one tool, for Claude Code and for Antigravity, and with options that turn Claude Code's hooks off. Only the working hook starts a session. A stand-in took the place of both AI programs |
| Antigravity's hook when Torque cannot start | The hook command answers "deny" itself; run on macOS. 228 made-up calls in all three modes got the same answer as from 2.0.0a28 |
| `torque mask` with the real models | Set up from nothing on macOS (3 GB) and tried on two made-up pages. That showed two faults the tests had not: two record IDs that differ only in case could share a placeholder, and one wrong guess hid every "the". Both are repaired. The 240 made-up documents give the same result with this version as with 2.0.0a28: 16 of 3,072 details stayed readable |
| Release files | The wheel and the source archive pass the distribution check; the installed wheel passes the smoke test in a new environment |

The full offline suite on macOS with Python 3.12: 13,466 passed, 61 skipped, on the content of this
release. CI runs the whole suite, the drift check, the provenance check and the distribution checks on Linux, macOS and
Windows with Python 3.10, 3.12 and 3.14 on the pull request of this release.

The lists are in `tests/data/` (`gate-known-stops.jsonl`, `gate-known-passes.jsonl` and `gate-web-requests.jsonl`). A
later version must not remove a line from any of them.

## Remaining acceptance

Not verified in this release:

- The repaired backup, undo and deploy paths in a real org, beyond the weekly practice run that alpha 27 describes. The
  tests use a stand-in for the Salesforce CLI.
- Build-only and connected mode in a live session of Claude Code or Antigravity with this version.
- That Antigravity itself stops a call after the hook's own "deny" when Torque cannot start. That a valid "deny" stops
  a call was seen with Antigravity CLI 1.6.4 on Linux, with made-up hooks.
- That the review found everything. Two of the 353 faults are left open on purpose: after a failed write to its log, an
  approval can appear twice in the log although it served once; and a save in the very instant a file is replaced can
  be lost.
- Everything alpha 28 lists as not verified.

No package-index release and no demo readiness is claimed.
