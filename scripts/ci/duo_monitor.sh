#!/bin/sh
# Post-deploy health review by the GitLab Duo CLI in headless mode (`duo run`), with RiskGate's
# riskgate-ops MCP server attached through a generated mcp.json. Advisory only: the monitor:agent job
# that runs it has allow_failure: true, and the deterministic canary analysis stays the gate.
#
#   sh scripts/ci/duo_monitor.sh monitor
#
# Inputs (environment):
#   RISKGATE_GITLAB_TOKEN   PAT (api scope) for the Duo CLI; Duo credits are billed to its owner
#   RISKGATE_OPS_URL        riskgate-ops base URL (config:export); the MCP endpoint is <url>/mcp
#   RISKGATE_ID_TOKEN       GitLab ID token (aud riskgate) presented to riskgate-ops as a Bearer token
#   RISKGATE_AGENT_MONITOR  always | on_failure, for the goal text
#   RISKGATE_REVISION, RISKGATE_MR_IID, RISKGATE_AUTONOMY, RISKGATE_SCORE  rollout context (optional)
# Writes <dir>/duo-run.json (the CLI's JSON output) and <dir>/goal.txt.
set -eu

fail() {
  printf 'duo_monitor: %s\n' "$*" >&2
  exit 1
}

out=${1:-monitor}
token=${RISKGATE_GITLAB_TOKEN:-}
ops_url=${RISKGATE_OPS_URL:-}
id_token=${RISKGATE_ID_TOKEN:-}

[ -n "$token" ] || fail "RISKGATE_GITLAB_TOKEN is not set: the Duo CLI needs a personal access token"
[ -n "$ops_url" ] || fail "RISKGATE_OPS_URL is empty: set urls.ops in .riskgate/config.yml"
[ -n "$id_token" ] || fail "RISKGATE_ID_TOKEN is empty: the job needs id_tokens: RISKGATE_ID_TOKEN (aud riskgate)"
command -v python3 > /dev/null 2>&1 || fail "python3 is required to write mcp.json"

mkdir -p "$out"
sh "$(dirname "$0")/install_tools.sh" duo

# User-level Duo CLI config (~/.gitlab/duo/mcp.json). It holds the ID token, so it is private to the
# job user and never part of the artifacts.
config_dir="$HOME/.gitlab/duo"
mkdir -p "$config_dir"
(
  umask 077
  python3 - "$config_dir/mcp.json" "${ops_url%/}/mcp" "$id_token" << 'EOF'
import json
import sys

path, url, token = sys.argv[1:4]
read_only_tools = ["get_service_health", "list_revisions", "get_traffic", "get_decision", "get_area_trust", "explain_policy"]
config = {
    "mcpServers": {
        "riskgate-ops": {
            "type": "http",
            "url": url,
            "headers": {"Authorization": f"Bearer {token}"},
            "approvedTools": read_only_tools,
        }
    }
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
EOF
)

mr=${RISKGATE_MR_IID:+!$RISKGATE_MR_IID}
cat > "$out/goal.txt" << EOF
You are reviewing a RiskGate production rollout right after its canary analysis
(pipeline ${CI_PIPELINE_URL:-unknown}, trigger: ${RISKGATE_AGENT_MONITOR:-always}).
Canary revision: ${RISKGATE_REVISION:-unknown}. Merge request: ${mr:-none}.
RiskGate decision: autonomy ${RISKGATE_AUTONOMY:-unknown}, score ${RISKGATE_SCORE:-unknown}.
Use only the read-only riskgate-ops MCP tools (get_service_health, list_revisions, get_traffic,
get_decision, explain_policy) for the production environment. Never call rollback: the pipeline owns
rollbacks. Compare the canary with the stable revision (error ratio, p95 latency, request volume),
point out anything anomalous, and finish with one line: "Recommendation: promote", "Recommendation:
roll back" or "Recommendation: investigate". Keep the answer under 200 words.
EOF

export GITLAB_TOKEN="$token"
export GITLAB_BASE_URL="${CI_SERVER_URL:-https://gitlab.com}"
status=0
duo run --goal "$(cat "$out/goal.txt")" --output-format json > "$out/duo-run.json" || status=$?
case "$status" in
  0) ;;
  65) fail "the Duo CLI could not connect to GitLab Duo (exit 65)" ;;
  *) fail "the Duo CLI failed (exit $status); see $out/duo-run.json" ;;
esac
printf 'duo_monitor: review written to %s/duo-run.json\n' "$out"
python3 -c 'import sys; print(open(sys.argv[1], encoding="utf-8").read()[:4000])' "$out/duo-run.json"
