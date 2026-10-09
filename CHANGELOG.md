# Changelog

All notable changes to RiskGate are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

GitLab Releases are created by the pipeline. Their notes come from each merged MR's semantic review (`release-prep`), and this file records the larger milestones.

## [Unreleased]

### Added

- **Risk engine.** Hard features from the diff, the security reports, coverage, the SBOM and fix attempts. A logistic score with an explainable list of contributions. Hard rules, disagreement escalation and a fixed rule precedence. Policy as code in `.riskgate/policy.yml`.
- **Risk-proportional rollout.** Canary size, bake time and error budget are interpolated from the score. The promotion mode follows the autonomy level.
- **Supply-chain signals.** An SBOM diff against the `main` baseline, a license deny list and cosign signature verification before deploy.
- **Verified reverts.** A revert MR is fast-tracked only when it restores exactly the files and contents from before the failed merge.
- **`riskgate` CLI** with the commands `features`, `score`, `gate`, `rollout-plan`, `release-prep`, `summarize`, `ledger-outcome`, `incident`, `calibrate`, `config` and `explain`.
- **GitLab Duo flows.** `riskgate-delivery` (issue to merge request, with plan approval, semantic review and a bounded fix loop) and `riskgate-incident` (investigation and deterministic revert). Both are driven by the `riskgate-flow` route commands.
- **`riskgate-explainer`**, a custom agent for Agentic Chat.
- **Autonomy Ledger.** A FastAPI service with a dashboard, a decision API, per-area trust, a calibration view, GitLab OIDC auth, fault injection for demos and a feature-flagged panel. Stores: memory, SQLite and Firestore.
- **`riskgate-ops`.** Cloud Run and Cloud Monitoring helpers, canary analysis with synthetic load, and an MCP server for health, revisions, traffic, decisions, trust and rollback.
- **CI/CD.** Lint, tests with coverage, flow and CI schema validation, GitLab security scanners, image build, SBOM, keyless signing, the risk gate on merge request pipelines, releases, a staging deploy and a production canary as a generated child pipeline.
- **Infrastructure.** OpenTofu for Workload Identity Federation, Artifact Registry, Cloud Run, Firestore and Secret Manager, plus a one-time bootstrap script.
- **Documentation.** README, architecture, stage evidence, comparison with prior art, setup guides in English and Turkish, the demo script, the security model, issue and MR templates, and Code Owners.
