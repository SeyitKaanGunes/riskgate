![RiskGate](docs/assets/cover.png)

# RiskGate

**Risk-adaptive autonomy for DevSecOps on the GitLab Duo Agent Platform.**

Open an issue. RiskGate takes it to production, and decides for each change how much a human needs to be involved.

## The problem

AI agents can now take an issue all the way to a merge request. What they cannot do on their own is decide how much scrutiny that change deserves. Teams fall back on one of two bad defaults:

- A human approves every step, so the agent saves little time.
- The agent ships everything the same way, so the one risky change goes out with the same ceremony as a typo fix.

Good engineering teams don't work like that. A README edit and a change to the deploy policy get very different treatment. Code that broke production last week gets more care this week. RiskGate brings that judgment to agentic delivery. It is built for platform and DevSecOps teams who want agents to ship routine changes on their own and keep humans on the changes that deserve them.

## RiskGate in one paragraph

You open an issue labelled `~riskgate`. A GitLab Duo custom flow plans the work, implements it, opens the merge request, reviews its own change for semantic risk and repairs failing pipelines. GitLab CI tests, scans, builds an SBOM, signs the image and runs the **risk gate**. The gate combines hard signals, supply-chain signals, the production track record of the touched code and the agent's review into one explainable score. A policy file in the repository maps that score to an **autonomy level** and to a **risk-proportional rollout**: canary size, bake time and error budget scale with risk. Low risk ships with no human. Medium risk waits for a human before production. High risk waits for a human before merge. After deploy, canary analysis promotes or rolls back. A rollback opens an incident and starts the **incident flow**, which ends in a revert that the gate fast-tracks only after it has verified that the revert is genuine. Every decision and its outcome lands in the **Autonomy Ledger** on Cloud Run, and the Ledger feeds per-area trust back into the next decision.

## How the loop works

```mermaid
flowchart TD
  issue["Issue labelled ~riskgate"] --> delivery["Delivery flow (GitLab Duo)<br/>plan, implement, semantic review, fix CI"]
  delivery --> mrp["MR pipeline<br/>tests, security scanners, SBOM, signing"]
  mrp --> gate{"Risk gate<br/>explainable score + hard rules"}
  gate --> autonomy["Autonomy level<br/>hands-off, supervised or assisted"]
  autonomy --> rollout["Risk-proportional rollout<br/>canary size, bake time, error budget"]
  rollout --> canary{"Canary analysis<br/>synthetic load + Cloud Monitoring"}
  canary -->|healthy| promote["Promote to 100 percent"]
  canary -->|degraded| rollback["Roll back"]
  rollback --> incident["Incident issue<br/>incident flow started via the Flows API"]
  incident --> revert["Revert MR<br/>verified file by file, then fast-tracked"]
  revert --> mrp
  promote --> ledger[("Autonomy Ledger<br/>Cloud Run + Firestore")]
  rollback --> ledger
  ledger --> trust["Per-area trust<br/>from real rollout outcomes"]
  trust -.-> gate
```

Sequence diagrams for each part of the loop are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Nine stages, one loop

Each stage is touched by an agent, a flow or a pipeline job. The evidence column links to runs in this project.

| Stage | What RiskGate does | GitLab features | Evidence |
|---|---|---|---|
| **Plan** | The delivery flow starts when an issue labelled `~riskgate` is created, or when its service account is mentioned. The planner agent posts a plan: files, predicted risk, tests and acceptance criteria. A plan rated high risk, or one that touches guardrail or infrastructure paths, waits for a human approval. | Issues, labels, issue templates, Duo custom flow, *Work item created* and *Mention* triggers, Human Input step | (link after first run) |
| **Create** | The developer agent creates the branch `riskgate/<iid>-<slug>`, commits the change with tests and opens an MR that closes the issue. A semantic-review agent posts a structured risk verdict on the MR. | Merge requests, Duo flow tools, Code Owners | (link after first run) |
| **Verify** | Lint, tests with coverage, and schema validation of the flows and of the CI config. The flow waits for the pipeline. On failure a fixer agent reads the job logs and pushes a fix, at most twice, each commit tagged `RiskGate-Fix-Attempt: <n>`. | GitLab CI/CD, merge request pipelines, coverage reports | (link after first run) |
| **Secure** | SAST, Secret Detection, Dependency Scanning, Container Scanning, IaC scanning, `pip-audit` and a license check. A leaked secret, a critical vulnerability or a denied license forces a human. | Security scanning templates, security report artifacts | (link after first run) |
| **Package** | The image is built, pushed to the Container Registry and signed keyless with cosign. syft writes a CycloneDX SBOM, which the gate diffs against `main`. The Python package is published to the project's package registry. | Container Registry, Package Registry, CI ID tokens | (link after first run) |
| **Govern** | The risk gate scores the MR, posts an explainable report, sets `riskgate::<level>`, and either sets auto-merge or asks for a human. Edits to the gate's own guardrails are always `assisted`. Every decision is recorded in the Autonomy Ledger. | Policy as code, scoped labels, auto-merge, MR notes, Code Owners, Duo Code Review instructions | (link after first run) |
| **Release** | A semantic version from the change type and a GitLab Release with notes. A staging deploy with smoke tests, then a production canary rendered as a child pipeline from the gate's decision. | Releases, environments, dynamic child pipelines, manual jobs | (link after first run) |
| **Configure** | The Google Cloud infrastructure is OpenTofu code that CI validates. The RiskGate policy, its settings and the Duo execution environment are versioned in the repository. The Ledger reads a GitLab feature flag. | Infrastructure as code, Feature Flags, `agent-config.yml` | (link after first run) |
| **Monitor** | Canary analysis promotes or rolls back. A rollback opens an incident and starts the incident flow. The flow reads service health from the `riskgate-ops` MCP server, posts a root cause and opens a revert MR. | Incidents, Flows REST API, MCP clients, environments | (link after first run) |

The full evidence checklist is in [docs/STAGES.md](docs/STAGES.md).

## Autonomy levels

The policy lives in [`.riskgate/policy.yml`](.riskgate/policy.yml). The thresholds below are its defaults.

| Level | When | Before merge | Before production |
|---|---|---|---|
| `hands-off` | score below 0.30, or a verified revert, or a docs-only change | The gate sets auto-merge. | Nobody. Canary analysis promotes or rolls back on its own. |
| `supervised` | score of 0.30 or more and below 0.70, or a rule that sets a floor (infrastructure, weakened tests, high-severity vulnerability) | The gate sets auto-merge. | The canary deploys and is analysed. A human plays the `promote` job. |
| `assisted` | score of 0.70 or more, or a rule that forces it (secret, critical vulnerability, denied license, self-modification) | The gate asks for human review and does not merge. | A human starts the canary and the promotion. |
| `blocked` | only when a human rejects the agent's plan | The flow stops and explains why. | n/a |

**How the score is made.** Eleven hard features (diff size, files changed, sensitive paths, dependency changes, new SBOM components, vulnerabilities, missing tests, weakened tests, coverage drop, fix attempts, and the failure rate of the touched code areas) plus the agent's semantic risk are normalised to 0..1, weighted and passed through a logistic function: `score = sigmoid(bias + Σ weight × value)`. The gate also computes a `hard_score` without the semantic term. The decision then follows a fixed precedence:

1. The score band gives the starting level.
2. If the semantic score and the hard score disagree by 0.45 or more, the level goes up one step.
3. Rules with a minimum level raise it to at least that level.
4. Rules with an exact level override everything above. If several fire, the strictest wins.

The MR report lists every contribution, every fired rule and every missing input, so a reviewer can see why a change got its level.

## Risk-proportional rollout

The score also shapes the production rollout. The policy interpolates linearly between a low-risk and a high-risk setting: the canary goes from 50 % down to 5 % (rounded to the nearest 5), the bake time from 3 to 15 minutes, and the allowed error ratio from 5 % down to 1 %. These are the values the default policy computes for four example scores:

| Score | Level from the score band | Canary traffic | Bake time | Max error ratio | Promotion |
|---|---|---|---|---|---|
| 0.1 | hands-off | 45 % | 4 min | 0.046 | automatic |
| 0.3 | supervised | 35 % | 7 min | 0.038 | manual |
| 0.5 | supervised | 30 % | 9 min | 0.030 | manual |
| 0.7 | assisted | 20 % | 11 min | 0.022 | manual canary and promotion |

Every canary must also keep p95 latency under 1200 ms and see at least 30 requests. Synthetic load runs at 2 requests per second. A hard rule can change the level, and then the promotion mode follows the final level. The canary size, bake time and error budget always come from the score.

## What makes it different

1. **Risk-proportional progressive delivery.** The score sets canary size, bake time and error budget on a continuous scale. It is not only a three-way bucket.
2. **Runtime trust feedback.** Each code area gets a trust value computed from real rollout outcomes: a Beta(1, 9) posterior over promotions and rollbacks. Areas that broke production recently lose autonomy automatically and win it back with successful releases.
3. **Supply-chain signals in the gate.** The SBOM is diffed against the `main` baseline to find new packages and license violations, and the image signature is checked with cosign before deploy.
4. **Disagreement escalation.** When the LLM review and the hard signals disagree strongly, the level goes up one step. Neither side can wave a change through on its own.
5. **Guardrails the agents cannot loosen.** Any change to the gate's policy, its scoring code, the CI configuration or the Duo configuration is forced to `assisted`. Verified reverts are fast-tracked, and fake reverts are detected.
6. **A closed loop.** A canary failure triggers a rollback, then an incident issue, then the incident flow (started by CI through the Flows API), then a verified revert MR. The gate fast-tracks the revert, and `main` is healthy again with no human.

## Prior art, and how RiskGate differs

Risk-scored delivery is a well-explored idea, and we learned from the projects that came before.

- **Launch Control** (GitLab AI Hackathon, February 2026, "Easiest to Use") showed a multi-agent release evaluation with a weighted risk score, policy files and a GO / NEEDS_REVIEW / BLOCK verdict. Its roadmap named an outcome feedback loop. RiskGate turns the verdict into enforced behaviour (merge, rollout shape, promotion) and builds that feedback loop from rollout outcomes.
- **earned-autonomy** (this edition) earns autonomy levels through Brier-scored forecasts of whether a change will break `main`. RiskGate earns autonomy per change and per code area from production outcomes, and adds rollout shaping and supply-chain signals. The two ideas are complementary: forecast scoring could calibrate RiskGate's score.
- **gitdone** (this edition) takes an issue to Cloud Run with a rollback guard. RiskGate adds the risk-proportional canary, the incident flow and the verified revert, so the remediation also goes through the gate.

A longer, sourced comparison is in [docs/COMPARISON.md](docs/COMPARISON.md).

## Where to look (for judges)

Agent session pages are only visible to logged-in project members, so every agent step also leaves a note on the issue or the MR.

| What | Link |
|---|---|
| Closed demo issues with their summary notes | (link after first run) |
| A hands-off MR with its RiskGate report | (link after first run) |
| A supervised MR and its manual promotion | (link after first run) |
| An assisted MR stopped by the self-modification rule | (link after first run) |
| The chaos canary, its rollback, the incident and the verified revert | (link after first run) |
| Pipeline history, including flow runs (`source: duo_workflow`) | (link after first run) |
| Autonomy Ledger dashboard on Cloud Run | (link after first run) |
| Demo video (under 3 minutes) | (link after first run) |

## Quickstart

Run the engine, the Ledger and the tests locally (Python 3.12 and [uv](https://docs.astral.sh/uv/)):

```sh
uv sync --all-extras
uv run pytest
RISKGATE_SEED_DEMO=1 uv run riskgate-ledger             # Ledger with sample decisions on http://localhost:8080
uv run riskgate features --base origin/main --out features.json
uv run riskgate score --features features.json --out-dir riskgate-out
uv run riskgate explain --decision riskgate-out/decision.json
```

The full setup puts the project into a GitLab group with the Duo Agent Platform, enables the two flows with their triggers, sets the CI variables and, optionally, bootstraps Google Cloud:

- English: [docs/SETUP.md](docs/SETUP.md)
- Türkçe: [docs/SETUP_TR.md](docs/SETUP_TR.md)
- Demo storyboard and the four demo issues: [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md)

## Security model

- **Agents cannot merge, approve or release.** GitLab limits the flow's token to the `ai_workflows` scope. Merges and decision labels come from CI jobs that apply the policy, never from an agent.
- **Agents cannot loosen their own gate.** The `self-modification` rule forces `assisted` on any change to `.riskgate/`, `.gitlab-ci.yml`, `ci/`, `.gitlab/duo/`, `flows/`, `agents/` and the scoring, policy and auth modules. Code Owners covers the same paths.
- **Reverts are verified.** A revert is fast-tracked only if it names the reverted MR, that MR really was rolled back, it touches exactly the same files, and every file matches its content before the bad merge.
- **Keyless service auth.** Pipelines and flows call the Ledger and the MCP server with short-lived GitLab OIDC ID tokens (audience `riskgate`, allow-listed project). Deploys to Google Cloud use Workload Identity Federation, limited to protected refs, so no cloud keys exist. Static keys are optional fallbacks only: MCP keys for people using an IDE (kept in Secret Manager) and Ledger write tokens.
- **Untrusted text stays data.** Every branch in the flows is taken on a token printed by a deterministic `riskgate-flow` command, which validates anything an agent wrote. Each agent gets a narrow tool list, and flow jobs hold no CI secrets.

The threat model, token handling and residual risks are in [SECURITY.md](SECURITY.md).

## Honest limits

- **A personal access token does the merging.** The hackathon sandbox gives entrants no project access tokens or service accounts, and GitLab does not let a flow's token merge. A CI job therefore merges, labels and comments with the entrant's PAT, stored as a masked and hidden CI variable, so those actions show up under the entrant's name. The decision record in each report and in the Ledger names the pipeline that acted.
- **The demo failure is injected.** The fourth demo scenario sets `RISKGATE_CHAOS_CANARY_FAULT_RATE`, so that a share of the canary's API requests return HTTP 500. The change that gets reverted was not really at fault. The demo shows the mechanics of the loop, not a real bug.
- **Google Cloud is optional.** Without it, the gate, the flows, the Ledger (run locally) and the release still work, and the production rollout renders a single `rollout:skipped` job.
- **The score is a policy, not a probability.** The weights are hand-set priors in the policy file. The Ledger's calibration chart compares predicted scores with observed rollback rates once there is data. The calibration job only proposes changes to the hands-off threshold, after at least 10 decisions, and it opens an MR that the self-modification rule forces to `assisted`.
- **Flows cannot start flows.** GitLab requires a human action for triggers, so CI starts the incident flow through the Flows REST API with the same PAT.
- **The gate runs from the MR's own checkout.** Code Owners and the self-modification rule protect the gate's code, but the sandbox does not let entrants make Code Owner approval mandatory. See [SECURITY.md](SECURITY.md) for this residual risk.
- **Some platform behaviour is still young.** Trigger types and Human Input steps vary across GitLab versions and group settings. The setup guides describe the fallbacks.

## Repository map

| Path | What it holds |
|---|---|
| [`.riskgate/`](.riskgate/policy.yml) | `policy.yml` (the gate policy as code) and `config.yml` (non-secret settings) |
| `src/riskgate/` | Engine (features, scoring, policy, rollout, report, calibration), GitLab and Ledger clients, the `riskgate` CLI, `riskgate-flow` and the child-pipeline generator |
| `src/riskgate/ledger/` | The Autonomy Ledger: FastAPI app, dashboard, API and stores (memory, SQLite, Firestore) |
| `src/riskgate/ops/` | Cloud Run and Cloud Monitoring helpers, canary analysis, the `riskgate-ops` MCP server and CLI |
| [`flows/`](flows/riskgate-delivery.yml) | Duo custom flows: [`riskgate-delivery.yml`](flows/riskgate-delivery.yml) and [`riskgate-incident.yml`](flows/riskgate-incident.yml) |
| [`agents/`](agents/riskgate-explainer.yml) | The `riskgate-explainer` custom agent for Agentic Chat |
| [`.gitlab/duo/`](.gitlab/duo/agent-config.yml) | Flow execution config, MCP client example, Duo Code Review instructions |
| [`.gitlab-ci.yml`](.gitlab-ci.yml), `ci/` | The pipeline: lint, test, secure, package, gate, release, deploy, rollout and report |
| [`infra/`](infra/README.md) | OpenTofu for Google Cloud: Workload Identity Federation, Artifact Registry, Cloud Run, Firestore |
| `scripts/` | Flow validation and export, CI helpers, the Google Cloud bootstrap |
| `tools/schemas/` | Vendored GitLab JSON schemas used by the validators |
| `tests/` | pytest suites, one directory per component |
| `docs/` | [Architecture](docs/ARCHITECTURE.md), [stages](docs/STAGES.md), [comparison](docs/COMPARISON.md), setup ([EN](docs/SETUP.md), [TR](docs/SETUP_TR.md)), [demo script](docs/DEMO_SCRIPT.md), [build spec](docs/SPEC.md) |

Release history is in [CHANGELOG.md](CHANGELOG.md).

## License

RiskGate is released under the [MIT License](LICENSE). Copyright (c) 2026 Seyit Kaan Güneş. Third-party material is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
