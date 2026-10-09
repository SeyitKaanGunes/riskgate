# RiskGate: implementation spec (build contract)

This file is the contract between all components. **Every implementer must follow the names, signatures, file paths, env vars, JSON shapes and route tokens here exactly.** If something here is wrong or impossible, implement the closest correct thing, and document the deviation at the top of your summary. Do not silently rename anything.

Research notes with verified platform facts live in `docs/research/` (read the files relevant to your component; they are long, so search them):
- `flow-registry-v1.md`: custom flow YAML (components, routers, tools, pitfalls; Example B is the closest template)
- `duo-platform-config.md`: agent-config.yml, MCP clients, triggers, tokens, Duo CLI, catalog sync, AI Catalog
- `gitlab-cicd.md`: CI templates, docker builds, SBOM, cosign, releases, auto-merge, dotenv and child pipelines, token powers
- `gcp-deploy.md`: WIF from GitLab OIDC, Artifact Registry, Cloud Run canary and rollback, Cloud Monitoring queries, Terraform, Firestore
- `mcp-server.md`: Python MCP SDK v2 (`mcp==2.3.0`, `MCPServer`), auth, Cloud Run, and GitLab Duo as an MCP client
- `hackathon-intel.md`: sandbox limits (Developer + AI role, no project tokens or Maintainer, no GitLab-managed TF state), prior art, judging

---

## 0. What RiskGate is (one paragraph)

You open an issue, and RiskGate takes it to production. A GitLab Duo **custom flow** plans, implements, opens the MR, reviews its semantic risk, waits for CI and fixes failures. The CI pipeline runs tests, security scanners, SBOM, signing and the **risk gate**. The gate combines hard signals, supply-chain signals, runtime trust of the touched code areas and the agent's semantic review into one explainable score. A policy file maps the score to an **autonomy level** and to a **risk-proportional rollout**: canary size, bake time and SLO strictness scale with risk. Low risk ships with no human. Medium risk waits for a human before production. High risk waits for a human before merge.

After deploy, canary analysis (synthetic load plus Cloud Monitoring) promotes or rolls back. A rollback opens an incident and starts the **incident flow** through the Flows REST API. That flow investigates through the `riskgate-ops` MCP server and opens a deterministic revert MR, which the gate fast-tracks only when it can verify that it really is a revert. Every decision and its outcome lands in the **Autonomy Ledger** (FastAPI on Cloud Run). The Ledger feeds per-area trust back into the next decisions. A calibration job can propose policy changes as an MR, but agents may never approve changes to their own guardrails: the self-modification rule forces those MRs to `assisted`.

### Differentiators (state them in docs and the Devpost text)
1. **Risk-proportional progressive delivery.** The score sets canary %, bake time and error budget continuously, not just a 3-way bucket.
2. **Runtime trust feedback.** Per-code-area trust is computed from real rollout outcomes (a Beta posterior over rollbacks). Areas that broke production recently lose autonomy automatically and regain it with successful releases.
3. **Supply-chain signals in the gate.** SBOM diff against the `main` baseline (new packages, license violations) and a cosign signature check before deploy.
4. **Disagreement escalation.** When the LLM review and the hard signals disagree strongly, autonomy goes up one level; neither side can unilaterally wave a change through.
5. **Guardrails the agents cannot loosen.** Any change to the gate's own policy, scoring code, CI or Duo config is forced to `assisted`. Verified reverts are fast-tracked, and fake reverts are detected.
6. **Closed loop.** A canary failure triggers rollback, then an incident issue, then the incident flow (started by CI via the Flows API), then a verified revert MR. The gate fast-tracks that MR, and `main` is healthy again with no human.

---

## 1. Repository layout and ownership

Each workstream owns its files. Never edit files owned by another workstream. If you need something from another workstream, code against the interface in this spec.

| WS | Owner of |
|---|---|
| **W1 engine** | `src/riskgate/{config,policy,areas,diffutil,features,supplychain,semantic,scoring,rollout,report,calibrate}.py`, `.riskgate/policy.yml`, `.riskgate/config.yml`, `tests/engine/**` |
| **W2 gitlab+cli** | `src/riskgate/{gitlab,ledger_client,cli}.py`, `tests/cli/**` |
| **W3 duo** | `src/riskgate/flowctl.py`, `flows/**`, `agents/**`, `.gitlab/duo/**`, `tools/schemas/flow_v2.json`, `scripts/duo/**`, `tests/duo/**` |
| **W4 ledger** | `src/riskgate/ledger/**`, `src/riskgate/auth.py`, `tests/ledger/**` |
| **W5 ops** | `src/riskgate/ops/**`, `tests/ops/**` |
| **W6 cicd** | `.gitlab-ci.yml`, `ci/**`, `scripts/ci/**`, `src/riskgate/pipeline_gen.py`, `Dockerfile`, `.dockerignore`, `tools/schemas/gitlab-ci.json`, `scripts/validate_ci.py`, `tests/ci/**` |
| **W7 infra** | `infra/**`, `scripts/gcp/**` |
| **W8 docs** | `README.md`, `LICENSE`, `CHANGELOG.md`, `SECURITY.md`, `THIRD_PARTY_NOTICES.md`, `docs/{ARCHITECTURE,DEMO_SCRIPT,COMPARISON,STAGES,SETUP_TR,SETUP}.md`, `.gitlab/issue_templates/**`, `.gitlab/merge_request_templates/**`, `.gitlab/CODEOWNERS` |
| orchestrator (already exists) | `pyproject.toml`, `.gitignore`, `src/riskgate/__init__.py`, `tests/conftest.py`, `docs/SPEC.md`, `docs/research/**`, `docs/hackathon/**`, `docs/assets/**` |

If you need a new dependency, do **not** edit `pyproject.toml`. Put it in your summary under "DEPENDENCIES NEEDED". The orchestrator adds it. The currently declared deps are listed in `pyproject.toml`; read that file first.

Python ≥ 3.11 (CI and Docker use 3.12). Style: type hints, small pure functions, `from __future__ import annotations`, no print debugging. ruff defaults are in pyproject. Tests use pytest. HTTP is mocked with `respx`, and `httpx` is the only HTTP client. Never call real networks in tests.

---

## 2. Shared vocabulary

### 2.1 Autonomy levels (ordered)
`hands-off` (0) < `supervised` (1) < `assisted` (2). There is also `blocked`, used only by the flow when a human rejects a plan; it is never produced by scoring. Ordering helpers live in `riskgate.policy`: `AUTONOMY_ORDER = ["hands-off", "supervised", "assisted"]`, `escalate(level, steps=1)`, `max_level(*levels)`.

### 2.2 Labels
- `riskgate`: tracking label. Issues with it are handled by the delivery flow, and every RiskGate MR has it.
- Scoped decision labels, set by the CI gate on the MR: `riskgate::hands-off`, `riskgate::supervised`, `riskgate::assisted`, `riskgate::blocked`.
- `riskgate-revert`: on revert MRs opened by the incident flow.
- `riskgate-incident`: on incident issues.

### 2.3 Note markers (first line of the note body, exactly)
- Gate report on MR: `<!-- riskgate:report v1 -->`. The note is upserted: if a note starting with the marker exists, it is edited.
- Semantic review on MR: `<!-- riskgate:semantic v1 -->` (one new note per review). It contains a fenced block with the info string `json riskgate-semantic`.
- Flow handoff on issue: `<!-- riskgate:handoff v1 -->`
- Final summary on issue: `<!-- riskgate:summary v1 -->`
- Incident evidence on incident issue: `<!-- riskgate:incident v1 -->`

Fenced JSON block format (parsers must accept CRLF and surrounding whitespace):
````
```json riskgate
{ ... }
```
````

### 2.4 Areas
`riskgate.areas.area_of(path: str) -> str` returns the directory part of a POSIX path, truncated to its first 3 segments. Root-level files map to `"."`.
Examples: `src/riskgate/ledger/app.py` → `src/riskgate/ledger`; `src/riskgate/cli.py` → `src/riskgate`; `README.md` → `.`; `infra/terraform/main.tf` → `infra/terraform`; `a/b/c/d/e.py` → `a/b/c`.
`areas_of(paths) -> list[str]` returns sorted unique areas.

### 2.5 Environment variables

| Var | Where | Meaning |
|---|---|---|
| `RISKGATE_GITLAB_TOKEN` | CI (masked) | The entrant's PAT (`api` scope). It is used for MR notes, labels, auto-merge, issue notes, incidents and the Flows API. If unset, every write step is skipped with a warning and the computation still runs. |
| `RISKGATE_ID_TOKEN` | CI jobs and flow jobs (`id_tokens`, `aud: riskgate`) | GitLab OIDC JWT. Presented as `Authorization: Bearer` to the Ledger and the ops MCP server. |
| `RISKGATE_LEDGER_URL` | env, else `.riskgate/config.yml urls.ledger_production` | Ledger base URL |
| `RISKGATE_OPS_URL` | env, else config `urls.ops` | MCP server base URL (the MCP endpoint is `<url>/mcp`) |
| `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` | CI var | AI Catalog consumer id of the enabled incident flow, for the Flows REST API |
| `RISKGATE_CHAOS_CANARY_FAULT_RATE` | CI var (demo only) | If set (0..1), the production canary revision is deployed with `RISKGATE_FAULT_RATE=<value>` |
| `RISKGATE_DRY_RUN` | any | `1` means no GCP calls and no GitLab writes; print intended actions |
| `RISKGATE_FAULT_RATE` | Ledger runtime | Fraction of `/api/*` requests that return HTTP 500 (demo fault injection) |
| `RISKGATE_ENV` | Ledger runtime | `local` / `staging` / `production` |
| `RISKGATE_VERSION` | Ledger runtime | Release tag deployed |
| `RISKGATE_STORE` | Ledger runtime | `memory` / `sqlite:///path.db` / `firestore` (default `memory` when local, `firestore` on Cloud Run when `K_SERVICE` is set) |
| `RISKGATE_LEDGER_TOKENS` | Ledger runtime | Comma-separated static write tokens (fallback auth) |
| `RISKGATE_OIDC_AUDIENCE` | Ledger and MCP runtime | default `riskgate` |
| `RISKGATE_ALLOWED_PROJECT_IDS` | Ledger and MCP runtime | Comma-separated GitLab project ids whose ID tokens are accepted |
| `RISKGATE_OPS_KEYS` | MCP runtime | `name:scope:secret` entries, comma-separated. Scope is `reader` or `operator`. Static keys for IDE users. |
| `RISKGATE_GCP_PROJECT`, `RISKGATE_GCP_REGION` | ops, Ledger | Default from config |
| standard GitLab | CI | `CI_API_V4_URL`, `CI_SERVER_URL`, `CI_PROJECT_ID`, `CI_PROJECT_PATH`, `CI_PROJECT_URL`, `CI_MERGE_REQUEST_IID`, `CI_MERGE_REQUEST_DIFF_BASE_SHA`, `CI_COMMIT_SHA`, `CI_PIPELINE_ID`, `CI_PIPELINE_URL`, `CI_JOB_TOKEN`, `CI_DEFAULT_BRANCH` |
| flow jobs | Duo workload | `GITLAB_TOKEN` (send as `Authorization: Bearer`), `GITLAB_BASE_URL`, `CI_PROJECT_ID` or `DUO_WORKFLOW_PROJECT_ID`, `DUO_WORKFLOW_GOAL`. There is **no** `CI_API_V4_URL` and there are **no** custom CI variables. |

---

## 3. Config files (W1 writes them)

### 3.1 `.riskgate/config.yml` (non-secret, config as code)
```yaml
version: 1
gitlab:
  url: https://gitlab.com
  project_path: ""            # e.g. gitlab-ai-hackathon/transcend-october-2026/12345/showcase (filled at setup)
gcp:
  enabled: false
  project_id: ""
  project_number: ""
  region: us-central1
  artifact_repo: riskgate     # Artifact Registry docker repo name
  wif_provider: ""            # projects/<NUM>/locations/global/workloadIdentityPools/<POOL>/providers/<PROV>
  deployer_service_account: ""
services:
  staging: riskgate-ledger-staging
  production: riskgate-ledger
  ops: riskgate-ops
urls:
  ledger_staging: ""
  ledger_production: ""
  ops: ""
oidc:
  audience: riskgate
```
`riskgate.config.load_config(path=".riskgate/config.yml") -> Config`: a frozen dataclass tree with attribute access. It applies env overrides: `RISKGATE_GCP_PROJECT`→gcp.project_id, `RISKGATE_GCP_REGION`→gcp.region, `RISKGATE_LEDGER_URL`→urls.ledger_production, `RISKGATE_OPS_URL`→urls.ops. A missing file gives defaults. `Config.export_env() -> dict[str, str]` returns the `RISKGATE_*` vars above plus `RISKGATE_GCP_ENABLED`, `RISKGATE_GCP_PROJECT_NUMBER`, `RISKGATE_AR_REPO`, `RISKGATE_WIF_PROVIDER`, `RISKGATE_DEPLOYER_SA`, `RISKGATE_SERVICE_STAGING`, `RISKGATE_SERVICE_PRODUCTION`, `RISKGATE_SERVICE_OPS`, `RISKGATE_LEDGER_STAGING_URL`.

### 3.2 `.riskgate/policy.yml`
```yaml
version: 1
thresholds:
  hands_off_below: 0.30
  assisted_at_or_above: 0.70
bias: -2.4
weights:
  diff_size: 1.2            # log1p(lines added+removed) / log1p(800), clipped to [0,1]
  files_changed: 0.6        # files / 25, clipped
  sensitive_paths: 2.0      # 0 if none; else max(0.5, share of changed files matching sensitive_paths)
  dependency_changes: 0.8   # 1 if any dependency manifest changed
  new_dependencies: 1.0     # new SBOM components vs main baseline / 5, clipped
  vulnerabilities: 3.0      # sum over findings of severity weight, clipped to 1
  missing_tests: 0.8        # 1 if src/**/*.py changed and no tests/** changed
  tests_weakened: 2.0       # 0..1 heuristic, see 4.2
  coverage_drop: 1.0        # (baseline_pct - current_pct) / 5, clipped
  fix_attempts: 0.6         # attempts / 3, clipped
  area_failure_rate: 1.5    # max posterior failure rate of touched areas / 0.5, clipped
  semantic_risk: 2.5        # LLM review score 0..1; missing -> 0.5 and recorded in missing_inputs
severity_weights: { critical: 1.0, high: 0.6, medium: 0.25, low: 0.05, info: 0.0, unknown: 0.1 }
disagreement:
  threshold: 0.45           # |semantic_score - hard_score| >= threshold -> escalate one level
sensitive_paths:
  - "infra/**"
  - "Dockerfile"
  - ".gitlab-ci.yml"
  - "ci/**"
  - ".gitlab/**"
  - ".riskgate/**"
  - "flows/**"
  - "agents/**"
  - "src/riskgate/scoring.py"
  - "src/riskgate/policy.py"
  - "src/riskgate/auth.py"
  - "**/migrations/**"
dependency_manifests: ["pyproject.toml", "uv.lock", "requirements*.txt", "package.json", "package-lock.json"]
test_paths: ["tests/**", "**/test_*.py", "**/*_test.py"]
code_paths: ["src/**/*.py"]
license_denylist: ["GPL-2.0", "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0", "GPL-3.0-only", "GPL-3.0-or-later", "AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0-or-later", "SSPL-1.0"]
hard_rules:
  - name: secret-detected
    when: { secrets_found: true }
    autonomy: assisted
    reason: "Secret Detection reported a possible leaked credential."
  - name: critical-vulnerability
    when: { min_severity: critical }
    autonomy: assisted
    reason: "A critical vulnerability is reported on this change."
  - name: license-violation
    when: { license_violation: true }
    autonomy: assisted
    reason: "A new dependency has a license on the deny list."
  - name: self-modification
    when: { paths_match: [".riskgate/**", ".gitlab-ci.yml", "ci/**", ".gitlab/duo/**", "flows/**", "agents/**", "src/riskgate/scoring.py", "src/riskgate/policy.py", "src/riskgate/auth.py"] }
    autonomy: assisted
    reason: "The change edits RiskGate's own guardrails; agents may not relax their own gate."
  - name: infrastructure
    when: { paths_match: ["infra/**", "Dockerfile"] }
    min_autonomy: supervised
    reason: "Infrastructure changes get a human before production."
  - name: tests-weakened
    when: { feature_at_least: { feature: tests_weakened, value: 0.5 } }
    min_autonomy: supervised
    reason: "Tests were removed or skipped."
  - name: high-vulnerability
    when: { min_severity: high }
    min_autonomy: supervised
    reason: "A high-severity vulnerability is reported."
  - name: verified-revert
    when: { is_verified_revert: true }
    autonomy: hands-off
    reason: "Verified revert of a change that failed in production."
  - name: docs-only
    when: { only_paths_match: ["docs/**", "**/*.md"] }
    autonomy: hands-off
    reason: "Documentation-only change."
rollout:
  canary_percent: { low_risk: 50, high_risk: 5 }      # interpolate linearly on score in [0,1], round to the nearest 5, clamp to [5, 50]
  bake_minutes: { low_risk: 3, high_risk: 15 }        # interpolate, round to int
  max_error_ratio: { low_risk: 0.05, high_risk: 0.01 } # interpolate, round to 4 decimals
  max_p95_ms: 1200
  min_requests: 30
  synthetic_rps: 2
flow:
  max_fix_attempts: 2
  max_pipeline_wait_minutes: 45
  plan_approval_on_risk: ["high"]     # planner-predicted risk values that need a human plan approval
calibration:
  min_decisions: 10
  max_handsoff_failure_rate: 0.10     # above this, propose lowering hands_off_below by 0.05
  raise_step: 0.02                    # with zero hands-off failures over min_decisions, propose raising by this much (max 0.40)
slo:
  smoke_paths: ["/health", "/version", "/api/stats"]
```

**Rule precedence (W1 implements it exactly):**
1. `level = band(score)`.
2. If a semantic score and a hard score both exist and `|semantic - hard| >= disagreement.threshold`, then `level = escalate(level)` and the rule `disagreement` is recorded.
3. For each fired `min_autonomy` rule: `level = max(level, min_autonomy)`.
4. If any `autonomy` (exact) rule fired: `level = max(exact levels of fired rules)`. This overrides steps 1–3.

Supported `when` keys (all given keys must hold, so they combine with AND):
- `secrets_found: true`
- `min_severity: <sev>`: any finding at or above that severity
- `paths_match: [globs]`: any changed file matches
- `only_paths_match: [globs]`: there is at least one changed file and all of them match
- `feature_at_least: {feature, value}`: the normalized feature value is ≥ value
- `license_violation: true`
- `is_verified_revert: true`
- `semantic_missing: true`

Globs use `fnmatch` semantics on POSIX paths, extended so that `**` matches across directories. Implement `riskgate.policy.glob_match(path, pattern) -> bool`. `**/x` also matches root-level `x`; `dir/**` matches everything under `dir`.

---

## 4. Engine API (W1)

```python
# riskgate/policy.py
AUTONOMY_ORDER: list[str]
def escalate(level: str, steps: int = 1) -> str
def max_level(*levels: str) -> str
def glob_match(path: str, pattern: str) -> bool
@dataclass(frozen=True) class Policy: raw: dict; version: int; sha256: str; ...typed accessors...
def load_policy(path: str = ".riskgate/policy.yml") -> Policy   # validates; raises PolicyError(ValueError) with a clear message

# riskgate/diffutil.py
@dataclass class FileChange: path: str; old_path: str | None; status: Literal["added","modified","deleted","renamed"]; added: list[str]; removed: list[str]
def parse_unified_diff(text: str) -> list[FileChange]
def git_diff(base: str, head: str = "HEAD", cwd: str = ".") -> str     # subprocess git diff --no-color -M base...head  (three dots)

# riskgate/supplychain.py
@dataclass class Component: name: str; version: str; purl: str | None; licenses: list[str]
def load_sbom(path) -> list[Component]          # CycloneDX JSON 1.4-1.6 (components[].licenses[].license.id|name or .expression)
@dataclass class SbomDiff: added: list[Component]; removed: list[Component]; changed: list[tuple[Component, Component]]
def diff_sbom(current, baseline) -> SbomDiff
def license_violations(components, denylist) -> list[tuple[Component, str]]

# riskgate/semantic.py
@dataclass class SemanticVerdict: score: float; level: str; summary: str; concerns: list[dict]; release_note: str; change_type: str; sha: str | None; mr_iid: int | None
def validate_verdict(obj: dict) -> SemanticVerdict          # clamps score to [0,1]; level is derived from score if missing (<0.3 low, <0.7 medium, else high); raises ValueError if unusable
def parse_semantic_note(body: str) -> SemanticVerdict | None   # finds ```json riskgate-semantic block
def render_semantic_note(v: SemanticVerdict) -> str            # marker + human summary + fenced block

# riskgate/features.py
@dataclass class FeatureInputs:
    changes: list[FileChange]
    reports: dict[str, dict]            # filename -> parsed GitLab security report JSON
    coverage_pct: float | None; baseline_coverage_pct: float | None
    sbom: list[Component] | None; baseline_sbom: list[Component] | None
    fix_attempts: int = 0
    area_trust: dict[str, dict] | None = None   # area -> {"successes": int, "failures": int, "failure_rate": float}
    verified_revert: bool = False
@dataclass class Features:
    raw: dict[str, float | int | None]        # unnormalized values
    values: dict[str, float]                  # normalized 0..1 for every weight key except semantic_risk
    changed_files: list[str]
    areas: list[str]
    findings: list[dict]                      # {"report": file, "severity": "critical", "name": str, "location": str}
    secrets_found: bool
    max_severity: str | None
    license_violations: list[dict]            # {"component": name, "version": v, "license": id}
    verified_revert: bool
    missing_inputs: list[str]
def load_security_reports(dir: str) -> dict[str, dict]   # gl-*-report.json and reports/*.json in GitLab security schema; ignores others
def coverage_from_cobertura(path) -> float | None          # root line-rate * 100
def tests_weakened_score(changes, policy) -> float
def compute_features(inputs: FeatureInputs, policy: Policy) -> Features
def to_json(f: Features) -> dict ; def from_json(d: dict) -> Features
```
`tests_weakened_score` is the max of the following, clipped to 1: deleted test file → 1.0; each removed line in a test file that contains `def test_` → +0.4; each removed `assert` line in test files → +0.1; each added line containing `pytest.mark.skip`, `pytest.skip(` or `@unittest.skip` → +0.5; each added `xfail` → +0.3.

```python
# riskgate/scoring.py
@dataclass class Contribution: feature: str; raw: object; value: float; weight: float; contribution: float
@dataclass class FiredRule: name: str; effect: str; reason: str      # effect like "autonomy=assisted" | "min_autonomy=supervised" | "escalate+1"
@dataclass class Decision:
    score: float; hard_score: float; semantic_score: float | None
    autonomy: str; band_autonomy: str
    contributions: list[Contribution]; fired_rules: list[FiredRule]
    top_drivers: list[str]; missing_inputs: list[str]; areas: list[str]
    rollout: dict; policy_version: int; policy_sha256: str
    context: dict = field(default_factory=dict)
    def to_dict(self) -> dict      # exact JSON shape in 4.1
    @staticmethod def from_dict(d) -> "Decision"
def sigmoid(z: float) -> float
def decide(features: Features, policy: Policy, semantic: SemanticVerdict | None, context: dict | None = None) -> Decision
```
- `hard_score = sigmoid(bias + Σ contributions excluding semantic_risk)`.
- `score = sigmoid(bias + Σ all contributions)`, where a missing semantic counts as 0.5 and `"semantic"` is added to `missing_inputs`.
- `top_drivers` is the 3 feature names with the largest contribution > 0.
- Round scores to 3 decimals.
- `rollout = riskgate.rollout.rollout_for(score, autonomy, policy)`.

```python
# riskgate/rollout.py
def interpolate(lo: float, hi: float, score: float) -> float
def rollout_for(score: float, autonomy: str, policy: Policy) -> dict
# -> {"canary_percent": int, "bake_minutes": int, "max_error_ratio": float, "max_p95_ms": int,
#     "min_requests": int, "synthetic_rps": float, "promotion": "auto"|"manual"|"manual_all"}
# promotion: hands-off -> auto, supervised -> manual, assisted -> manual_all
```

### 4.1 Decision JSON (`Decision.to_dict()`, schema id `riskgate.decision/v1`)
```json
{
  "schema": "riskgate.decision/v1",
  "score": 0.231, "hard_score": 0.18, "semantic_score": 0.3,
  "autonomy": "hands-off", "band_autonomy": "hands-off",
  "contributions": [{"feature": "diff_size", "raw": 120, "value": 0.716, "weight": 1.2, "contribution": 0.859}],
  "fired_rules": [{"name": "docs-only", "effect": "autonomy=hands-off", "reason": "..."}],
  "top_drivers": ["diff_size", "semantic_risk"],
  "missing_inputs": [],
  "areas": ["src/riskgate/ledger"],
  "findings_summary": {"critical": 0, "high": 0, "medium": 1, "low": 0, "secrets": 0},
  "supply_chain": {"new_components": ["httpx-sse 0.4.0"], "license_violations": []},
  "rollout": {"canary_percent": 40, "bake_minutes": 6, "max_error_ratio": 0.04, "max_p95_ms": 1200, "min_requests": 30, "synthetic_rps": 2, "promotion": "auto"},
  "policy": {"version": 1, "sha256": "..."},
  "context": {"project_id": "123", "mr_iid": 12, "issue_iid": 7, "sha": "abc", "pipeline_id": "999", "pipeline_url": "...", "mr_url": "...", "issue_url": "...", "created_at": "2026-10-10T12:00:00Z"}
}
```

### 4.2 Report (`riskgate/report.py`)
- `to_markdown(decision: Decision) -> str` produces the MR note. The first line is the marker. Then the headline `### RiskGate · score 0.231 → **HANDS-OFF**`, followed by:
  - a one-line explanation of what happens next for that autonomy level
  - the rollout plan line (canary %, bake, error budget)
  - a contributions table sorted by contribution (desc)
  - fired rules, findings summary, supply chain, missing inputs
  - the fenced `json riskgate` block with `to_dict()`

  Keep it under 20 KB.
- `to_dotenv(decision) -> str` emits `RISKGATE_SCORE`, `RISKGATE_AUTONOMY`, `RISKGATE_CANARY_PERCENT`, `RISKGATE_BAKE_MINUTES`, `RISKGATE_MAX_ERROR_RATIO`, `RISKGATE_PROMOTION`, one per line, with no quotes.
- `parse_report_note(body: str) -> Decision | None`
- `summary_markdown(decision, outcome: str, links: dict) -> str`: the issue summary. The first line is the `riskgate:summary` marker. It lists the 9 stages with a ✓ and evidence link for each stage that has one.

### 4.3 Calibration (`riskgate/calibrate.py`)
`propose(decisions: list[dict], policy: Policy) -> tuple[dict | None, str]` returns the new policy dict (or `None` for no change) and a markdown rationale. The rules are in `policy.calibration`; only `thresholds.hands_off_below` is ever changed. A decision counts as a hands-off failure if its autonomy is hands-off and its outcome is `rolled_back`. Only decisions whose outcome is in {`promoted`, `rolled_back`} count. `dump_policy(raw: dict) -> str` dumps YAML preserving key order.

---

## 5. GitLab client and CLI (W2)

```python
# riskgate/gitlab.py
class GitLabError(RuntimeError): status: int; body: str
class GitLabClient:
    def __init__(self, base_url: str, token: str | None, token_kind: Literal["private", "bearer", "job"] = "private",
                 timeout: float = 20.0, transport: httpx.BaseTransport | None = None, dry_run: bool = False)
    # base_url like "https://gitlab.com" (no /api/v4). Headers: private -> PRIVATE-TOKEN, bearer -> Authorization: Bearer, job -> JOB-TOKEN
    @classmethod def from_ci_env(cls, prefer: Literal["pat", "job"] = "pat") -> "GitLabClient"   # RISKGATE_GITLAB_TOKEN (private) else CI_JOB_TOKEN (job); base from CI_SERVER_URL
    @classmethod def from_flow_env(cls) -> "GitLabClient"          # GITLAB_TOKEN bearer, base GITLAB_BASE_URL (default https://gitlab.com)
    @property def can_write(self) -> bool                           # False for job tokens or no token or dry_run
    # projects are ids or paths (paths are URL-encoded internally)
    def get_mr(self, project, iid) -> dict
    def list_mr_notes(self, project, iid, sort="desc") -> list[dict]      # paginates (per_page=100, up to 5 pages)
    def create_mr_note(self, project, iid, body) -> dict
    def update_mr_note(self, project, iid, note_id, body) -> dict
    def upsert_mr_note(self, project, iid, marker, body) -> dict           # edit the first note whose body starts with marker, else create
    def update_mr_labels(self, project, iid, add=(), remove=()) -> dict    # PUT add_labels/remove_labels
    def set_auto_merge(self, project, iid, sha) -> dict                    # PUT /merge auto_merge=true sha=...
    def get_mr_changes(self, project, iid) -> list[dict]                   # GET /merge_requests/:iid/diffs (paginated)
    def list_mrs(self, project, **params) -> list[dict]
    def mrs_for_commit(self, project, sha) -> list[dict]                   # GET /repository/commits/:sha/merge_requests
    def create_mr(self, project, source_branch, target_branch, title, description, labels=()) -> dict
    def list_mr_pipelines(self, project, iid) -> list[dict]
    def get_issue(self, project, iid) -> dict
    def create_issue(self, project, title, description, labels=(), issue_type="issue") -> dict
    def create_issue_note(self, project, iid, body) -> dict
    def upsert_issue_note(self, project, iid, marker, body) -> dict
    def list_issue_notes(self, project, iid) -> list[dict]
    def update_issue_labels(self, project, iid, add=(), remove=()) -> dict
    def list_tags(self, project, search=None) -> list[dict]
    def get_file(self, project, path, ref) -> str | None                   # raw; None on 404
    def create_branch(self, project, branch, ref) -> dict
    def create_commit(self, project, branch, message, actions, start_branch=None) -> dict
    def get_commit(self, project, sha) -> dict
    def download_artifact(self, project, ref, job, path) -> bytes | None   # GET /jobs/artifacts/:ref/raw/:path?job=; None on 404
    def start_flow(self, project_id, consumer_id, goal: str, additional_context: list | None = None) -> dict  # POST /api/v4/ai/duo_workflows/workflows start_workflow=true
    def graphql(self, query, variables=None) -> dict
```
In `dry_run` mode, write methods log and return `{"dry_run": True}`.

```python
# riskgate/ledger_client.py
class LedgerClient:
    def __init__(self, base_url: str | None, token: str | None, timeout=10.0, transport=None)
    @classmethod def from_env(cls, config) -> "LedgerClient"   # url RISKGATE_LEDGER_URL|config; token RISKGATE_ID_TOKEN
    @property def enabled(self) -> bool
    def record_decision(self, decision: dict) -> dict | None
    def update_outcome(self, mr_iid: int, outcome: str, detail: str = "", links: dict | None = None, release: str | None = None) -> dict | None
    def get_decision(self, mr_iid: int) -> dict | None
    def list_decisions(self, limit=200) -> list[dict]
    def area_trust(self, paths: list[str]) -> dict | None
```
Every LedgerClient method is best-effort: on network or HTTP errors it logs a warning and returns `None` or `[]`, and never raises.

### 5.1 `riskgate` CLI (argparse, `riskgate.cli:main(argv=None) -> int`)
Global flags: `--policy` (default `.riskgate/policy.yml`), `--config` (default `.riskgate/config.yml`), `--dry-run`, `-v`.
Logs go to stderr. Machine output goes to files or stdout as documented.

| Command | Behavior |
|---|---|
| `features --base SHA [--head HEAD] [--diff-file F] [--reports-dir .] [--coverage coverage.xml] [--baseline-coverage F] [--sbom F] [--baseline-sbom F] [--fix-attempts N] --out features.json` | Computes hard features locally. |
| `score --features features.json [--semantic semantic.json] [--trust trust.json] [--context ctx.json] --out-dir riskgate-out` | Writes `decision.json`, `report.md`, `riskgate.env`, `rollout.json`. |
| `gate [--reports-dir .] [--coverage coverage.xml] [--sbom gl-sbom-image.cdx.json] [--semantic-wait 300] [--out-dir riskgate-out] [--no-publish] [--no-enforce] [--no-ledger]` | The full MR gate in CI. Steps: (1) diff `git diff $CI_MERGE_REQUEST_DIFF_BASE_SHA...$CI_COMMIT_SHA`. (2) Baselines from `main`: `download_artifact(ref=main, job="test", path="coverage.xml")` and `(job="sbom:image", path="gl-sbom-image.cdx.json")`, best-effort with the job token. (3) Fix attempts: count MR commits whose message contains the trailer `RiskGate-Fix-Attempt:`. (4) Verified revert check (5.2). (5) Area trust from the Ledger. (6) Semantic verdict: poll MR notes every 15 s up to `--semantic-wait` for a semantic note whose `sha` equals `CI_COMMIT_SHA`; else use the newest semantic note; else none. (7) Decide. (8) Write outputs. (9) Publish: upsert the report note, set label `riskgate::<autonomy>`, remove the other scoped labels. (10) Enforce: hands-off or supervised → `set_auto_merge(sha=CI_COMMIT_SHA)`; assisted → post (once) a note asking for human review and do not auto-merge. (11) Ledger `record_decision`. Steps 9–11 are skipped when the client cannot write. Exits 0 unless the computation itself fails. |
| `rollout-plan [--sha $CI_COMMIT_SHA] --out child-pipeline.yml [--env-out rollout.env]` | For the main pipeline. Find the merged MR via `mrs_for_commit`. Get the decision from the Ledger, else from the report note, else from the label (autonomy only, with default rollout params from the policy at score 0.5). No MR found means autonomy `supervised`. Then call `riskgate.pipeline_gen.render_child_pipeline(plan)` and write the YAML. `plan` is a dict: `{"autonomy", "rollout": {...}, "mr_iid", "issue_iid", "score", "image": os.environ["RISKGATE_IMAGE"] or "", "gcp_enabled": bool, "chaos_fault_rate": float or None, "version": os.environ.get("RISKGATE_VERSION", "")}`. |
| `release-prep --out-dir release` | Find the latest `vX.Y.Z` tag via the API. Bump the version: the semantic `change_type` comes from the merged MR's semantic note (`feature` → minor; `breaking` in the MR title → major; else patch); `v0.1.0` if there are no tags. Writes `release/release.env` (`RISKGATE_VERSION=1.2.0`, `RISKGATE_TAG=v1.2.0`) and `release/notes.md` (MR title and link, release note, risk decision line, image digest from env `RISKGATE_IMAGE_DIGEST` if set). |
| `summarize --outcome {promoted,rolled_back,awaiting_promotion,awaiting_review,deployed_staging} [--sha SHA] [--mr IID] [--env-url URL] [--release TAG]` | Finds the MR (by `--mr` or the commit) and the originating issue (first `#N` in "Closes #N" or "Fixes #N" in the MR description). Upserts the summary note on the issue. Ledger `update_outcome`. |
| `ledger-outcome --mr IID --outcome X [--detail TEXT]` | Updates the Ledger outcome. |
| `incident --mr IID --revision REV --reason TEXT [--analysis analysis.json] [--start-flow]` | Creates an issue with `issue_type=incident`, labels `riskgate-incident,riskgate`, and an evidence note. Updates the Ledger outcome to `rolled_back`. With `--start-flow` and `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` set, it calls `start_flow` with the goal = JSON `{"kind":"riskgate-incident","incident_iid":N,"mr_iid":M,"revision":"...","environment":"production","reason":"..."}`. Prints the incident iid. |
| `calibrate [--out-dir calibration] [--open-mr]` | Reads Ledger decisions and calls `calibrate.propose`. Writes `proposed-policy.yml` and `rationale.md`. With `--open-mr` (a PAT is required): creates branch `riskgate/calibration-<date>`, commits `.riskgate/policy.yml`, and opens an MR labelled `riskgate` with the rationale. The self-modification rule then forces that MR to assisted. |
| `config export` / `config get KEY` | Prints `export K=V` lines for `Config.export_env()` / prints one dotted value. |
| `explain --decision decision.json` | Prints the markdown report. |

### 5.2 Verified revert (`riskgate.cli` helper `verify_revert(client, project, mr) -> tuple[bool, str]`)
True only if **all** of these hold:
1. The MR description contains `RiskGate-Revert-Of: !<N>`.
2. MR `!N` is merged, and its `merge_commit_sha` (or `squash_commit_sha`) is known.
3. The Ledger outcome for `!N` is `rolled_back`. If the Ledger is unavailable, look instead for an issue labelled `riskgate-incident` whose description mentions `!N`.
4. The set of files changed by this MR equals the set changed by `!N`.
5. For every file, this MR's version equals that file's content at the parent of `!N`'s merge commit (`get_file(path, ref=<merge_sha>~1)`); a file absent there must be deleted here. Compare by raw content.

---

## 6. Duo flows and flowctl (W3)

### 6.1 Files
- `flows/riskgate-delivery.yml` and `flows/riskgate-incident.yml` use the participant-template wrapper: `name`, `description`, `public: true`, `definition: {<flow registry v1>}`. Check the exact wrapper in `duo-platform-config.md` (catalog-sync section) and `hackathon-intel.md` (participant template).
- `agents/riskgate-explainer.yml` is a custom agent for Agentic Chat that explains a decision for an MR (`name`, `description`, `public`, `system_prompt`, `tools`), using exact tool names.
- `.gitlab/duo/agent-config.yml`:
  - `setup_script` installs the package (`python3 -m pip install --quiet .` or similar; the default flow image has Python 3.12)
  - `network_policy.allowed_domains` includes `*.run.app`, `pypi.org`, `files.pythonhosted.org`
  - `id_tokens: { RISKGATE_ID_TOKEN: { aud: riskgate } }`
  - Use exact keys from research.
- `.gitlab/duo/mcp.json.example` is the IDE / Duo CLI config for the `riskgate-ops` MCP server (http, url placeholder, `Authorization` header placeholder).
- `.gitlab/duo/mr-review-instructions.yaml` holds Duo Code Review custom instructions (format in research).
- `tools/schemas/flow_v2.json` is vendored from `https://gitlab.com/gitlab-org/gitlab/-/raw/master/app/validators/json_schemas/ai_catalog/flow_v2.json`. Download the real file; if a `$ref` points to sibling schemas, vendor those too.
- `scripts/duo/validate_flows.py` validates each flow's `definition` against the schema (jsonschema) plus RiskGate lint rules: size ≤ 40 KiB; every component has exactly one outgoing router; every conditional router has `"default_route"`; every Jinja `{{var}}` in a prompt is provided by an input alias of each component using that prompt, and every non-optional input is used; DeterministicStep aliases are valid parameter names for known tools (at least `run_command`: `command`/`timeout`; `create_file_with_contents`: `file_path`/`contents`; `update_merge_request`, `create_merge_request_note`, `create_issue_note`); every tool name is in an allowlist copied from research §6.2; HumanInput has both ui_log_events. Exit non-zero on problems. Also `scripts/duo/export_flow.py <file>` prints the bare definition YAML for pasting into the GitLab UI.

### 6.2 Delivery flow (trigger: Work item created; also Mention on an issue)
Run directory `.riskgate/run/` (gitignored). Graph:
```
reset_run (run_command: rm -rf .riskgate/run && mkdir -p .riskgate/run && printf ready)
 -> save_goal (DeterministicStep create_file_with_contents: file_path .riskgate/run/goal.txt, contents context:goal)
 -> save_resource (create_file_with_contents: .riskgate/run/resource_url.txt, contents context:inputs.agent_platform_resource_context.resource_web_url)
 -> init (run_command: riskgate-flow init)                 routes: go -> planner ; skip -> end ; default -> end
 -> planner (Agent)                                        writes .riskgate/run/plan.json, posts the plan note on the issue
 -> plan_gate (run_command: riskgate-flow plan-gate)       routes: proceed -> developer ; approve -> plan_approval ; default -> plan_approval
 -> plan_approval (HumanInput approval, sends_response_to planner)  approve -> developer ; modify -> planner ; reject -> reject_plan ; default -> reject_plan
 -> developer (Agent)                                      implements, branch + create_commit + create_merge_request, writes .riskgate/run/mr.json
 -> find_mr (run_command: riskgate-flow find-mr)           found -> semantic_review ; default -> escalate
 -> semantic_review (Agent)                                writes .riskgate/run/semantic.json (schema in 6.4)
 -> post_semantic (run_command: riskgate-flow post-semantic)  any -> wait_pipeline   (route keys posted|skipped, default wait_pipeline)
 -> wait_pipeline (run_command: riskgate-flow wait-pipeline)  passed -> handoff ; failed -> fix_budget ; running|none -> wait_pipeline ; timeout|canceled -> escalate ; default -> escalate
 -> fix_budget (run_command: riskgate-flow fix-attempt)    retry -> fixer ; exhausted -> escalate ; default -> escalate
 -> fixer (Agent)                                          reads failing jobs and logs, commits a fix with trailer "RiskGate-Fix-Attempt: <n>"
    -> semantic_review (loop)
 -> handoff (run_command: riskgate-flow handoff)           any -> end
 -> reject_plan (run_command: riskgate-flow escalate --reason rejected) -> end
 -> escalate (run_command: riskgate-flow escalate --reason auto) -> end
```
`flow.inputs` declares `agent_platform_resource_context` with only `resource_web_url` (string). If research shows that `work_item_web_url` is also always present, declare it too and save it.
Prompts must be compact (the whole YAML stays well under 40 KiB). Every agent prompt needs:
- explicit inputs (`project_id` etc.)
- explicit, narrow tool lists (≤ 8 tools per agent; exact names from research §6.2)
- a stopping condition
- a rule never to edit `.riskgate/`, `flows/`, `agents/`, `.gitlab/` or `.gitlab-ci.yml` unless the issue explicitly asks for it

The developer must:
- create the branch `riskgate/<issue_iid>-<slug>`
- commit with `create_commit` (all files, full contents)
- open the MR with `create_merge_request` (target `main`, labels `riskgate`, description containing `Closes #<issue_iid>` and a short plan)
- write `.riskgate/run/mr.json` `{"mr_iid": N, "source_branch": "..."}` with `create_file_with_contents`

The planner writes `.riskgate/run/plan.json` (6.4) and posts the plan as an issue note via `create_issue_note`.

### 6.3 Incident flow (trigger: Mention on an incident issue; also started by CI via the Flows REST API with a JSON goal)
```
reset_run -> save_goal -> incident_init (run_command: riskgate-flow incident-init)   ok -> investigator ; default -> end
 -> investigator (Agent): reads .riskgate/run/incident.json, the offending MR (get_merge_request, list_merge_request_diffs), recent job logs;
    posts a root-cause note on the incident issue (create_issue_note); writes .riskgate/run/remediation.json {"action": "revert"|"none", "reason": "..."}
 -> remediation_route (run_command: riskgate-flow remediation-route)   revert -> revert ; default -> close_out
 -> revert (run_command: riskgate-flow revert)                         any -> close_out
 -> close_out (run_command: riskgate-flow incident-close)              any -> end
```
No `flow.inputs`, because the REST API start may not send a resource context. Read everything from the goal file.

### 6.4 Run-dir JSON files
- `plan.json`: `{"issue_iid": int, "summary": str, "files": [str], "risk": "low"|"medium"|"high", "tests": [str], "acceptance": [str]}`
- `mr.json`: `{"mr_iid": int, "source_branch": str}`
- `semantic.json`: `{"score": 0..1, "level": "low"|"medium"|"high", "summary": str, "concerns": [{"area": str, "severity": "low"|"medium"|"high", "detail": str}], "release_note": str, "change_type": "feature"|"fix"|"refactor"|"docs"|"chore"|"security"}`
- `incident.json`: `{"incident_iid": int|null, "mr_iid": int|null, "revision": str|null, "environment": str, "reason": str, "health": {...}|null, "revisions": [...]|null}`
- `remediation.json`: `{"action": "revert"|"none", "reason": str}`
- `state.json`: flowctl's own counters (`fix_attempts`, `wait_started_at`, `issue_iid`, `mr_iid`)

### 6.5 `riskgate-flow` CLI (`riskgate.flowctl:main`)
Contract: each command writes **exactly one route token** to stdout with **no trailing newline** (`sys.stdout.write`). Details are appended to `.riskgate/run/log.txt` and stderr. The exit code is always 0. On an unexpected exception the command prints `error` (and the routers' `default_route` handles it). It uses `GitLabClient.from_flow_env()`; the project is `CI_PROJECT_ID` or `DUO_WORKFLOW_PROJECT_ID`.

| Command | Tokens | Behavior |
|---|---|---|
| `init` | `go` / `skip` | Parse the issue IID from `.riskgate/run/goal.txt` (formats: digits; `Context: {Issue IID: N}`; JSON with `issue_iid` or `iid`; URL `/-/issues/N` or `/-/work_items/N`) or from `resource_url.txt`. Fetch the issue. `go` if it has label `riskgate`, or the goal is a mention (contains `Input:`). Writes `state.json`. |
| `plan-gate` | `proceed` / `approve` | `approve` if plan.json is missing or invalid, or its risk is in `policy.flow.plan_approval_on_risk`, or any planned file matches a self-modification or infrastructure rule glob. |
| `find-mr` | `found` / `missing` | mr.json, else an open MR whose source branch starts with `riskgate/<issue_iid>-`, else an open MR with label `riskgate` whose description contains `#<issue_iid>`. |
| `post-semantic` | `posted` / `skipped` | Validate semantic.json via `riskgate.semantic.validate_verdict`, set `sha` = MR `sha`, post `render_semantic_note` as an MR note. Invalid → post a note "semantic review unavailable" and print `skipped`. |
| `wait-pipeline [--max-seconds 100]` | `passed` / `failed` / `running` / `none` / `canceled` / `timeout` | Poll the MR head pipeline (the newest in `list_mr_pipelines` whose `sha` equals the MR `sha`) every 10 s for up to `--max-seconds`. `timeout` once the total wait since `state.wait_started_at` exceeds `policy.flow.max_pipeline_wait_minutes`. |
| `fix-attempt` | `retry` / `exhausted` | Increment `state.fix_attempts`; compare with `policy.flow.max_fix_attempts`. |
| `handoff` | `hands-off` / `supervised` / `assisted` / `unknown` | Read the MR labels (and the report note). Upsert the handoff note on the issue saying what happens next. |
| `escalate --reason R` | `done` | Note on the issue (and the MR if known) explaining why a human is needed; add label `riskgate::assisted` to the MR if known (`riskgate::blocked` if the reason is `rejected`). |
| `incident-init` | `ok` / `no_context` | Parse the goal (JSON `kind=riskgate-incident`, or a mention with an Issue IID: fetch the incident issue and parse `!N` and `revision: X` from its description). Query the ops MCP server (`riskgate.ops.mcp_client.call_tool`) for `get_service_health` and `list_revisions` with `RISKGATE_ID_TOKEN`, best-effort. Write incident.json. |
| `remediation-route` | `revert` / `none` | From remediation.json. |
| `revert` | `opened` / `failed` | Create the deterministic revert MR via the API (no git): branch `riskgate/revert-<N>` from `main`; for each file changed by `!N` (`get_mr_changes`), restore its content at `<merge_sha>~1` (update), or delete it if absent there; set `create_commit` actions accordingly. Open an MR titled `Revert "<title>"` with description `RiskGate-Revert-Of: !N` plus `Relates to #<incident>`, labels `riskgate,riskgate-revert`. |
| `incident-close` | `done` | Post a summary note on the incident issue (and the original issue if known). |

### 6.6 Custom agent and MCP usage summary
- The custom agent `riskgate-explainer` is for Agentic Chat (humans ask "why was !12 supervised?").
- The MCP server `riskgate-ops` (W5) is used by: (a) the incident flow via `riskgate-flow incident-init` (MCP client in `run_command`, keyless with the GitLab ID token); (b) humans in VS Code/JetBrains Agentic Chat via `.gitlab/duo/mcp.json`; (c) the CI job `monitor:agent`, which runs the Duo CLI headless (`duo run --goal ...`) with a generated mcp.json for a post-deploy health review (W6).

---

## 7. Ledger (W4)

FastAPI app factory `riskgate.ledger.app:create_app(store=None, settings=None) -> FastAPI`; `main()` runs uvicorn on `0.0.0.0:$PORT` (default 8080).

Store (`riskgate.ledger.store`): a `Store` Protocol with `put_decision(rec: dict) -> dict`, `get_decision(mr_iid: int) -> dict | None`, `update_outcome(mr_iid, outcome, detail, links, release) -> dict | None`, `list_decisions(limit=200) -> list[dict]`.
- Implementations: `MemoryStore`, `SQLiteStore(path)` (stdlib sqlite3, JSON column), `FirestoreStore(project, collection)` (lazy import of `google.cloud.firestore`; collection `decisions_<env>`).
- `make_store(spec: str)` parses `RISKGATE_STORE`.

Record = Decision JSON (4.1) plus:
- `"id": "mr-<iid>"`
- `"outcome"`: `pending` | `merged` | `human_review` | `deployed_staging` | `awaiting_promotion` | `promoted` | `rolled_back` | `abandoned`
- `"outcome_detail"`, `"outcome_at"`, `"links": {}`, `"release"`, `"history": [{score, autonomy, sha, created_at}]`

Re-posting the same MR appends the previous summary to `history` and replaces the rest. It keeps `outcome` unless it was `pending`.

Routes:
- `GET /` is the HTML dashboard (Jinja2, inline CSS, inline SVG charts, no external JS, readable on phones, light and dark): KPI tiles (decisions, hands-off share, rollback rate, median minutes from decision to promotion), autonomy distribution, a calibration chart (predicted-score bins vs observed rollback rate), an area trust table, and a recent decisions table linking to the MR/issue/pipeline. The footer shows the env and version.
- `GET /decisions/{mr_iid}` is the HTML detail page (contributions bar chart in SVG, fired rules, rollout, outcome timeline).
- `GET /api/decisions?limit=`, `GET /api/decisions/{mr_iid}`
- `POST /api/decisions` (auth) → 201, `PATCH /api/decisions/{mr_iid}` (auth) with body `{"outcome", "detail"?, "links"?, "release"?}`
- `GET /api/trust?paths=a,b` → `{"areas": [{"area", "successes", "failures", "failure_rate"}], "max_failure_rate": float}`
  - The posterior failure rate is `(1 + failures) / (1 + failures + 9 + successes)` (Beta(1,9) prior).
  - A success is a decision touching the area whose outcome is `promoted`; a failure is one whose outcome is `rolled_back`.
  - Use `riskgate.areas.area_of` on the given paths.
- `GET /api/stats`, `GET /api/calibration` (5 bins over [0,1]: count, mean predicted, observed rollback rate)
- `GET /health` → `{"status":"ok"}` (never fault-injected), `GET /version` → `{"version", "env", "revision": K_REVISION}`
- Fault injection: when `RISKGATE_FAULT_RATE` > 0, `/api/*` GETs fail with 500 at that rate (seeded RNG per request id is fine). `/health` is unaffected.
- Feature flag: `riskgate.ledger.flags.FlagClient` polls GitLab Feature Flags (Unleash API: `GET {gitlab}/api/v4/feature_flags/unleash/{project_id}/client/features` with headers `UNLEASH-INSTANCEID`, `UNLEASH-APPNAME` = env) every 60 s when `RISKGATE_UNLEASH_INSTANCE_ID` and `RISKGATE_GITLAB_PROJECT_ID` are set. It supports the `default`, `gradualRolloutUserId` and `flexibleRollout` strategies, with simple percentage logic. Flag `calibration-panel` shows or hides the calibration chart; the default when unknown is shown.

Auth (`riskgate.auth`):
- `verify_bearer(token, *, audience, allowed_project_ids, static_tokens) -> Principal | None`
- `Principal(kind: "gitlab_oidc"|"static", subject, project_id, ref_protected: bool, job_source: str|None, scopes: set)`
- GitLab OIDC: RS256 JWT, JWKS from `https://gitlab.com/oauth/discovery/keys` (cached 1 h, injectable for tests), `iss` = `https://gitlab.com` (configurable), `aud` = audience, `project_id` in the allowed set.
- Scopes: every valid GitLab token gets `write`. It gets `operator` too if `ref_protected == "true"` or `job_source == "duo_workflow"`. Static tokens get `write`.
- Use `PyJWT` with `cryptography`.

---

## 8. Ops and MCP (W5)

`riskgate.ops.gcp` wraps Cloud Run v2 (`google.cloud.run_v2`) and Cloud Monitoring (`google.cloud.monitoring_v3`), with lazy imports and **all functions accepting `dry_run`**:
- `get_service(env)`, `list_revisions(env, limit=10)`, `current_traffic(env)`
- `deploy_revision(env, image, *, tag=None, no_traffic=False, env_vars=None) -> dict(revision, url, tag_url)`
- `set_traffic(env, splits: dict[revision, percent], tags=None)`, `promote(env, revision)`, `rollback(env, to_revision=None)`. Without a target, rollback goes back to the most recent revision that served 100% before the current one: use the `RISKGATE_STABLE_REVISION` env var if set, else the revision with the largest traffic that is not tagged canary.
- `revision_metrics(env, revision, minutes) -> {"requests", "errors_5xx", "error_ratio", "p95_ms"}`

Services map from config: env names `staging` / `production` / `ops` map to `config.services.*`.

`riskgate.ops.canary`:
- `run_synthetic_load(url, paths, rps, seconds, client=None) -> LoadStats(requests, errors, error_ratio, p50_ms, p95_ms)` (httpx, simple paced loop)
- `judge(load: LoadStats, metrics: dict | None, rollout: dict) -> Verdict(status: "healthy"|"degraded"|"inconclusive", reasons: list[str])`
  - degraded if either source exceeds `max_error_ratio` or `max_p95_ms`
  - inconclusive if requests < `min_requests` in both sources
  - otherwise healthy

`riskgate-ops` CLI (`riskgate.ops.cli:main`):
- `deploy --env E --image IMG [--canary] [--env-var K=V]... [--dotenv deploy.env]`
  - writes `RISKGATE_REVISION`, `RISKGATE_REVISION_URL`, `RISKGATE_SERVICE_URL`, `RISKGATE_STABLE_REVISION`
  - `--canary` means tag `canary` and no traffic
- `shift --env E --revision R --percent N`
- `analyze --env E --revision R --url URL --rollout rollout.json [--minutes M] [--out analysis.json]`
  - exit 0 healthy, 3 degraded, 4 inconclusive
- `promote --env E --revision R`
- `rollback --env E [--to-revision R]`
- `smoke --url URL [--paths /health,/version]`
- `token`: prints a Google access token from ADC (external_account works through `GOOGLE_APPLICATION_CREDENTIALS`)
- `serve-mcp`: runs the MCP server on `$PORT`

`riskgate.ops.mcp_server` uses `mcp==2.3.0` (`from mcp.server import MCPServer`, Streamable HTTP, `stateless_http=True`, `json_response=True`, allowed hosts from env `RISKGATE_MCP_ALLOWED_HOSTS` plus `localhost`). Auth is a Bearer token checked with `riskgate.auth.verify_bearer` (GitLab ID tokens) or `RISKGATE_OPS_KEYS`. The route `/health` is unauthenticated. Tools:
- `get_service_health(environment: str, minutes: int = 10, revision: str | None = None) -> dict` (reader)
- `list_revisions(environment: str) -> list[dict]` (reader)
- `get_traffic(environment: str) -> dict` (reader)
- `rollback(environment: str, to_revision: str | None = None, reason: str = "") -> dict` (operator; production only rolls back, nothing else)
- `get_decision(mr_iid: int) -> dict` (reader; via LedgerClient)
- `get_area_trust(paths: list[str]) -> dict` (reader)
- `explain_policy() -> dict` (reader; thresholds, weights, hard rules)

`riskgate.ops.mcp_client.call_tool(url: str, token: str | None, tool: str, args: dict, timeout=30) -> dict` is a small sync helper (a JSON-RPC over HTTP `initialize` → `tools/call`, or the SDK client run in asyncio).

If the `mcp` package API differs from research, follow the installed package. The orchestrator installs `mcp==2.3.0`.

---

## 9. CI/CD (W6)

`.gitlab-ci.yml` (with includes under `ci/`):
- `workflow:rules`: MR pipelines, default-branch pipelines, and schedules. No duplicate branch pipelines when an MR is open.
- Stages: `lint`, `test`, `secure`, `package`, `gate`, `release`, `deploy`, `rollout`, `report`.
- Images: `python:3.12-slim` with `uv` (`pip install uv==<pinned>`, then `uv sync --frozen --all-extras`) for Python jobs; docker dind for the build.
- Jobs and names (other components depend on the names `test`, `sbom:image` and `riskgate:gate`):
  - `lint` (ruff check + ruff format --check)
  - `flows:validate` (`python scripts/duo/validate_flows.py`)
  - `ci:validate` (`python scripts/validate_ci.py`: YAML structure against the vendored GitLab CI schema)
  - `test` (pytest with `--cov`; writes `coverage.xml` via `artifacts:reports:coverage_report` cobertura; keep `coverage.xml` as an artifact on main too, because the gate downloads it as a baseline)
  - `deps:audit` (pip-audit → `reports/pip-audit.json`)
  - `license:check` (pip-licenses JSON → `reports/licenses.json`)
  - the GitLab security templates (SAST, Secret Detection, Dependency Scanning v2, Container Scanning with `CS_IMAGE`, IaC SAST); set `AST_ENABLE_MR_PIPELINES: "true"`
  - `build:image` (docker build/push `$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA`; writes `RISKGATE_IMAGE` and `RISKGATE_IMAGE_DIGEST` to a dotenv; cosign 2.x keyless sign with `id_tokens SIGSTORE_ID_TOKEN aud sigstore`, pinned v2 binary)
  - `sbom:image` (syft → `gl-sbom-image.cdx.json`, cyclonedx 1.6, `artifacts:reports:cyclonedx` + a plain artifact)
  - `infra:validate` (OpenTofu fmt/validate with `-backend=false`; rules: changes in `infra/**`)
- MR only: `riskgate:gate` (`needs` the scanner jobs with `artifacts: true` and `optional: true`, plus `test` and `sbom:image`). It runs `riskgate gate`, with artifacts `riskgate-out/` and a dotenv report. It uses `id_tokens RISKGATE_ID_TOKEN aud riskgate`. It must succeed even if `RISKGATE_GITLAB_TOKEN` is missing.
- Main only:
  - `release:prep`, then `release` (the `release:` keyword with the dotenv tag; notes from `release/notes.md`)
  - `package:publish` (uv build plus twine upload to the project PyPI registry with `CI_JOB_TOKEN`, version from `RISKGATE_VERSION`)
  - `deploy:staging` (requires GCP; WIF auth via `id_tokens`; cosign verify; crane copy of the image to Artifact Registry; `riskgate-ops deploy --env staging`; environment `staging` with url)
  - `verify:staging` (`riskgate-ops smoke` plus a short analyze)
  - `rollout:plan` (`riskgate rollout-plan` → `child-pipeline.yml`)
  - `rollout:production` (`trigger: include: artifact: child-pipeline.yml job: rollout:plan`, `strategy: mirror`)
  - `calibrate` (when a schedule triggers it or manual: `riskgate calibrate --open-mr`)
- GCP jobs are skipped (via rules) unless `RISKGATE_GCP_ENABLED == "true"` (CI var or exported from config). Without GCP, `rollout:plan` still runs and renders a child pipeline with one job, `rollout:skipped`.
- `src/riskgate/pipeline_gen.py`: `render_child_pipeline(plan: dict) -> str` renders the child pipeline YAML. The jobs:
  - `canary:deploy`: for `manual_all`, `when: manual`
  - `canary:analyze`: `riskgate-ops analyze` with a rollout.json written from the plan; exit code 3/4 → fail
  - `promote`: `when: manual` if promotion is not `auto`; on success it calls `riskgate summarize --outcome promoted`
  - `rollback`: `when: on_failure`; runs `riskgate-ops rollback`, `riskgate incident --start-flow`, `riskgate summarize --outcome rolled_back`
  - `monitor:agent`: optional, when `RISKGATE_AGENT_MONITOR` is `always` or `on_failure`; Duo CLI headless with a generated mcp.json; `allow_failure: true`

  Every job uses the same image and auth snippet as the parent (put the reusable snippets in `ci/` as hidden jobs, and `include:` them in the child too, with `include: local:`). `RISKGATE_CHAOS_CANARY_FAULT_RATE` is passed as `--env-var RISKGATE_FAULT_RATE=...` on the canary deploy only.
- `Dockerfile`: python:3.12-slim, non-root, uv install of the package with `[gcp,ledger,mcp]` extras, `ENV PORT=8080`, default `CMD ["riskgate-ledger"]`; the ops service runs `riskgate-ops serve-mcp`. Include a `HEALTHCHECK`. Keep it small.
- `tools/schemas/gitlab-ci.json` is vendored from `https://gitlab.com/gitlab-org/gitlab/-/raw/master/app/assets/javascripts/editor/schema/ci.json`. `scripts/validate_ci.py` validates `.gitlab-ci.yml` plus `ci/*.yml`, and a sample rendered child pipeline, with jsonschema. Unresolvable remote includes are skipped.

---

## 10. Infra (W7)

OpenTofu/Terraform in `infra/terraform/`, `backend "gcs" {}` (configured with `-backend-config`), google provider ~> 8.6. It provisions:
- the APIs (run, artifactregistry, monitoring, iam, iamcredentials, sts, firestore, secretmanager)
- the Artifact Registry docker repo (cleanup policy keeps the last 10)
- service accounts `riskgate-runtime` (Ledger: Firestore user, monitoring viewer), `riskgate-ops` (run.developer on the ledger services, monitoring.viewer, actAs runtime), `riskgate-deployer` (run.admin on the services, artifactregistry.writer, actAs runtime)
- the WIF pool `gitlab` and provider `gitlab-com`: issuer `https://gitlab.com`, attribute mapping, and the condition `assertion.project_id == var.gitlab_project_id`; the deployer is bound to `attribute.ref_protected/true`
- the Firestore `(default)` database (native)
- the Cloud Run v2 services ledger-staging, ledger-prod and ops
  - public (`invoker_iam_disabled = true` or an allUsers invoker)
  - env vars (`RISKGATE_ENV`, `RISKGATE_STORE=firestore`, `RISKGATE_ALLOWED_PROJECT_IDS`, `RISKGATE_OIDC_AUDIENCE`)
  - `lifecycle.ignore_changes` on image, traffic and client
  - ops: `min_instance_count = 1`, command `riskgate-ops serve-mcp`
- Secret Manager secrets for `RISKGATE_OPS_KEYS` (the value is set out of band)

Outputs: everything `.riskgate/config.yml` needs. Also provide:
- `scripts/gcp/bootstrap.sh`, a one-time local bootstrap run inside docker `google/cloud-sdk` (no local gcloud needed): login, create project or reuse, link billing (manual note), create the state bucket, `tofu init/apply` via the `ghcr.io/opentofu/opentofu` image, print the config values
- `infra/README.md`

---

## 11. Docs (W8)

- `README.md` (English, for judges):
  - pitch
  - a mermaid architecture diagram
  - the 9-stage table: stage → what RiskGate does → GitLab feature → evidence link placeholder `(link after first run)`
  - autonomy levels and the risk-proportional rollout
  - the differentiators
  - "How it differs from prior art" (short, respectful)
  - quickstart / setup link
  - a security model section
  - honest limits (the PAT used for merges because the hackathon sandbox has no project tokens or service accounts; demo chaos injection)
  - license
- `docs/SETUP_TR.md`: a Turkish step-by-step guide for the entrant:
  - GitLab sign-in and hackathon onboarding
  - pushing this repo into the provisioned `showcase` project
  - CI variables
  - creating and enabling the flows in AI > Flows with triggers
  - the custom agent
  - GCP bootstrap with the $300 credit
  - running the demo issues
  - recording the video
  - finishing the Devpost form
- `docs/SETUP.md` is the same in English, more concise.
- `docs/DEMO_SCRIPT.md`: a storyboard for a video of 2:50 or less, with timestamps, narration text (English) and the exact demo issues to create:
  - low-risk feature → hands-off to prod
  - change touching infra → supervised
  - policy edit → assisted
  - chaos canary → rollback → incident flow → verified revert fast-tracked
- `docs/ARCHITECTURE.md` (sequence diagrams in mermaid), `docs/STAGES.md` (stage evidence checklist), `docs/COMPARISON.md`
- `LICENSE`: MIT, "Copyright (c) 2026 Seyit Kaan Güneş"
- `SECURITY.md`: threat model and token handling
- `THIRD_PARTY_NOTICES.md` (vendored GitLab schemas, MIT)
- `CHANGELOG.md`
- issue template `.gitlab/issue_templates/RiskGate task.md` (contains `/label ~riskgate`)
- MR template, `.gitlab/CODEOWNERS`
