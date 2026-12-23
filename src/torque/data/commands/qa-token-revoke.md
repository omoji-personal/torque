---
description: "Remove an optional legacy QA skip token when requested."
disable-model-invocation: true
---

# /qa-token-revoke

Remove an optional legacy QA skip token when requested.

**Interface:** Compatibility recipe. A slash command is an assistant instruction, not a separate shell executable.

Legacy alias kept for command continuity; ordinary QA is `/qa` and needs no token. `torque qa token-revoke --help`
says what a token records and that it authorizes nothing. Use it only when the user explicitly needs
compatibility with existing token records, with the selected private workspace and client. Do not mint a token
because a check is missing, unavailable, deferred or unsuitable: state a requested skip in the QA coverage
summary instead.

Revoke only the selected client's token.

**Conversation input:** $ARGUMENTS
Use supplied context and existing authorization. Ask only for consequential missing information. Keep work and evidence in the selected private client workspace.
