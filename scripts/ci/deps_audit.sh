#!/bin/sh
# Audit the locked runtime dependencies (uv.lock, all extras, no dev group) with pip-audit.
#
#   sh scripts/ci/deps_audit.sh reports
#
# Writes <dir>/requirements.txt (hashed pins) and <dir>/pip-audit.json.
# Exit codes: 0 no known vulnerabilities, 10 vulnerable dependencies found, anything else: the audit failed.
set -eu

PIP_AUDIT_VERSION=2.10.1
out=${1:-reports}
mkdir -p "$out"

uv export --quiet --frozen --all-extras --no-dev --no-emit-project --format requirements-txt \
  --output-file "$out/requirements.txt"

# The pins carry hashes, so pip-audit can skip its own pip-based resolution.
status=0
uvx --from "pip-audit==$PIP_AUDIT_VERSION" pip-audit --requirement "$out/requirements.txt" --disable-pip \
  --progress-spinner off --format json --output "$out/pip-audit.json" || status=$?

if [ ! -s "$out/pip-audit.json" ]; then
  printf 'deps_audit: pip-audit failed (exit %s) without writing a report\n' "$status" >&2
  exit 1
fi
if [ "$status" -ne 0 ]; then
  printf 'deps_audit: pip-audit reported vulnerable dependencies, see %s/pip-audit.json\n' "$out" >&2
  exit 10
fi
echo "deps_audit: no known vulnerabilities in the locked runtime dependencies"
