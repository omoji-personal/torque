# What has been tested, and how

This page sums up the release records. Each row links to the record that holds the details, the counts and the
limits. "Ran in a real org" means a Salesforce Developer Edition org with made-up data; no sandbox, production org
or client data was used. A result holds for the version it ran on, so check it again before you rely on it.

## Ran in a real org

| What | Result | Record |
| --- | --- | --- |
| A flow that keeps one follow-up task per urgent request | Right through creation, repeated edits, leaving and re-entering the status, a refused value and a failure that rolled back | [Alpha 5](validation-alpha5.md) |
| Check-only and real deploys, read by their exact job ID | A failed validation created nothing; a deploy of 16 components was checked one by one | [Alpha 5](validation-alpha5.md) |
| Taking back a field value and a metadata change | Only the chosen field came back; later edits beside it stayed | [Alpha 5](validation-alpha5.md) |
| Bulk import and delete of 201 records, and a bulk update that failed in part | Every ID reconciled; the partial result was reported as partial | [Alpha 5](validation-alpha5.md) |
| Generated Apex tests | Compiled and deployed; the 11 drafts failed until reviewed, then passed | [Alpha 8](validation-alpha8.md) |
| Record changes and their recovery on Windows | Special characters arrived unchanged; the earlier value came back | [Alpha 20](validation-alpha20.md) |
| Connected mode with guarded reads in Claude Code | Three rounds; in the last one every guarded read ran, and a plain record query, a record create and turning guarded reads off were refused | [Alpha 21](validation-alpha21.md) |
| Checks before and after a deploy | A field without access was reported before the deploy; four planted differences were each found after it | [Alpha 22](validation-alpha22.md) |
| Undo and the checks after a deploy, as [alpha 25](validation-alpha25.md) repaired them | Labels, a removed right, record values with double quotes and an object's tab came back; undo stopped twice at someone else's later change and wrote nothing; a part missing in the org was named | [Alpha 26](validation-alpha26.md#added-after-the-release-24-december-2026) |
| A deploy whose answer was lost when the line dropped | Torque called the outcome unknown; its follow-up command read the same job in the org and recorded that it had gone through | [Alpha 26](validation-alpha26.md#added-after-the-release-24-december-2026) |
| Browser sign-in without a password | One run: the tab reached the org. The pages after it were not tested, because that user's password had expired | [Alpha 22](validation-alpha22.md) |

## Ran with a real assistant, without an org

| What | Result | Record |
| --- | --- | --- |
| Codex and Antigravity given the same made-up tickets, with a stand-in for the Salesforce CLI | A new field shipped with its access in 11 of 11 runs, and in 0 of 5 with the release before | [Alpha 22](validation-alpha22.md) |
| The gate called by a live Antigravity session on Windows | It refused a client file, a write into a client folder, an org query and a change to a consent record | [Alpha 23](validation-alpha23.md) |

## Runs on every change

More than 10,000 offline tests run on Linux, macOS and Windows with Python 3.10, 3.12 and 3.14. A stand-in takes
the place of the Salesforce CLI. The installed package is tested too, and the [getting started guide](getting-started.md)
is walked step by step. An offline test shows what Torque does with an answer, not what an org would answer.

## Not tested yet

- A sandbox or a production org.
- The repairs of approvals in [alpha 25](validation-alpha25.md): they ran offline, against a stand-in for the
  Salesforce CLI.
- Undo in an org that tracks source changes, as most sandboxes do, and undo of flows, Apex and bulk loads.
- `torque mask` with real documents, and its two language models on Windows and Linux
  ([alpha 26](validation-alpha26.md)).
- A page opened as another user (Login As), and what that user can see and edit. The attempts in
  [alpha 5](validation-alpha5.md) were blocked by the org's settings.
- Connected mode under Antigravity, and the separate approver account, in a live session.
- Very large data loads, managed packages of other vendors, and accessibility.
- A firm other than the author's, and a comparison with other products.

The [live acceptance plan](live-acceptance.md) says what comes next.

## All records

Alpha [2](validation-alpha2.md), [4](validation-alpha4.md), [5](validation-alpha5.md), [6](validation-alpha6.md),
[7](validation-alpha7.md), [8](validation-alpha8.md), [9](validation-alpha9.md), [10](validation-alpha10.md),
[11](validation-alpha11.md), [12](validation-alpha12.md), [13](validation-alpha13.md), [14](validation-alpha14.md),
[15](validation-alpha15.md), [16](validation-alpha16.md), [17](validation-alpha17.md), [18](validation-alpha18.md),
[19](validation-alpha19.md), [20](validation-alpha20.md), [21](validation-alpha21.md), [22](validation-alpha22.md),
[23](validation-alpha23.md), [24](validation-alpha24.md), [25](validation-alpha25.md),
[26](validation-alpha26.md), [27](validation-alpha27.md), [28](validation-alpha28.md),
[29](validation-alpha29.md), [30](validation-alpha30.md), [31](validation-alpha31.md).
