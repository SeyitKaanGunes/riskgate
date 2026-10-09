# Third-party notices

RiskGate's own code is under the [MIT License](LICENSE). This file lists third-party material that the repository contains or depends on.

## Vendored files

The JSON schemas in `tools/schemas/` are copied unchanged from the GitLab project [gitlab-org/gitlab](https://gitlab.com/gitlab-org/gitlab). The validators use them to check the flows and the CI configuration offline.

| File | Upstream path |
|---|---|
| `tools/schemas/flow_v2.json` | `app/validators/json_schemas/ai_catalog/flow_v2.json` |
| `tools/schemas/gitlab-ci.json` | `app/assets/javascripts/editor/schema/ci.json` |
| Any sibling schema that one of these files references through `$ref` | the same directory as the referencing file |

These files sit outside the `ee/` and `doc/` directories of the GitLab repository, so they fall under the MIT Expat license of the GitLab Community Edition codebase. The upstream license, with its copyright notice, is at <https://gitlab.com/gitlab-org/gitlab/-/blob/master/LICENSE>. Its terms are reproduced below:

```text
Copyright (c) 2011-present GitLab Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

## Python dependencies

The repository does not include any third-party Python code. The dependencies declared in `pyproject.toml` are installed from PyPI at build time, and each one stays under its own license. The table below gives the license each project declares, for information only. The authoritative record for a given build is the `reports/licenses.json` artifact of the `license:check` CI job. The gate also forces a human review when a newly added component carries a license on the deny list in `.riskgate/policy.yml`.

| Package | Used for | Declared license |
|---|---|---|
| httpx | HTTP client | BSD-3-Clause |
| PyYAML | Policy and config files | MIT |
| Jinja2 | Ledger dashboard templates | BSD-3-Clause |
| FastAPI | Ledger web app | MIT |
| uvicorn | ASGI server | BSD-3-Clause |
| PyJWT (with cryptography) | GitLab OIDC token verification | MIT (cryptography: Apache-2.0 or BSD-3-Clause) |
| mcp | MCP server and client | MIT |
| google-auth, google-cloud-run, google-cloud-monitoring, google-cloud-firestore (optional `gcp` extra) | Google Cloud APIs | Apache-2.0 |
| pytest, pytest-cov, respx, ruff, jsonschema (development only) | Tests, linting, schema validation | MIT, MIT, BSD-3-Clause, MIT, MIT |

## Tools used by the pipeline

The CI pipeline runs third-party tools such as uv, syft, cosign, crane, OpenTofu, pip-audit, pip-licenses and the GitLab security analyzers. They run inside CI jobs or container images and are not redistributed with this repository. Each one keeps its own license.
