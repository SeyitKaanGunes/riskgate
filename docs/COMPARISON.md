# RiskGate and prior art

Risk-scored delivery with AI agents is a crowded idea, and RiskGate builds on work that came before it. This page sets out what we learned from each related project and where RiskGate differs. It is based on the projects' public descriptions as we read them on 2026-10-09. Where a description did not mention a capability, the table says "not described" rather than claiming the project lacks it. If we misread anything, please open an issue and we will correct it.

## The projects

**Launch Control**, GitLab AI Hackathon, February 2026, winner of "Easiest to Use".
- A custom flow with four agents (planner, security analyst, compliance analyst, release coordinator), each with about five tools.
- An 11-signal weighted risk score with hard blockers, policy files such as `risk-matrix.yaml`, and a GO / NEEDS_REVIEW / BLOCK verdict.
- Its "what's next" named an outcome feedback loop to tune the weights automatically.
- What we took from it: narrow toolsets per agent, policy as code, and the evidence that judges value an explainable score.
- <https://devpost.com/software/launch-control-bgp8az>

**earned-autonomy**, this edition.
- Before CI runs, it records a forecast of the probability that a change breaks `main`.
- It scores those forecasts with Brier skill and Platt recalibration, and maps forecast quality to the levels assisted, supervised and hands-off through an autonomy policy file.
- It keeps a public ledger, and a second flow handles merging after approval.
- It is the closest project to RiskGate in spirit: autonomy is earned, not configured.

**gitdone**, this edition.
- A Work item created trigger takes an issue labelled `ship` through planning, implementation, verification, packaging and security in a single flow.
- A human merges. CI releases with the job token, deploys to Cloud Run staging and production, and a rollback guard watches health and 5xx responses and shifts traffic back.
- Its README has a stage-by-stage table.
- It documented the platform's merge restriction in public, which helped everyone plan.

**Stayed Shipped**, GitLab Transcend, June 2026, Technical Implementation runner-up.
- A "survival ledger" for AI-authored changes. Most tools measure risk before merge, and it measures whether a change survived after merge.
- What we took from it: honest, bounded claims, and an outcome ledger as the source of truth.

**GitLab's Risk Assessment flow**, foundational, still behind feature flags.
- A model answers true-or-false claims per risk domain with evidence, and GitLab computes the score from them.
- This confirms the split RiskGate uses: the model provides evidence, deterministic code decides.

## Side by side

| Capability | RiskGate | Launch Control | earned-autonomy | gitdone |
|---|---|---|---|---|
| What sets the level | Per-change score from hard signals, supply chain, area trust and an LLM review, plus hard rules | Weighted risk score with hard blockers | Measured skill of the agent's own forecasts over time | Fixed: a human merges |
| Output | Autonomy level, enforced by CI: auto-merge, manual promotion, or human review | GO / NEEDS_REVIEW / BLOCK verdict | Autonomy level | Ready-to-merge MR |
| Rollout shaped by risk | Yes: canary size, bake time and error budget are continuous in the score | Not described | Not described | Staging, then production |
| Runtime outcomes feed back | Per code area: a Beta posterior over promotions and rollbacks changes the next scores | Named as future work | Forecast accuracy changes the level | Not described |
| Supply-chain signals | SBOM diff against `main`, license deny list, cosign verification | Not described | Not described | Not described |
| LLM and hard signals disagree | The level goes up one step | Not described | Not described | Not described |
| Guardrails protected from agents | Self-modification rule forces `assisted` on policy, scoring, CI and Duo config | Not described | Not described | Not described |
| Remediation | Rollback, incident issue, incident flow and a verified revert MR that the gate fast-tracks | Remediation issues | Not described | Rollback guard shifts traffic |

## What RiskGate adds

1. **The decision shapes the rollout, not only the merge.** Risk sets canary size, bake time and error budget on a continuous scale, so a medium-risk change gets a smaller and longer canary instead of a binary pass.
2. **Trust is local and earned from production.** A rollback lowers the trust of the code areas the change touched, not of the agent as a whole. The next change in those areas scores higher, and successful releases bring the trust back.
3. **Supply chain is a first-class input.** New SBOM components, denied licenses and image signatures are part of the score and the rules.
4. **The gate cannot be loosened by the agents it governs.** Changes to the policy, the scoring code, CI or Duo configuration always need a human, including the calibration job's own proposals.
5. **The remediation goes through the gate too.** The revert MR is checked file by file against the content from before the failed merge, and only a genuine revert gets the fast track.

## Where others are ahead

- **earned-autonomy calibrates.** It scores forecasts with a proper scoring rule. RiskGate's weights are hand-set priors, and its calibration only moves the hands-off threshold. Brier-scored calibration of RiskGate's score would be a natural next step.
- **Launch Control's multi-agent review** is deeper on compliance analysis than RiskGate's single semantic-review agent.
- **Stayed Shipped's survival measure** looks further after merge than RiskGate's canary window.
