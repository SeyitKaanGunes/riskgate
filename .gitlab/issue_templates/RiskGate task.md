<!--
RiskGate task. When an issue with the ~riskgate label is created, the RiskGate delivery flow
plans it, implements it, opens a merge request and lets the risk gate decide how much human
involvement the change needs. Write for an engineer who has never seen the code: be specific
about behavior, and name the files or directories you expect to change.

RiskGate agents never edit .riskgate/, flows/, agents/, .gitlab/ or .gitlab-ci.yml unless this
issue explicitly asks for it. Such changes always end up "assisted" (a human reviews and merges).
-->

## Goal

<!-- One or two sentences: what should change, and why. -->

## Acceptance criteria

- [ ] <!-- Observable behavior, for example "GET /api/stats returns a generated_at field". -->
- [ ] Tests cover the change.

## Scope

<!-- Files or directories you expect to change, for example "src/riskgate/ledger/ and tests/ledger/ only". -->

## Out of scope

<!-- Optional: what the agent must not change. -->

/label ~riskgate
