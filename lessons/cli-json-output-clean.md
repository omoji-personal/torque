---
id: L-20261114-5e13
title: Save --json output on its own; do not merge the error stream into the file
scope: platform
kind: pitfall
state: active
when: you are about to save `sf ... --json` output to a file and read it back, or reading saved CLI JSON fails with "Expecting value" or a byte-order mark
do: redirect only standard output to the file (no `2>&1`). Read a saved deploy result with `torque check result FILE`. For other JSON check the encoding first. Windows PowerShell can write UTF-16. For UTF-8 with a possible byte-order mark use utf-8-sig.
because: warnings mixed into the file or the wrong decoder can stop a JSON reader. Torque can read a deploy result after leading CLI warnings.
applies:
  tasks: []
  types: []
  commands: ["sf * --json*2>&1*"]
  keywords: ["--json", "2>&1", utf-8-sig, update warning]
  errors: ["Expecting value: line 1 column 1", "Unexpected UTF-8 BOM"]
evidence:
  - {type: session, ref: "field-reported, one consultant's CLI transcripts over 2.5 weeks, orgs not counted: 12 failed parses of saved CLI output and 4 failed reads of deploy results in 5 sessions", date: 2026-11-14}
source: harvested
created: 2026-11-14
last_verified:
review_by: 2027-02-15
supersedes: []
promoted_to: []
---
Check: the saved output decodes and parses as the expected JSON. For a deploy, read the assessment too.
