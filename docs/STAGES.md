# Stage evidence checklist

The hackathon rewards touching the nine post-code DevSecOps stages, and judges may assess submissions from the text alone, sometimes with automated analysis. This page lists, for every stage, what RiskGate does, which file implements it, and the evidence to link once the demo has run. Replace each "(link after first run)" with a permanent link, then copy the links into the stage table in the [README](../README.md).

Rules for good evidence:
- Link to things that anonymous visitors can open: issues, MRs, notes, pipelines, jobs, releases, environments and the Ledger. Agent session pages (`/-/automate/agent-sessions/...`) return 404 when logged out, so use them only in the video.
- Prefer a note or a job log line that shows the action over a page that only shows a result.
- Use the closed demo issues from [DEMO_SCRIPT.md](DEMO_SCRIPT.md). Each one ends with a `riskgate:summary` note that lists the stages with their links.

## Plan

- **What happens:** creating an issue with `~riskgate` triggers the delivery flow. The planner agent posts the plan. Risky plans pause at a Human Input approval.
- **Implemented in:** [`flows/riskgate-delivery.yml`](../flows/riskgate-delivery.yml) (components `init`, `planner`, `plan_gate`, `plan_approval`), [`.gitlab/issue_templates/RiskGate task.md`](../.gitlab/issue_templates/RiskGate%20task.md)
- **Evidence:**
  - [ ] An issue created from the template, with the flow's "has started" note: (link after first run)
  - [ ] The planner's plan note on that issue: (link after first run)
  - [ ] A plan approval on the supervised or assisted demo issue (screenshot or video timestamp): (link after first run)

## Create

- **What happens:** the developer agent creates the branch `riskgate/<iid>-<slug>`, commits code and tests, and opens an MR that closes the issue. The semantic-review agent posts its verdict.
- **Implemented in:** `flows/riskgate-delivery.yml` (components `developer`, `find_mr`, `semantic_review`, `post_semantic`), `src/riskgate/flowctl.py`
- **Evidence:**
  - [ ] An MR opened by the flow, labelled `riskgate`, with `Closes #N`: (link after first run)
  - [ ] The `riskgate:semantic` note on that MR: (link after first run)

## Verify

- **What happens:** lint, tests with coverage, flow validation and CI schema validation run on every MR. The flow waits for the pipeline, and a fixer agent repairs failures (at most 2 attempts).
- **Implemented in:** [`.gitlab-ci.yml`](../.gitlab-ci.yml) and `ci/` (jobs `lint`, `test`, `flows:validate`, `ci:validate`), `flows/riskgate-delivery.yml` (`wait_pipeline`, `fix_budget`, `fixer`)
- **Evidence:**
  - [ ] A passing MR pipeline with the `test` job and its coverage: (link after first run)
  - [ ] Optional: a commit with a `RiskGate-Fix-Attempt:` trailer: (link after first run)
  - [ ] The pipeline list showing flow runs (`source: duo_workflow`) next to regular pipelines: (link after first run)

## Secure

- **What happens:** SAST, Secret Detection, Dependency Scanning, Container Scanning, IaC scanning, `pip-audit` and a license check. Their reports feed the gate.
- **Implemented in:** `.gitlab-ci.yml` and `ci/` (GitLab security templates, `deps:audit`, `license:check`), `src/riskgate/features.py`
- **Evidence:**
  - [ ] An MR pipeline with the security jobs: (link after first run)
  - [ ] The "Findings" section of a RiskGate report note: (link after first run)

## Package

- **What happens:** the image is built and pushed to the Container Registry, signed keyless with cosign and described by a CycloneDX SBOM. The Python package goes to the project's package registry. The gate diffs the SBOM against `main`.
- **Implemented in:** `.gitlab-ci.yml` and `ci/` (`build:image`, `sbom:image`, `package:publish`), [`Dockerfile`](../Dockerfile), `src/riskgate/supplychain.py`
- **Evidence:**
  - [ ] The `build:image` job log with the cosign signing step: (link after first run)
  - [ ] The `sbom:image` artifact: (link after first run)
  - [ ] The Container Registry and Package Registry pages: (link after first run)
  - [ ] The "Supply chain" section of a RiskGate report note: (link after first run)

## Govern

- **What happens:** the risk gate scores the MR, upserts the report note, sets `riskgate::<level>`, and either sets auto-merge or asks for a human. Guardrail edits are forced to `assisted`. Every decision goes to the Autonomy Ledger.
- **Implemented in:** `src/riskgate/scoring.py`, `src/riskgate/policy.py`, [`.riskgate/policy.yml`](../.riskgate/policy.yml), `src/riskgate/cli.py` (`gate`), [`.gitlab/CODEOWNERS`](../.gitlab/CODEOWNERS)
- **Evidence:**
  - [ ] A hands-off MR with its report note and auto-merge: (link after first run)
  - [ ] A supervised MR with the `infrastructure` rule fired: (link after first run)
  - [ ] An assisted MR with the `self-modification` rule fired and the request for human review: (link after first run)
  - [ ] The Ledger's decision page for one of these MRs: (link after first run)

## Release

- **What happens:** `release-prep` computes the next semantic version, and the pipeline creates a GitLab Release with notes. The image is deployed to staging and smoke-tested. The production rollout runs as a child pipeline generated from the decision.
- **Implemented in:** `.gitlab-ci.yml` and `ci/` (`release:prep`, `release`, `deploy:staging`, `verify:staging`, `rollout:plan`, `rollout:production`), `src/riskgate/pipeline_gen.py`
- **Evidence:**
  - [ ] A GitLab Release with notes: (link after first run)
  - [ ] The `staging` and `production` environments with their deployments: (link after first run)
  - [ ] A child pipeline with `canary:deploy`, `canary:analyze` and an automatic `promote` (hands-off): (link after first run)
  - [ ] A child pipeline where `promote` was played by a human (supervised): (link after first run)

## Configure

- **What happens:** the Google Cloud infrastructure is OpenTofu code that CI validates. The policy, the settings and the Duo execution environment are versioned in the repository. The Ledger's calibration panel is controlled by a GitLab feature flag.
- **Implemented in:** [`infra/`](../infra/README.md), `.gitlab-ci.yml` and `ci/` (`infra:validate`), `.riskgate/config.yml`, [`.gitlab/duo/agent-config.yml`](../.gitlab/duo/agent-config.yml), `src/riskgate/ledger/flags.py`
- **Evidence:**
  - [ ] An `infra:validate` job: (link after first run)
  - [ ] The `calibration-panel` feature flag, and the dashboard with the panel shown and hidden: (link after first run)

## Monitor

- **What happens:** canary analysis compares synthetic load and Cloud Monitoring metrics with the decision's error budget and latency limit. A rollback opens an incident and starts the incident flow, which reads health from the `riskgate-ops` MCP server and opens a verified revert MR.
- **Implemented in:** `src/riskgate/ops/` (`canary.py`, `gcp.py`, `mcp_server.py`), [`flows/riskgate-incident.yml`](../flows/riskgate-incident.yml), `src/riskgate/cli.py` (`incident`)
- **Evidence:**
  - [ ] A failed `canary:analyze` job showing the error ratio above budget: (link after first run)
  - [ ] The `rollback` job: (link after first run)
  - [ ] The incident issue with its evidence note and the flow's root-cause note: (link after first run)
  - [ ] The revert MR labelled `riskgate-revert`, with the `verified-revert` rule fired and auto-merge: (link after first run)
  - [ ] The healthy pipeline on `main` after the revert: (link after first run)
  - [ ] Optional: the `monitor:agent` job running the Duo CLI with the MCP server: (link after first run)

## Cross-cutting evidence

- [ ] The Autonomy Ledger dashboard on Cloud Run: (link after first run)
- [ ] The area trust table after the rollback: (link after first run)
- [ ] The demo video on YouTube: (link after first run)
