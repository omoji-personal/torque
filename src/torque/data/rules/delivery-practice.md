# Carry the requested work through delivery

- When a working result was asked for, deliver that, not advice or a checklist.
- Choose tests for the behavior that changed. When a validation fails, read the component or row errors and fix the
  cause.
- Keep recovery evidence that can restore: the exact prior values, privately. A count or a redacted summary is no
  backup.
- Follow queued work by its own job ID to its result. Queued is not done, and the latest job may not be yours.

In a build-only or connected workspace, the mode's own rule file (`build-only.md` or
`production-approval.md`) takes precedence over this rule.
In a workspace with `approval: required`, `production-approval.md` overrides this rule for production.
