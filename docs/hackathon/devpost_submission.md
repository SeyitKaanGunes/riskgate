# RiskGate — Devpost submission content (Life After Code / GitLab Transcend)

## Step 1 — Project overview

**Project name:**
RiskGate: Risk-Adaptive Autonomy for DevSecOps

**Elevator pitch:**
Open an issue and walk away. GitLab Duo agents plan, code, test, scan, ship and monitor the change, while a risk gate decides per change whether to stay hands-off or call in a human.

## Step 2 — Project details

**About the project:** see `ABOUT` below.

**Built with:**
gitlab, gitlab-duo-agent-platform, gitlab-ci, python, fastapi, docker, google-cloud-run, google-artifact-registry, google-cloud-monitoring, terraform, model-context-protocol, cosign

**Try it out links:** (GitLab repo URL + live Cloud Run URL — after build)
**Demo video URL:** (YouTube, < 3 min — after build)

---
ABOUT
---

## Inspiration

Code generation is solved. Trust is not. Teams adopting AI agents face a false choice: approve every step and lose the speed, or go fully hands-off and hope nothing sensitive slips through. Real engineering teams do not treat every change the same way. A README typo and a database migration get very different scrutiny.

RiskGate brings that judgment to agentic DevSecOps. Autonomy is not a setting you pick once. It is earned per change, based on evidence.

## What it does

You open an issue and walk away. GitLab Duo agents and flows take it from idea to production across all nine DevSecOps stages:

1. **Plan**: an intake flow, triggered when the issue is created, refines it into acceptance criteria, labels, weight and a step-by-step plan posted as a comment.
2. **Create**: a developer agent implements the change on a branch, writes tests and opens a merge request linked to the issue.
3. **Verify**: GitLab CI runs lint, unit tests and coverage. If the pipeline fails, the agent reads the job logs and pushes a fix, with a bounded number of retries.
4. **Secure**: SAST, Secret Detection, Dependency Scanning and Container Scanning run on every merge request. A security triage agent separates real findings from noise and commits fixes for the real ones.
5. **Package**: the pipeline builds a container image, pushes it to the GitLab Container Registry, generates a CycloneDX SBOM and signs the image with cosign.
6. **Govern (the RiskGate)**: a risk-scoring step combines hard signals (diff size, files under CODEOWNERS-protected paths, new dependencies, open vulnerabilities by severity, coverage delta, schema migrations, infrastructure changes) with an LLM review of the diff's semantic risk. It outputs a risk score and an evidence pack. A policy file in the repo (`.riskgate/policy.yml`) maps the score to an autonomy level:
   - **Low risk → Hands-off**: auto-merge, deploy to staging, validate, promote to production. Nobody is paged.
   - **Medium risk → Supervised**: everything runs through staging, then the flow pauses on a Human Input step before production.
   - **High risk → Assisted**: the flow pauses before merge and hands the reviewer the evidence pack.
7. **Release**: on merge, the pipeline tags a semantic version, publishes a GitLab Release with agent-written release notes, and deploys to Cloud Run: staging first, then production through a canary traffic split.
8. **Configure**: all infrastructure (Cloud Run services, Artifact Registry, IAM) is Terraform with GitLab-managed state. Medium-risk features ship dark behind GitLab feature flags.
9. **Monitor**: after each production rollout, a monitoring agent checks health and error rate through an MCP server connected to Google Cloud Monitoring. If the service degrades, it shifts traffic back to the last good revision and opens an incident issue.

At the end, the flow posts one summary on the original issue: what changed, the risk score and why, which gates were cleared, and links to the pipeline, release and deployment. Every decision is also recorded in the **Autonomy Ledger**, the project's own web app, which shows each change's risk score, autonomy level, stages covered and outcome.

RiskGate dogfoods itself: the Autonomy Ledger is built and shipped by the same agents it audits.

## How it's built

- **GitLab Duo Agent Platform**: custom flows (flow registry v1 YAML) built from Agent, AI Task, Tool and Human Input components, connected by conditional routers. Triggers start them on issue creation, merge request events and mentions. Custom agents handle security triage and release notes. An MCP client connection gives the monitoring agent access to Google Cloud Monitoring. Agent tool governance limits each agent to the tools it needs.
- **One orchestrator, not a chain**: Duo triggers must come from a human action, so one flow can't fire another. A single orchestrator flow drives the loop and polls pipeline and merge request state through tools.
- **GitLab CI/CD**: lint, test, security scanning templates, build/sign/SBOM, risk-score, deploy-staging, smoke-test, deploy-production (canary) and post-deploy-verify, with GitLab environments for deployment history.
- **App**: the Autonomy Ledger, a containerized Python/FastAPI service.
- **Google Cloud**: Cloud Run (staging and production), Artifact Registry and Cloud Monitoring. The deployment code lives in the repo under `infra/terraform`.
- **Explainable scoring**: every risk factor and its weight appears in the merge request comment, so humans can audit and tune the policy.

## Challenges we ran into

[TODO: fill in after the build]

## Accomplishments that we're proud of

[TODO: fill in after the build]

## What we learned

[TODO: fill in after the build]

## What's next for RiskGate

- Calibrate the policy thresholds from the project's own history (reverted merge requests, incidents, rollbacks) so the gate tunes itself over time.
- Publish the RiskGate flow to the AI Catalog so any GitLab project can enable it.
- Enforce organization-wide risk policies through GitLab compliance frameworks.

---

## Step 3 — Additional info

- **Special prizes opt-in:** none (Most Environmentally Impactful not selected)
- **Country of residence:** Turkey
- **Organization:** (empty)
- **GitLab project URL:** (after build)
- **Path and autonomy level:** Start Fresh: Hands-off
- **DevSecOps stages:** Plan, Create, Verify, Package, Secure, Release, Configure, Monitor, Govern
- **Deployed URL (optional for Path A):** (after build, Cloud Run)
- **Testing instructions:** see below
- **Eligibility checkboxes:** must be ticked by the user (legal attestations)

**How the project meets the main technology requirement:**
RiskGate is built on the GitLab Duo Agent Platform. Its core is a custom flow (flow registry v1 YAML, versioned in the repository and published to the AI Catalog) made of Agent, AI Task, Tool and Human Input components connected by conditional routers. Duo Agent Platform triggers (issue created, merge request events, mentions) start the flow, and it runs as a composite-identity service account. Custom agents handle security triage and release notes. An MCP client connects Duo to a monitoring MCP server for post-deploy verification and rollback. Agent tool governance limits each agent to the tools it needs. GitLab CI/CD runs the deterministic steps (security scanning templates, container registry, environments, releases, feature flags), and the project's pipeline history shows the full loop running from issue to production.

**Testing instructions:**
The repository README explains how to enable the RiskGate flow in your own GitLab project and deploy the Autonomy Ledger to Google Cloud Run with the included Terraform. To see completed runs without setup, open the closed issues labelled `riskgate`: each one links to its merge request, pipeline, risk report, release and deployment, and ends with the agent's summary comment.
