## What and why

<!-- What this MR changes, and the problem it solves. -->

Closes #<!-- issue number -->

## How it was tested

<!-- Tests added or changed, and how to check the behavior by hand. -->

## Risk notes

<!--
Anything the risk gate cannot see on its own: data migrations, behavior behind a feature flag,
expected load changes, rollback concerns.

The RiskGate report on this MR explains the score, the autonomy level and the rollout plan.
Changes to .riskgate/, .gitlab-ci.yml, ci/, .gitlab/duo/, flows/, agents/ or the scoring, policy
and auth modules are always "assisted": a human reviews and merges them.

Do not add revert trailers by hand. Revert MRs opened by the incident flow carry their own
trailer, and the gate verifies it file by file.
-->

/label ~riskgate
