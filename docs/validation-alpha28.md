# Validation for alpha 28

Alpha 28 changes how build-only mode reads a command. It stops what it cannot read completely, and it says when a
workspace's hook still runs another version of Torque. Connected mode asks about one more kind of web request and
refuses two kinds of command that only looked harmless. The changelog lists each change. This record separates what
was run, what the tests cover, and what was not run.

## Observed results

Run on macOS. The gate judged every command below as text; none of them ran, and no org was used.

| What | Result |
|---|---|
| Commands that build-only mode has to stop | All 2,477 on the fixed list are stopped. Everything on earlier lists that 2.0.0a27 stopped for a reason is among them |
| Ordinary commands that have to pass | All 1,142 on the fixed list pass |
| Connected mode beside 2.0.0a27, 138 forms | None is decided less strictly, four more strictly: a web request at an address not shown, two REST calls that only looked like a read, and a deploy that only looked like a trial run |
| Web requests, 144 forms, in both modes | Each one that can change data at an address the command does not show is stopped in build-only mode and asked about in connected mode; the others pass, or are asked about as before |
| The reading of quotes, here-documents and options against the real shells | Compared with Bash, and with the other shells where they are installed, using commands that only print text |
| 671 commands from the maintainer's own sessions with a coding assistant | Read with both versions, and every difference looked at. 26 are newly stopped: most are scripts that edit the gate or hold org commands as text, two are requests to a Salesforce login page, and two are harmless lines read too strictly. 46 that 2.0.0a27 stopped by mistake pass |
| Time for one answer | The slowest of those took less than 0.2 seconds. The slowest line written to be slow took less than four seconds; such lines took up to 43 seconds in 2.0.0a27 |
| Release files | The wheel and the source archive pass the distribution check; the installed wheel passes the smoke test in a new environment |

The full offline suite on macOS with Python 3.12: 12,776 passed, 59 skipped, on the content of this
release. CI runs the whole suite, the drift check, the provenance check and the distribution checks on Linux, macOS and
Windows with Python 3.10, 3.12 and 3.14 on the pull request of this release.

The lists are in `tests/data/` (`gate-known-stops.jsonl`, `gate-known-passes.jsonl` and `gate-web-requests.jsonl`). A
later version must not remove a line from any of them.

## Remaining acceptance

Not verified in this release:

- Build-only mode in a live session of Claude Code or Antigravity with this version. The hook was tested with the
  input those programs send.
- Whether a web request that connected mode let through ever changed an org. No case is known.
- That the lists are complete. They hold the forms that people, tests and AI reviewers found. Build-only mode stays a
  best-effort check ([what it cannot stop](ai-access.md#what-it-cannot-stop)).
- Everything alpha 27 lists as not verified.

No package-index release and no demo readiness is claimed.
