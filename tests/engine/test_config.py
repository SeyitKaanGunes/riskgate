from __future__ import annotations

import logging
from pathlib import Path

import pytest

from riskgate.config import Config, ConfigError, load_config

EXPORTED_KEYS = {
    "RISKGATE_GCP_ENABLED",
    "RISKGATE_GCP_PROJECT",
    "RISKGATE_GCP_PROJECT_NUMBER",
    "RISKGATE_GCP_REGION",
    "RISKGATE_AR_REPO",
    "RISKGATE_WIF_PROVIDER",
    "RISKGATE_DEPLOYER_SA",
    "RISKGATE_SERVICE_STAGING",
    "RISKGATE_SERVICE_PRODUCTION",
    "RISKGATE_SERVICE_OPS",
    "RISKGATE_LEDGER_STAGING_URL",
    "RISKGATE_LEDGER_URL",
    "RISKGATE_OPS_URL",
    "RISKGATE_OIDC_AUDIENCE",
}


def test_shipped_config_matches_defaults(repo_root: Path) -> None:
    config = load_config(repo_root / ".riskgate" / "config.yml", env={})
    assert config == Config()
    assert config.gitlab.url == "https://gitlab.com"
    assert config.gcp.enabled is False
    assert config.gcp.region == "us-central1"
    assert config.services.production == "riskgate-ledger"
    assert config.oidc.audience == "riskgate"


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert load_config(tmp_path / "absent.yml", env={}) == Config()


def test_env_overrides(repo_root: Path) -> None:
    env = {
        "RISKGATE_GCP_PROJECT": "acme-prod",
        "RISKGATE_GCP_REGION": "europe-west1",
        "RISKGATE_LEDGER_URL": "https://ledger.example.run.app",
        "RISKGATE_OPS_URL": "https://ops.example.run.app",
        "RISKGATE_SERVICE_OPS": "ignored-not-an-override",
    }
    config = load_config(repo_root / ".riskgate" / "config.yml", env=env)
    assert config.gcp.project_id == "acme-prod"
    assert config.gcp.region == "europe-west1"
    assert config.urls.ledger_production == "https://ledger.example.run.app"
    assert config.urls.ops == "https://ops.example.run.app"
    assert config.services.ops == "riskgate-ops"


def test_env_overrides_default_to_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RISKGATE_GCP_REGION", "asia-east1")
    monkeypatch.setenv("RISKGATE_OPS_URL", "   ")
    config = load_config(tmp_path / "absent.yml")
    assert config.gcp.region == "asia-east1"
    assert config.urls.ops == ""


def test_parses_values_and_coerces_scalars(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text(
        "version: 1\n"
        "gitlab: {project_path: group/showcase}\n"
        "gcp:\n  enabled: true\n  project_id: acme\n  project_number: 123456789012\n  region:\n"
        "urls: {ops: 'https://ops.run.app'}\n",
        encoding="utf-8",
    )
    config = load_config(path, env={})
    assert config.gitlab.project_path == "group/showcase"
    assert config.gcp.enabled is True
    assert config.gcp.project_number == "123456789012"
    assert config.gcp.region == ""
    assert config.gcp.artifact_repo == "riskgate"
    assert config.urls.ops == "https://ops.run.app"


def test_string_booleans_are_accepted(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text("gcp: {enabled: 'True'}\n", encoding="utf-8")
    assert load_config(path, env={}).gcp.enabled is True


def test_export_env(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text(
        "gcp: {enabled: true, project_id: acme, project_number: '42', wif_provider: wif, "
        "deployer_service_account: deployer@acme.iam.gserviceaccount.com}\n"
        "urls: {ledger_staging: 'https://s', ledger_production: 'https://p', ops: 'https://o'}\n",
        encoding="utf-8",
    )
    exported = load_config(path, env={}).export_env()
    assert set(exported) == EXPORTED_KEYS
    assert exported["RISKGATE_GCP_ENABLED"] == "true"
    assert exported["RISKGATE_GCP_PROJECT"] == "acme"
    assert exported["RISKGATE_GCP_PROJECT_NUMBER"] == "42"
    assert exported["RISKGATE_AR_REPO"] == "riskgate"
    assert exported["RISKGATE_DEPLOYER_SA"] == "deployer@acme.iam.gserviceaccount.com"
    assert exported["RISKGATE_LEDGER_STAGING_URL"] == "https://s"
    assert exported["RISKGATE_LEDGER_URL"] == "https://p"
    assert exported["RISKGATE_OPS_URL"] == "https://o"
    assert exported["RISKGATE_SERVICE_STAGING"] == "riskgate-ledger-staging"
    assert all(isinstance(value, str) for value in exported.values())
    assert Config().export_env()["RISKGATE_GCP_ENABLED"] == "false"


def test_get_dotted_key() -> None:
    config = Config()
    assert config.get("gcp.region") == "us-central1"
    assert config.get("services.ops") == "riskgate-ops"
    assert config.get("version") == 1
    for bad in ("gcp.nope", "nope", "gcp.region.extra", ""):
        with pytest.raises(KeyError):
            config.get(bad)


def test_config_is_frozen() -> None:
    with pytest.raises(AttributeError):
        Config().gcp.region = "x"  # type: ignore[misc]


def test_unknown_keys_are_ignored_with_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "config.yml"
    path.write_text("gcp: {region: us-east1, state_bucket: b}\nextra: 1\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="riskgate.config"):
        config = load_config(path, env={})
    assert config.gcp.region == "us-east1"
    assert "state_bucket" in caplog.text and "extra" in caplog.text


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("- a\n- b\n", "expected a mapping at the top level"),
        ("version: 2\n", "unsupported config version 2"),
        ("gcp: [1, 2]\n", "gcp: expected a mapping"),
        ("gcp: {enabled: maybe}\n", r"gcp.enabled: expected true or false"),
        ("gcp: {region: [a]}\n", r"gcp.region: expected a string"),
        ("gcp: {region: true}\n", r"gcp.region: expected a string"),
        ("gcp: {region: [unclosed\n", "cannot load config"),
    ],
)
def test_invalid_config(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "config.yml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(path, env={})


def test_empty_file_gives_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text("", encoding="utf-8")
    assert load_config(path, env={}) == Config()


def test_empty_sections_and_to_dict(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text("gcp:\nurls:\n", encoding="utf-8")
    config = load_config(path, env={})
    assert config == Config()
    assert config.to_dict()["gcp"]["region"] == "us-central1"
