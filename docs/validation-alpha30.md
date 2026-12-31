# Validation for alpha 30

The [changelog](../CHANGELOG.md) describes what changed since 2.0.0a29.

## Observed results

The full offline suite ran on macOS with Python 3.12 and with 3.14 on the code of this version.
Each time 16,678 tests passed and 66 were skipped. All 12 package self-tests passed every check.

| What | Result |
|---|---|
| Deliberate faults in the packages | The reviewers introduced 312 faults, one at a time. The existing tests caught 269. |
| New tests for 38 more faults | The tests caught 37. The program cannot reach the remaining place in the code. |
| The other five faults | No test covers them. Two concern Windows only. |
| A second reading of the whole code | Another AI model wrote 1,207 notes and repaired 1,043 of them. A third model read the repairs, except those to approvals, consent, connected mode and the start check, which had a reader of their own. It found all nine mistakes planted to test it and wrote 27 more notes. Some repairs were then changed or taken back. |
| Review of the code changes since 2.0.0a29 | Of 39 notes, 33 led to a repair or were answered by a test. The reviewers gave reasons for leaving the other six as they were. |
| A last independent read of undo, loads, saved files and masking | It stopped before its report was written; its 55 small trial runs were judged by hand. Two results were worse than in 2.0.0a29 and are repaired: undo wrote back components that the deploy had not sent, and a repeated name stayed readable in a masked copy when its accents were stored as separate characters. |
| Windows and Linux | A code review found problems specific to these systems. Until the GitHub tests, the fixes were tried only in simulations. |
| Command gate compared with 2.0.0a29 | 132,504 command texts in both modes, judged as text; none of them ran. Nothing crashed. 381 answers are stricter. Five are less strict, all of the one kind that the changelog names: a script that asks another web address and mentions an org only in a longer text. 144 forms of web request got the same answers. |
| Practice org | A Developer Edition org with made-up data. The weekly practice run of 20 steps passed, among them deploys with undo, a permission set that loses a right and record undo with a later edit. Six more steps passed with list views, compact layouts, web links and custom permissions: new ones alone, new and changed ones in one deploy, and undo of both kinds of deploy. Three more steps with list views passed after the repair of undo. In a further run an object was deployed and, while the deploy ran, somebody else changed a list view of that object. Undo put the object back and left the other change alone. Eight steps with custom labels and a global value set passed as well: undo put both back and named the new label that it left in the org. |
| Release files | The wheel and the source archive pass the distribution check. The installed wheel passes the smoke test in a new environment. |

## Remaining acceptance

The following points remain open.

- Backup, deploy and undo in a real org beyond the steps documented in the practice org row
  above or in [alpha 27](validation-alpha27.md#observed-results).
- Build-only and connected mode in a live session of Claude Code or Antigravity with this version.
- That Antigravity itself stops a call after the hook's own "deny" when Torque cannot start. That a valid "deny" stops
  a call was seen with Antigravity CLI 1.6.4 on Linux, with made-up hooks.
- That the reviews found every fault. Of the two faults that alpha 29 left open, the approval that could appear twice in
  the log is repaired. An edit saved between Torque's last check and the replacement of a file can still be lost.
- If somebody changes a component in the org while a deploy that contains this same component is running, a later undo
  can overwrite that change (2.0.0a29 does the same). A change made after the deploy stops the undo.
- Everything still open in [alpha 28](validation-alpha28.md#remaining-acceptance).

No package-index release and no demo readiness is claimed.
