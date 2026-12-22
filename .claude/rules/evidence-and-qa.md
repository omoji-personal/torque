# Evidence and QA

- Keep apart what you observed, what you were told, what you assume, and what is unknown or untested. Call a
  synthetic test synthetic.
- A successful call, a deploy status, a report, a score or a number of tests does not prove the business outcome.
- Permission settings, their assignment, effective access, record access and the page itself are separate checks. A
  FieldPermissions row or a permission set entry is a grant, not a user's access.
- For a flow, check the active version, not the last one retrieved, and the entry, negative, fault and bulk paths
  the change touches.
- A browser journey can change data. Know its user and its side effects, use one driver per session, and check the
  clean-up.
- Independent reads can run side by side. Put in order only what shares data, a browser session or a deploy.
- Say what a QA run did not cover. Ordinary work never needs a QA skip token.
