"""Behaviour of the POSIX helpers in scripts/ci/ (offline: every case stops before any download)."""

from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts" / "ci"
SH = shutil.which("sh")
PROVIDER = "projects/123456/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"
AUDIENCE = f"https://iam.googleapis.com/{PROVIDER}"
DEPLOYER = "riskgate-deployer@riskgate-demo.iam.gserviceaccount.com"

pytestmark = pytest.mark.skipif(SH is None or shutil.which("base64") is None, reason="needs a POSIX sh")


def run(script: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    assert SH is not None
    return subprocess.run(
        [SH, str(SCRIPTS / script), *args],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def jwt(claims: dict[str, object]) -> str:
    def part(data: dict[str, object]) -> str:
        return (
            base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).rstrip(b"=").decode()
        )

    return f"{part({'alg': 'RS256', 'typ': 'JWT'})}.{part(claims)}.c2lnbmF0dXJl"


def gcp_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {
        "RISKGATE_GCP_ID_TOKEN": jwt({"aud": AUDIENCE, "project_id": "42", "ref_protected": "true"}),
        "RISKGATE_WIF_PROVIDER": PROVIDER,
        "RISKGATE_DEPLOYER_SA": DEPLOYER,
        "GOOGLE_APPLICATION_CREDENTIALS": (tmp_path / "gcp" / "credentials.json").as_posix(),
    }
    env.update(overrides)
    return env


# --------------------------------------------------------------------------- gcp_auth.sh


def test_gcp_auth_writes_an_external_account_credential(tmp_path: Path) -> None:
    env = gcp_env(tmp_path)

    result = run("gcp_auth.sh", **env)

    assert result.returncode == 0, result.stderr
    credentials = json.loads((tmp_path / "gcp" / "credentials.json").read_text(encoding="utf-8"))
    assert credentials == {
        "type": "external_account",
        "audience": f"//iam.googleapis.com/{PROVIDER}",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_url": "https://sts.googleapis.com/v1/token",
        "credential_source": {"file": (tmp_path / "gcp" / "gitlab-id-token.jwt").as_posix()},
        "service_account_impersonation_url": (
            f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{DEPLOYER}:generateAccessToken"
        ),
    }
    token_file = tmp_path / "gcp" / "gitlab-id-token.jwt"
    assert token_file.read_text(encoding="utf-8") == env["RISKGATE_GCP_ID_TOKEN"]
    assert env["RISKGATE_GCP_ID_TOKEN"] not in result.stderr + result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_gcp_auth_files_are_private(tmp_path: Path) -> None:
    assert run("gcp_auth.sh", **gcp_env(tmp_path)).returncode == 0

    for name in ("credentials.json", "gitlab-id-token.jwt"):
        assert stat.S_IMODE((tmp_path / "gcp" / name).stat().st_mode) == 0o600


def test_gcp_auth_accepts_a_full_provider_name(tmp_path: Path) -> None:
    result = run("gcp_auth.sh", **gcp_env(tmp_path, RISKGATE_WIF_PROVIDER=f"//iam.googleapis.com/{PROVIDER}"))

    assert result.returncode == 0, result.stderr
    credentials = json.loads((tmp_path / "gcp" / "credentials.json").read_text(encoding="utf-8"))
    assert credentials["audience"] == f"//iam.googleapis.com/{PROVIDER}"


def test_gcp_auth_explains_an_unexpanded_audience(tmp_path: Path) -> None:
    env = gcp_env(
        tmp_path,
        RISKGATE_GCP_ID_TOKEN=jwt({"aud": "$RISKGATE_WIF_AUDIENCE"}),
        RISKGATE_WIF_AUDIENCE=AUDIENCE,
    )

    result = run("gcp_auth.sh", **env)

    assert result.returncode == 1
    assert f"Set the CI/CD variable RISKGATE_WIF_AUDIENCE={AUDIENCE}" in result.stderr
    assert not (tmp_path / "gcp" / "credentials.json").exists()


def test_gcp_auth_accepts_a_custom_audience_that_matches(tmp_path: Path) -> None:
    env = gcp_env(
        tmp_path, RISKGATE_GCP_ID_TOKEN=jwt({"aud": "riskgate-wif"}), RISKGATE_WIF_AUDIENCE="riskgate-wif"
    )

    assert run("gcp_auth.sh", **env).returncode == 0


def test_gcp_auth_skips_the_audience_check_for_several_audiences(tmp_path: Path) -> None:
    env = gcp_env(tmp_path, RISKGATE_GCP_ID_TOKEN=jwt({"aud": ["a", "b"]}))

    assert run("gcp_auth.sh", **env).returncode == 0


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"RISKGATE_GCP_ID_TOKEN": ""}, "RISKGATE_GCP_ID_TOKEN is empty"),
        ({"RISKGATE_WIF_PROVIDER": ""}, "RISKGATE_WIF_PROVIDER is empty"),
        ({"RISKGATE_DEPLOYER_SA": ""}, "RISKGATE_DEPLOYER_SA is empty"),
        ({"GOOGLE_APPLICATION_CREDENTIALS": ""}, "GOOGLE_APPLICATION_CREDENTIALS is not set"),
        ({"RISKGATE_WIF_PROVIDER": PROVIDER + '"'}, "unexpected characters"),
        ({"RISKGATE_WIF_PROVIDER": "projects/demo/locations/global/x"}, "does not look like"),
        ({"RISKGATE_DEPLOYER_SA": "someone@example.com"}, "does not look like"),
        ({"GOOGLE_APPLICATION_CREDENTIALS": '/tmp/x"y/credentials.json'}, "cannot contain quotes"),
    ],
)
def test_gcp_auth_rejects_bad_inputs(tmp_path: Path, overrides: dict[str, str], message: str) -> None:
    result = run("gcp_auth.sh", **gcp_env(tmp_path, **overrides))

    assert result.returncode == 1
    assert message in result.stderr
    assert not (tmp_path / "gcp" / "credentials.json").exists()


# --------------------------------------------------------------------------- argument and environment checks


def test_install_tools_requires_tool_names() -> None:
    result = run("install_tools.sh")

    assert result.returncode == 1
    assert "usage: install_tools.sh" in result.stderr


def test_install_tools_rejects_unknown_tools(tmp_path: Path) -> None:
    result = run("install_tools.sh", "kubectl", RISKGATE_TOOLS_DIR=tmp_path.as_posix())

    assert result.returncode == 1
    assert "install_tools:" in result.stderr
    assert not any(tmp_path.iterdir())


def test_build_image_requires_a_dotenv_path() -> None:
    result = run("build_image.sh")

    assert result.returncode == 1
    assert "usage: build_image.sh DOTENV_FILE" in result.stderr


def test_publish_image_requires_the_build_outputs() -> None:
    result = run("publish_image.sh")

    assert result.returncode == 1
    assert "RISKGATE_IMAGE is not set" in result.stderr


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "RISKGATE_GITLAB_TOKEN is not set"),
        ({"RISKGATE_GITLAB_TOKEN": "glpat-test"}, "RISKGATE_OPS_URL is empty"),
        (
            {"RISKGATE_GITLAB_TOKEN": "glpat-test", "RISKGATE_OPS_URL": "https://ops.example"},
            "RISKGATE_ID_TOKEN",
        ),
    ],
)
def test_duo_monitor_needs_its_credentials(tmp_path: Path, env: dict[str, str], message: str) -> None:
    result = run("duo_monitor.sh", (tmp_path / "monitor").as_posix(), **env)

    assert result.returncode == 1
    assert message in result.stderr
    assert not (tmp_path / "monitor").exists()
