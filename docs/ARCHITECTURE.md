# RiskGate architecture

This document explains how the parts of RiskGate fit together. The binding contract for names, signatures, JSON shapes and environment variables is [SPEC.md](SPEC.md). The security model is in [SECURITY.md](../SECURITY.md).

## 1. Components

```mermaid
flowchart LR
  subgraph GL["GitLab.com project"]
    issues["Issues and merge requests"]
    flows["Duo custom flows<br/>riskgate-delivery, riskgate-incident"]
    explainer["Custom agent<br/>riskgate-explainer"]
    ci["CI/CD pipelines<br/>MR, main, rollout child"]
    registry["Container and package registries"]
  end
  subgraph GCP["Google Cloud"]
    ar["Artifact Registry"]
    staging["Cloud Run<br/>Ledger staging"]
    prod["Cloud Run<br/>Ledger production"]
    ops["Cloud Run<br/>riskgate-ops MCP server"]
    fs[("Firestore")]
    mon["Cloud Monitoring"]
  end
  issues -->|"triggers"| flows
  flows -->|"branches, commits, MRs, notes"| issues
  issues -->|"MR and main pipelines"| ci
  ci -->|"Flows API"| flows
  ci -->|"image, package"| registry
  ci -->|"signed image"| ar
  ar --> staging
  ar --> prod
  ci -->|"deploy, smoke test"| staging
  ci -->|"canary, promote, rollback"| prod
  ci -->|"decisions, trust"| prod
  staging --> fs
  prod --> fs
  flows -->|"MCP"| ops
  ops -->|"metrics"| mon
  ops -->|"rollback"| prod
  explainer -->|"reads"| issues
```

| Component | Runs in | Code | Role |
|---|---|---|---|
| Risk engine | CI jobs and the CLI | `src/riskgate/{features,scoring,policy,rollout,report,calibrate,supplychain,semantic,diffutil,areas,config}.py` | Turns a change into features, a score, an autonomy level and a rollout plan. Pure functions with no network access. |
| `riskgate` CLI | CI jobs | `src/riskgate/cli.py`, `gitlab.py`, `ledger_client.py` | Runs the gate on MR pipelines, plans the rollout on `main`, prepares releases, writes summaries, opens incidents, runs calibration. |
| `riskgate-flow` | Duo flow jobs (`run_command`) | `src/riskgate/flowctl.py` | Deterministic steps of the flows. Each command prints exactly one route token for the flow's routers. |
| Delivery flow | GitLab Duo Agent Platform | [`flows/riskgate-delivery.yml`](../flows/riskgate-delivery.yml) | Issue to MR: plan, plan approval, implementation, semantic review, pipeline wait and a bounded fix loop. |
| Incident flow | GitLab Duo Agent Platform | [`flows/riskgate-incident.yml`](../flows/riskgate-incident.yml) | Investigation, root-cause note and a deterministic revert MR. |
| `riskgate-explainer` | Agentic Chat | [`agents/riskgate-explainer.yml`](../agents/riskgate-explainer.yml) | Answers questions like "why was !12 supervised?". |
| Child pipeline generator | CI job `rollout:plan` | `src/riskgate/pipeline_gen.py` | Renders the production rollout pipeline from the decision. |
| Autonomy Ledger | Cloud Run (staging and production) | `src/riskgate/ledger/` | Decision records, outcomes, per-area trust, calibration data and the public dashboard. It is also the application that RiskGate deploys. |
| `riskgate-ops` | Cloud Run and CI jobs | `src/riskgate/ops/` | Cloud Run deploy, traffic, rollback and metrics. Canary analysis. An MCP server for flows, IDEs and the Duo CLI. |
| Infrastructure | OpenTofu, applied once by a bootstrap | [`infra/`](../infra/README.md) | Workload Identity Federation, Artifact Registry, Cloud Run services, Firestore, Secret Manager. |

Three platform facts shaped this layout:
- **A flow's token cannot merge, approve or create releases.** GitLab limits it to the `ai_workflows` scope. The flows therefore do the agentic work (planning, coding, reviewing, investigating), and CI jobs enforce the decision.
- **A flow cannot start another flow.** Triggers need a human action. CI starts the incident flow through the Flows REST API instead.
- **CI cannot use dotenv variables in `rules:`.** The rollout is therefore rendered as a dynamic child pipeline, whose jobs are automatic or manual according to the decision.

## 2. Issue to merge request (delivery flow)

```mermaid
sequenceDiagram
  autonumber
  actor H as Human
  participant GL as GitLab
  participant DF as Delivery flow
  participant FC as riskgate-flow
  H->>GL: Create an issue from the RiskGate task template (label riskgate)
  GL->>DF: Work item created trigger (or a mention)
  DF->>FC: init
  FC-->>DF: go (or skip without the label)
  DF->>DF: planner agent writes plan.json
  DF->>GL: plan note on the issue
  DF->>FC: plan-gate
  alt high risk, invalid plan, or guardrail and infrastructure paths
    FC-->>DF: approve
    DF->>H: Human Input step in the Sessions page
    H-->>DF: approve, modify or reject
  else
    FC-->>DF: proceed
  end
  DF->>GL: developer agent creates the branch, the commit and the MR
  DF->>FC: find-mr
  FC-->>DF: found
  DF->>DF: semantic-review agent writes semantic.json
  DF->>FC: post-semantic
  FC->>GL: semantic note on the MR
  loop every run, until the MR pipeline finishes
    DF->>FC: wait-pipeline
  end
  opt pipeline failed and the fix budget allows it
    DF->>FC: fix-attempt
    DF->>GL: fixer agent commits a fix with a RiskGate-Fix-Attempt trailer
    Note over DF: back to the semantic review
  end
  DF->>FC: handoff
  FC->>GL: handoff note on the issue saying what happens next
```

The developer agent always targets `main`, labels the MR `riskgate` and writes `Closes #<issue>` in its description. If the plan is rejected or the loop runs out of fix attempts or time, `riskgate-flow escalate` explains on the issue why a human is needed. When an MR exists, it is labelled `riskgate::assisted`, or `riskgate::blocked` after a rejection.

## 3. Merge request pipeline and the risk gate

```mermaid
sequenceDiagram
  autonumber
  participant CI as MR pipeline
  participant G as riskgate gate
  participant GL as GitLab API
  participant L as Autonomy Ledger
  CI->>CI: lint, test with coverage, scanners, build image, SBOM, sign
  CI->>G: riskgate:gate job with the scanner reports, coverage and SBOM
  G->>G: diff from the merge base to this commit
  G->>GL: baselines from main (coverage.xml, SBOM) with the job token
  G->>GL: count fix-attempt trailers in the MR commits
  G->>GL: verified-revert checks, only when the MR names a reverted MR
  G->>L: trust of the touched code areas (ID token)
  G->>GL: wait for the semantic note for this commit (up to 5 minutes)
  G->>G: features, score, rules, autonomy, rollout
  G->>GL: upsert the report note and set the riskgate::level label (PAT)
  alt hands-off or supervised
    G->>GL: set auto-merge at this commit
  else assisted
    G->>GL: one note asking for human review, no merge
  end
  G->>L: record the decision
```

The job always writes `decision.json`, `report.md`, `riskgate.env` and `rollout.json` as artifacts. When the PAT is missing, it still computes the decision and only skips the write steps.

## 4. Main pipeline and the risk-proportional rollout

```mermaid
sequenceDiagram
  autonumber
  participant M as main pipeline
  participant GL as GitLab
  participant L as Autonomy Ledger
  participant S as Cloud Run staging
  participant C as Rollout child pipeline
  participant P as Cloud Run production
  M->>M: build, sign and SBOM for the merged commit
  M->>GL: release-prep and release (semantic version, notes)
  M->>S: deploy:staging after cosign verification
  M->>S: verify:staging with smoke tests and a short analysis
  M->>L: rollout:plan reads the merged MR's decision
  M->>C: rollout:production runs the generated child pipeline
  C->>P: canary:deploy (manual when assisted)
  C->>P: canary:analyze with synthetic load and Cloud Monitoring
  alt healthy
    C->>P: promote (automatic when hands-off, manual otherwise)
    C->>GL: summary note on the issue
    C->>L: outcome promoted
  else degraded or inconclusive
    C->>P: rollback (see section 5)
  end
```

`rollout:plan` reads the decision from the Ledger. If the Ledger has none, it parses the report note, and as a last resort it takes the autonomy from the MR label with default rollout values. A commit on `main` with no MR is treated as `supervised`. Without Google Cloud, the child pipeline has a single `rollout:skipped` job.

## 5. Canary failure, incident and verified revert

```mermaid
sequenceDiagram
  autonumber
  participant C as Rollout child pipeline
  participant P as Cloud Run production
  participant GL as GitLab
  participant L as Autonomy Ledger
  participant IFL as Incident flow
  participant O as riskgate-ops MCP
  participant G as Gate on the revert MR
  C->>P: canary:analyze finds the error ratio above budget
  C->>P: rollback job sends traffic back to the stable revision
  C->>GL: incident issue with the evidence note
  C->>L: outcome rolled_back
  C->>GL: Flows REST API starts the incident flow with a JSON goal (PAT)
  GL->>IFL: flow session starts
  IFL->>O: incident-init reads service health and revisions (ID token)
  IFL->>IFL: investigator agent reads the MR, its diff and job logs
  IFL->>GL: root-cause note on the incident
  IFL->>GL: revert command opens the revert MR with a RiskGate-Revert-Of line
  IFL->>GL: incident-close posts the summary notes
  GL->>G: MR pipeline for the revert
  G->>L: confirm that the reverted MR was rolled back
  G->>G: same files, contents from before the bad merge, so verified
  G->>GL: verified-revert rule gives hands-off, auto-merge is set
```

The investigator agent decides whether to revert. The revert itself is built through the API by deterministic code, with no git checkout and no model-written content. For each file that the failed MR changed, it restores the content from the parent of that MR's merge commit, or deletes the file if it did not exist there. Section T2 of [SECURITY.md](../SECURITY.md) lists the five checks that make a revert "verified".

## 6. Trust feedback and calibration

```mermaid
sequenceDiagram
  autonumber
  participant G as Gate on a later MR
  participant L as Autonomy Ledger
  participant K as calibrate job
  participant GL as GitLab
  Note over L: per code area, promoted counts as a success and rolled_back as a failure
  G->>L: GET /api/trust for the changed paths
  L-->>G: posterior failure rate for each area
  G->>G: area_failure_rate feature raises the score
  K->>L: list decisions with their outcomes
  K->>K: propose a new hands_off_below (needs at least 10 decisions)
  K->>GL: MR that edits .riskgate/policy.yml
  GL->>G: the self-modification rule makes that MR assisted
```

The failure rate of an area uses a Beta(1, 9) prior: `(1 + failures) / (1 + failures + 9 + successes)`. A new area starts at 0.10. One rollback and one promotion move it to 2 / 12 ≈ 0.167. The feature takes the maximum over the touched areas, divided by 0.5. An area is the directory of a file, cut to its first three segments (`src/riskgate/ledger/app.py` belongs to `src/riskgate/ledger`).

The calibration job changes only `thresholds.hands_off_below`. If more than 10 % of hands-off decisions with a known outcome were rolled back, it proposes lowering the threshold by 0.05. If none were rolled back, it proposes raising it by 0.02, up to 0.40.

## 7. Decision model

The default policy in [`.riskgate/policy.yml`](../.riskgate/policy.yml):

| Feature | Weight | Normalised value (0..1) |
|---|---|---|
| `diff_size` | 1.2 | `log1p(lines added + removed) / log1p(800)` |
| `files_changed` | 0.6 | files / 25 |
| `sensitive_paths` | 1.2 | 0 if none, else max(0.5, share of changed files on sensitive paths) |
| `dependency_changes` | 0.8 | 1 if a dependency manifest changed |
| `new_dependencies` | 1.0 | new SBOM components compared with `main`, divided by 5 |
| `vulnerabilities` | 3.0 | sum of the severity weights of the findings (critical 1.0, high 0.6, medium 0.25, low 0.05) |
| `missing_tests` | 0.8 | 1 if `src/**/*.py` changed and nothing under `tests/` did |
| `tests_weakened` | 2.0 | heuristic: deleted test files, removed test functions and asserts, added skips and xfails |
| `coverage_drop` | 1.0 | (baseline percent − current percent) / 5 |
| `fix_attempts` | 0.6 | attempts / 3 |
| `area_failure_rate` | 1.5 | maximum posterior failure rate of the touched areas / 0.5 |
| `semantic_risk` | 2.5 | the agent's review score, or 0.5 when it is missing (recorded under missing inputs) |

All values are clipped to [0, 1]. With `bias = -2.4`:

- `score = sigmoid(bias + Σ weight × value)`
- `hard_score` is the same sum without `semantic_risk`.

An empty change in an area with no history scores `sigmoid(-2.4) ≈ 0.083`.

**Worked example (computed from the formulas, not a measured result).** A change of 20 lines in 2 files with tests, in an area with no history, and a semantic score of 0.2:

| Contribution | Value |
|---|---|
| diff_size | 1.2 × 0.455 = 0.546 |
| files_changed | 0.6 × 0.08 = 0.048 |
| area_failure_rate | 1.5 × (0.10 / 0.5) = 0.300 |
| semantic_risk | 2.5 × 0.2 = 0.500 |

The score is `sigmoid(-1.006) = 0.268`, so the change is **hands-off**, with a 40 % canary, a 6-minute bake and a 0.0393 error budget. The hard score is 0.182, so there is no disagreement. Now suppose the same area has seen one promotion and one rollback. Its failure rate becomes 0.167 and its contribution 0.5. The identical change then scores 0.309, which is **supervised**, with a 35 % canary, a 7-minute bake and a 0.0376 error budget. That is the trust feedback at work.

**Rule precedence:**
1. `level = band(score)`: below 0.30 is hands-off, 0.70 and above is assisted, anything between is supervised.
2. If `|semantic_score − hard_score| ≥ 0.45`, the level goes up one step (rule `disagreement`).
3. Each fired `min_autonomy` rule raises the level to at least its value.
4. If any exact `autonomy` rule fired, the level becomes the strictest of those exact levels. This overrides steps 1 to 3.

| Hard rule | Effect |
|---|---|
| `secret-detected`, `critical-vulnerability`, `license-violation`, `self-modification` | exactly `assisted` |
| `infrastructure`, `tests-weakened`, `high-vulnerability` | at least `supervised` |
| `verified-revert`, `docs-only` | exactly `hands-off` |

**Rollout.** Each parameter is interpolated linearly on the score between its `low_risk` and `high_risk` values. The canary goes from 50 % to 5 % (rounded to the nearest 5 and clamped to [5, 50]), the bake time from 3 to 15 minutes (rounded) and the error ratio from 0.05 to 0.01 (4 decimals). The p95 limit is 1200 ms, the minimum is 30 requests and synthetic load runs at 2 requests per second. Promotion is `auto` for hands-off, `manual` for supervised and `manual_all` for assisted.

## 8. Contracts between the parts

| Contract | Value |
|---|---|
| Tracking label | `riskgate` on issues handled by the delivery flow and on every RiskGate MR |
| Decision labels | `riskgate::hands-off`, `riskgate::supervised`, `riskgate::assisted`, `riskgate::blocked` |
| Other labels | `riskgate-revert` on revert MRs, `riskgate-incident` on incident issues |
| Report note | first line `<!-- riskgate:report v1 -->`, upserted, with a fenced `json riskgate` block holding the decision |
| Semantic note | first line `<!-- riskgate:semantic v1 -->`, with a fenced `json riskgate-semantic` block |
| Issue notes | `<!-- riskgate:handoff v1 -->`, `<!-- riskgate:summary v1 -->`, `<!-- riskgate:incident v1 -->` |
| Decision JSON | schema `riskgate.decision/v1`: score, hard and semantic scores, autonomy, contributions, fired rules, top drivers, missing inputs, areas, findings summary, supply chain, rollout, policy version and hash, context links |
| Commit trailers | `RiskGate-Fix-Attempt: <n>` on fixer commits. `RiskGate-Revert-Of: !<N>` in revert MR descriptions. |
| Flow run directory | `.riskgate/run/` with `goal.txt`, `plan.json`, `mr.json`, `semantic.json`, `incident.json`, `remediation.json`, `state.json`, `log.txt` |
| Route tokens | One token per `riskgate-flow` command, written to stdout without a newline, for example `go`, `skip`, `proceed`, `approve`, `found`, `passed`, `failed`, `retry`, `exhausted`, `revert`, `opened`, `done`. `error` on unexpected exceptions, which every router's `default_route` handles. |
| Ledger API | `POST /api/decisions`, `PATCH /api/decisions/{mr_iid}`, `GET /api/decisions`, `GET /api/trust?paths=`, `GET /api/stats`, `GET /api/calibration`, `GET /health`, `GET /version` |
| MCP tools | `get_service_health`, `list_revisions`, `get_traffic`, `rollback`, `get_decision`, `get_area_trust`, `explain_policy` at `<ops url>/mcp` |

## 9. Design choices

- **The model gives evidence and deterministic code gives the decision.** The semantic review is one weighted input, bounded to [0, 1]. Hard rules and disagreement escalation keep it from deciding alone. GitLab's own Risk Assessment flow (still behind feature flags) uses the same split: the model supplies evidence and code computes the score.
- **Every route is deterministic.** Flow routers branch only on tokens printed by `riskgate-flow`. Where an agent's output matters (the plan's predicted risk, the remediation choice), the command validates the JSON file the agent wrote, and an invalid file sends the flow down the cautious path (a human plan approval, no automatic revert). This keeps the flows predictable and limits what prompt injection can steer.
- **Everything lands in notes.** Session pages are visible only to members, so plans, verdicts, reports, handoffs, incidents and summaries are all notes on the issue or the MR, and judges and auditors can read them.
- **Missing inputs are recorded and never block the pipeline.** A missing semantic review, an unreachable Ledger or missing baselines are listed as missing inputs in the report. A missing semantic review counts as 0.5 rather than 0, and an unreachable Ledger means every area gets the prior failure rate.
- **The application is the audit trail.** The Ledger is both the service that RiskGate deploys and the record of how RiskGate decided, so the loop is shown on real deployments of a real service.
