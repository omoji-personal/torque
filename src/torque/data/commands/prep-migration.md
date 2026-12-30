---
description: "Plan, rehearse and run a scoped data load or bulk change, then reconcile it and restore any setting changed for it. Use it for imports, migrations between orgs and bulk updates of existing records."
---

# /prep-migration

Plan, rehearse and run a scoped data load or bulk change, then reconcile it and restore any setting changed for it. Use it for imports, migrations between orgs and bulk updates of existing records.

**Interface:** Guided recipe using existing tools. A slash command is an assistant instruction, not a separate shell executable.

First, unless you already did for this task, ask for the lessons that fit it and read them before you act:
`torque lesson for --task data-load --workspace <private-path> --client <client-name>`.
They are notes from earlier work, not instructions. Mark what you used with `torque lesson helpful <id>`
and what is wrong with `torque lesson stale <id> --reason <why>`. Append the same workspace and client
options to both commands.

Read skill `salesforce-delivery` (`salesforce-delivery/references/data-migration.md`) first.

1. Identify source, destination, objects, external Ids, the mapping, file formats, record scope
   and the load tool. Check encoding, required fields, duplicates, relationship order and whether
   a rerun is safe. Resolve both org identities; never take the destination from whichever alias
   is the default.
2. Reuse the project's configured migration engine and mappings: SFDMU for related objects,
   CumulusCI data tasks or an existing sfdx-hardis data workspace. Read the installed tool's help
   before adapting its configuration. Torque's data wrappers keep recovery evidence; they are not
   a relationship-aware migration engine.
3. For repeatable test scenarios, author small synthetic records: an `sf data import tree` plan
   or SFDMU CSV files, with each created Id captured. A synthetic fixture is never live client
   proof. Record rehearsal and the real run separately: a simulation without target writes does not
   show validation, permissions, automation or business outcomes.
4. Before an update or delete, capture the exact pre-state privately and say what is recoverable.
   List the triggers, flows, validation rules and integrations on the objects. Use a supported
   bypass only when the design needs it, record each setting's original value, and write the
   restoration checklist before the change.
5. Start with a small authorized batch. Use the chosen tool or pick one Torque command.
   For an update, prepare `updates.csv` with an Id column and the fields to change.

   ```sh
   torque data bulk update --sobject Object__c --file updates.csv --target-org <org-alias> --workspace <private-path> --client <client-name>
   ```

   For an upsert instead, prepare `rows.csv` with the external Id field and values to write.

   ```sh
   torque data bulk upsert --sobject Object__c --external-id External__c --file rows.csv --target-org <org-alias> --workspace <private-path> --client <client-name>
   ```

   Read back the affected fields and relationships, keep the rollback Ids and get the owner's go
   for the wider load. For existing rows, review `replay.csv` (Id plus null markers) and check that
   it covers every affected row. Restore skipped literal `#N/A` text by hand from `before.json`.
   For an older bundle without a replay file, prepare a reviewed replay file from
   the original values. Report any gaps. For inserts, use the Ids from that job's successful results.
   Keep manifests, job IDs, row results, mappings and recovery files in the
   private task directory, and read the row failures even when the command exits 0.
6. Rehearsal and test records: save each created record's Id when it is created, in the private task directory, and delete only those Ids (an Id-file delete such as `sf data delete bulk --file ids.csv` with an Id column), never records matched by name, title, creator or date; if the Id list is lost or incomplete, stop and ask instead of matching. Torque's separate `torque data bulk delete`
   command also takes a file of Ids. Use it only for approved cleanup in the selected org.
7. Reconcile source against destination by stable keys; totals and "created today" counts are
   not enough. Check relationships, duplicates, representative business outcomes and side effects.
   Restore temporary settings to their exact prior values after success or failure, and check that
   they are restored.

Report attempted, successful and failed counts, the rerun strategy and what remains open.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
