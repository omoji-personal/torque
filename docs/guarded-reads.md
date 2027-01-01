# Guarded reads

Guarded reads let a connected session check an org's identity and field choices with metadata consent alone.
Counts, configuration values and test records need further consent.

Each org needs `metadata` consent. For counts and fill rates add `counts`, for configuration
`config_records`, for test data `test_records`. Adding `records` instead covers all three.

Off by default. This is data minimization, not zero disclosure: a session sees counts, fill rates
and released values. `torque guarded exposure`
lists logged reads and fields. It omits values and can miss calls that failed before logging.
Use `--since YYYY-MM-DD` to start with that date in UTC. Check `unreadable_records` before
using the totals. New entries identify their client. Older entries rely on the folder they came from.

## What a session can do with it

| Question | Command |
|---|---|
| How many records are there, by stage, by month, by record type? | `torque guarded counts` |
| How well is a field filled in? | `torque guarded fill-rate` |
| What is in a configuration object (trigger handlers, settings, mappings)? | `torque guarded config` |
| What does the test record I built look like after the flow ran? | `torque guarded record`, `torque guarded related` |
| Which org does this alias point at? | `torque guarded org` |
| Which fields of an object could be released? | `torque guarded policy candidates` |

```
torque guarded counts --workspace W --client C --target-org A --object Opportunity \
    --group-by StageName --group-by CloseDate:month --where "IsWon = true" --where "Amount >= 5000"
torque guarded fill-rate --workspace W --client C --target-org A --object Contact --fields Email,Phone
torque guarded config --workspace W --client C --target-org A --object npsp__Trigger_Handler__c
torque guarded record --workspace W --client C --target-org A --object Account --id 001... --all
torque guarded related --workspace W --client C --target-org A --id 001... --child Opportunity.AccountId --all
```

The session never writes a query. It names an object, fields and simple filters; Torque builds the query from
the org's own describe and prints only what the rules below allow. A guarded read is run on its own, with
nothing chained, piped or redirected, so that the workspace it names is the one the session works in. Write
the workspace path out (`--workspace .`, `--workspace ~/firm`): a path with a variable in it, or one that
begins with `~+`, `~-` or `~name`, is refused.

## Turning it on (the consultant, at a terminal)

1. Set up [connected mode](connected-approval.md) first. The workspace owner then runs
   `torque workspace guarded-reads on --path W`. This changes the workspace file's format
   and the name of its mode (`connected-guarded`). A Torque from before guarded reads
   does not know that name and treats the workspace as build-only: its hook refuses org work there, and its
   commands refuse the file. Its gate lacks fixes these rules rely on. Switching guarded reads off, or
   leaving connected mode, writes the plain name again.
2. Use the actual date and an existing agreement file. Record only agreed classes.
   `torque client consent record --workspace W --client C --agreed-on 2026-09-30
   --evidence agreement.pdf --data metadata --org acme-prod
   --org-data "acme-prod=counts,config_records,test_records"`
   Keep the quotes in PowerShell. Record the second reviewer's sign-off with
   `torque client consent sign-off --workspace W --client C --reviewer NAME`.
   A consent that holds one of these classes is written in a newer format that an older Torque refuses, so
   every machine that works on this client needs this version.
3. What may be shown, per client:
   - a field: `torque guarded policy release --workspace W --client C --target-org A
     --field Opportunity.StageName --as exact`. The counts example also needs `IsWon` as `exact`
     and `CloseDate` and `Amount` as `coarse` or `exact` on Opportunity. Release only agreed fields.
   - a configuration object and the fields that show: `torque guarded policy release-object ... --object
     npsp__Trigger_Handler__c --fields npsp__Class__c,npsp__Object__c,npsp__Active__c --acknowledge-records`;
   - a test record: `torque guarded test-records add ... --object Account --id 001...
     [--with-children Opportunity.AccountId]`. To remove one ID, use
     `torque guarded test-records remove --workspace W --client C --id ID`.
     If several orgs hold that ID, add `--target-org` with the saved alias or org ID.

Until you release or register something, a session gets only what needs no release: how many records an
object has, how many have a field filled in (not for a field that is sensitive or classified), which fields
could be released, and which org an alias points at. The session cannot run the commands above: they need a
person at a real terminal and a confirmation code, and the gate refuses them in a session.

## The rules

Counts
- Use up to 3 grouping fields, 6 filters and 20 values per list. More than 200 groups
  stops the query. Groups below the minimum (default 5, at least 3) stay hidden.
- Group or filter by released fields. Use `exact` for picklists and checkboxes. Group dates
  by year, quarter or month. Coarse filters take numbers with up to two significant digits,
  dates with `>=` or `<` on the first of a month, or a period such as `THIS_YEAR`.
- A picklist value that is not configured in the org prints as `<other>`: an unrestricted picklist can hold
  any text a record was given.
- `fill-rate` takes up to 10 fields. A total below the minimum hides all rows.
  A nonzero filled or blank count below the minimum hides that field's count.
- Fill and null tests need a release for sensitive names. A blocked classification rules out both.
  For Torque to spot them, sensitive words
  must stand out in the name or label (`BirthDate`, `SSNStatus`, `DOB2`, `Salaries`).
  Joined words like `ssnstatus` can be missed. Review each field before release.

For counts, never release free text, names, email, phone, addresses, encrypted fields,
files or lookups except `RecordTypeId`. Use `RecordType.Name` or `RecordType.DeveloperName`
to filter. Cross-record formulas, unknown types and fields marked confidential or
subject to compliance are also excluded.

A sensitive name needs `--acknowledge-sensitive`. By default a failed classification lookup
stops even registered test reads. A missing field row can block release, grouping, filtering,
fill counts and configuration values. To accept missing classifications, the consultant can run
`torque guarded policy set-classification --workspace W --client C --value ignore`.
Torque still applies restrictions the org reports.

Configuration objects
- Torque blocks a fixed list including Account and Contact, and objects with `IsPersonAccount`.
  Check custom objects for personal data. You can release whole custom settings or custom metadata types.
- For other objects list fields and use `--acknowledge-records`. Rows include the row ID and
  can show names and free text. Other fields show `<set>` or `<blank>`.
- An explicit `--fields` needs at least one name. An incomplete answer stops the read.
  Torque only treats a returned null as empty when the requested field is present.

Test records
- Register only made-up records with made-up inputs to totals. `--with-children` covers
  up to 200 current children. Register later ones separately. Each client can have 2,000 IDs.
- `related` reads child IDs and counts unregistered children unless the list is cut short.
- A lookup to an unregistered record shows its ID prefix, for example `<unregistered 001>`.
  A formula reading a parent shows `<set>` or `<blank>`. So does a roll-up summary unless released.
  Only registered children can appear.

## What it does not do

- It does not make an org's metadata free of personal data. `metadata` covers schema, configuration and code,
  including the names of the client's admins where configuration or its history names them, files stored as
  metadata, and test and deployment output. See `docs/connected-approval.md`.
- It does not stop a script the assistant writes, a network tool or a browser. The gate asks you about those;
  read what you allow.
- A write you approve can print data (anonymous Apex prints what its script prints). Read the script.
- A released number or date can be narrowed by many queries, down to the precision of its release. Release a
  field `exact` only when its exact values could be shared.
- A small group is left out of a listing, not out of arithmetic: a count with a filter and a count without one
  can be subtracted. Release a field only when its whole distribution, small groups included, could be shared.
- A field that automation fills from other records (a total written by Apex or a flow) looks like any other
  field on a test record.
- It does not change what the AI vendor does with what the session sees.

## Where things are kept

Under the client's `approvals/` folder, which a session's tools cannot write: `guarded-policy.json` (names
and settings), `test-records.json` (org, object, IDs, who, when and up to 200 characters of `--note`),
and `guarded-activity/` (one file per logged call). Depending on the command, a log can include
record IDs, fields, display rules, typed filters and row counts. Keep private values out of notes and filters.
