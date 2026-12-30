---
id: L-20261114-8b4f
title: A screen action deployed from metadata needs its triggers
scope: platform
kind: pitfall
state: active
when: you are about to deploy a screen flow whose screen runs an action, written as metadata
do: include the action's `<triggers>` element, with real event names, in the screen's metadata
because: a screen action saved without its triggers deploys cleanly and never runs
applies:
  tasks: [flow-build]
  types: [Flow]
  commands: []
  keywords: [screen action, triggers, screen flow]
  errors: []
evidence:
  - {type: session, ref: "field-reported, one org", date: 2026-11-14}
source: harvested
created: 2026-11-14
last_verified:
review_by: 2027-02-22
supersedes: []
promoted_to: []
---
Check: test the event that should run the action. `torque check metadata PATH` can flag a missing trigger. It skips an action named by a screen component input, such as a button.
