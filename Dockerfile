# syntax=docker/dockerfile:1
# RiskGate image: the Autonomy Ledger (default command) and the riskgate-ops MCP server
# (`riskgate-ops serve-mcp`). Both listen on $PORT (Cloud Run injects it) and serve /health.

ARG PYTHON_IMAGE=python:3.12-slim

# Build stage: a wheel of the project plus every runtime dependency pinned by uv.lock (with hashes),
# installed into a virtual environment that the runtime stage copies as is.
FROM ${PYTHON_IMAGE} AS builder
ARG UV_VERSION=0.12.21
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never
RUN pip install "uv==${UV_VERSION}"
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv build --wheel --out-dir /dist \
 && uv export --frozen --no-dev --extra gcp --no-emit-project --format requirements-txt --output-file /dist/requirements.txt \
 && uv venv --python /usr/local/bin/python3 /opt/venv \
 && uv pip install --python /opt/venv/bin/python --require-hashes --requirement /dist/requirements.txt \
 && uv pip install --python /opt/venv/bin/python --no-deps /dist/riskgate-*.whl

FROM ${PYTHON_IMAGE} AS runtime
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.title="RiskGate" \
      org.opencontainers.image.description="Risk-adaptive autonomy for DevSecOps: Autonomy Ledger and riskgate-ops MCP server" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.revision="${GIT_SHA}"
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080
RUN groupadd --gid 10001 riskgate \
 && useradd --uid 10001 --gid riskgate --create-home --home-dir /home/riskgate --shell /usr/sbin/nologin riskgate
COPY --from=builder /opt/venv /opt/venv
# riskgate-ops explain_policy and the CLIs read the policy and config from the working directory.
WORKDIR /app
COPY .riskgate/policy.yml .riskgate/config.yml ./.riskgate/
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8080'), timeout=4)"]
CMD ["riskgate-ledger"]
