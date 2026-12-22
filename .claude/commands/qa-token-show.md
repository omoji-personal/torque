---
description: "Inspect an optional legacy QA skip token without affecting ordinary work."
disable-model-invocation: true
---

# /qa-token-show

Inspect an optional legacy QA skip token without affecting ordinary work.

**Interface:** Compatibility recipe. A slash command is an assistant instruction, not a separate shell executable.

Legacy alias kept for command continuity; ordinary QA is `/qa` and needs no token. `torque qa token-show --help`
says what a token records and that it authorizes nothing. Use it only when the user explicitly needs
compatibility with existing token records, with the selected private workspace and client. Do not mint a token
because a check is missing, unavailable, deferred or unsuitable: state a requested skip in the QA coverage
summary instead.

Report only the token's nonsecret scope, expiry and status.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
