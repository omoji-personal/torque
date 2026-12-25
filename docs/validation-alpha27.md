# Validation for alpha 27

Alpha 27 is a small release. It says what to do when the line drops during a deploy, waits longer for a slow answer from
the org, words two messages more clearly, and corrects the comparison page. The changelog lists each change. This record
separates what was run, what the tests cover, and what was not run.

## Observed results

Run on macOS, and where the table says so in a Salesforce Developer Edition org with made-up data.

| What | Result |
|---|---|
| Deploying, the checks before and after a deploy, and undo, in the org | A script ran the 20 steps of the [alpha 26 record](validation-alpha26.md#added-after-the-release-24-december-2026) again with the wheel of this version. Every step went as expected, and the org ended as it began |
| A slow answer from the org | On a busy computer some answers took up to 11 seconds. Alpha 26 gave up after 10 and stopped, very likely for that reason; this version waits up to 60. In the run above it did not stop |
| A deploy whose answer is lost | It happened in the org with alpha 26. The new warning, with the job and the command to ask about it, ran only against a stand-in for the Salesforce CLI |
| Messages when the org gives no answer, and when a deploy is resumed or cancelled | Tests cover the texts; a stand-in took the place of the Salesforce CLI |
| Comparison page | Every tool, and Salesforce's rule for AI agents, read on the maker's own pages on 24 and 25 December 2026. No other product was tried |
| Release files | The wheel and the source archive pass the distribution check; the installed wheel passes the smoke test in a new environment |

The full offline suite on macOS with Python 3.12: 11,705 passed, 58 skipped, 0 failed, on the content of this
release. CI runs the whole suite, the drift check, the provenance check and the distribution checks on Linux, macOS and
Windows with Python 3.10, 3.12 and 3.14 on the pull request of this release.

## Remaining acceptance

Not verified in this release:

- The new warning in a real org, during a real loss of the line.
- An org that gives no answer for longer than 60 seconds.
- Everything alpha 26 lists as not verified, except undo and the checks after a deploy, which have run since.

No package-index release and no demo readiness is claimed.
