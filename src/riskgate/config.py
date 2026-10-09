"""Non-secret configuration as code (``.riskgate/config.yml``) with environment overrides."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = ".riskgate/config.yml"

log = logging.getLogger(__name__)


class ConfigError(ValueError):
    """The config file exists but is not valid."""


@dataclass(frozen=True)
class GitLabConfig:
    url: str = "https://gitlab.com"
    project_path: str = ""


@dataclass(frozen=True)
class GcpConfig:
    enabled: bool = False
    project_id: str = ""
    project_number: str = ""
    region: str = "us-central1"
    artifact_repo: str = "riskgate"
    wif_provider: str = ""
    deployer_service_account: str = ""


@dataclass(frozen=True)
class ServicesConfig:
    staging: str = "riskgate-ledger-staging"
    production: str = "riskgate-ledger"
    ops: str = "riskgate-ops"


@dataclass(frozen=True)
class UrlsConfig:
    ledger_staging: str = ""
    ledger_production: str = ""
    ops: str = ""


@dataclass(frozen=True)
class OidcConfig:
    audience: str = "riskgate"


@dataclass(frozen=True)
class Config:
    version: int = 1
    gitlab: GitLabConfig = field(default_factory=GitLabConfig)
    gcp: GcpConfig = field(default_factory=GcpConfig)
    services: ServicesConfig = field(default_factory=ServicesConfig)
    urls: UrlsConfig = field(default_factory=UrlsConfig)
    oidc: OidcConfig = field(default_factory=OidcConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def get(self, key: str) -> Any:
        """Look up a dotted key such as ``gcp.region``; raises ``KeyError`` for unknown keys."""
        node: Any = self
        for part in key.split("."):
            if not is_dataclass(node) or part not in {f.name for f in fields(node)}:
                raise KeyError(key)
            node = getattr(node, part)
        return node

    def export_env(self) -> dict[str, str]:
        """The ``RISKGATE_*`` variables CI jobs need, as strings."""
        return {
            "RISKGATE_GCP_ENABLED": "true" if self.gcp.enabled else "false",
            "RISKGATE_GCP_PROJECT": self.gcp.project_id,
            "RISKGATE_GCP_PROJECT_NUMBER": self.gcp.project_number,
            "RISKGATE_GCP_REGION": self.gcp.region,
            "RISKGATE_AR_REPO": self.gcp.artifact_repo,
            "RISKGATE_WIF_PROVIDER": self.gcp.wif_provider,
            "RISKGATE_DEPLOYER_SA": self.gcp.deployer_service_account,
            "RISKGATE_SERVICE_STAGING": self.services.staging,
            "RISKGATE_SERVICE_PRODUCTION": self.services.production,
            "RISKGATE_SERVICE_OPS": self.services.ops,
            "RISKGATE_LEDGER_STAGING_URL": self.urls.ledger_staging,
            "RISKGATE_LEDGER_URL": self.urls.ledger_production,
            "RISKGATE_OPS_URL": self.urls.ops,
            "RISKGATE_OIDC_AUDIENCE": self.oidc.audience,
        }


# Environment variable -> (section, field). Empty values are ignored.
ENV_OVERRIDES: dict[str, tuple[str, str]] = {
    "RISKGATE_GCP_PROJECT": ("gcp", "project_id"),
    "RISKGATE_GCP_REGION": ("gcp", "region"),
    "RISKGATE_LEDGER_URL": ("urls", "ledger_production"),
    "RISKGATE_OPS_URL": ("urls", "ops"),
}


_SECTIONS: dict[str, type] = {
    "gitlab": GitLabConfig,
    "gcp": GcpConfig,
    "services": ServicesConfig,
    "urls": UrlsConfig,
    "oidc": OidcConfig,
}


def load_config(path: str | Path = DEFAULT_CONFIG_PATH, env: Mapping[str, str] | None = None) -> Config:
    """Load the config file (defaults if it does not exist) and apply environment overrides."""
    file = Path(path)
    config = _parse(_read(file), str(file)) if file.exists() else Config()
    return apply_env_overrides(config, os.environ if env is None else env)


def apply_env_overrides(config: Config, env: Mapping[str, str]) -> Config:
    for var, (section, name) in ENV_OVERRIDES.items():
        value = env.get(var, "").strip()
        if value:
            config = replace(config, **{section: replace(getattr(config, section), **{name: value})})
    return config


def _read(file: Path) -> Any:
    try:
        return yaml.safe_load(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{file}: cannot load config: {exc}") from exc


def _parse(raw: Any, source: str) -> Config:
    if raw is None:
        return Config()
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: expected a mapping at the top level")
    version = raw.get("version", 1)
    if version != 1 or isinstance(version, bool):
        raise ConfigError(f"{source}: unsupported config version {version!r}; expected 1")
    _warn_unknown(raw, {"version", *_SECTIONS}, source)
    sections = {
        name: _section(section_type, raw[name], f"{source}: {name}")
        for name, section_type in _SECTIONS.items()
        if name in raw
    }
    return Config(**sections)


def _section(section_type: type, raw: Any, where: str) -> Any:
    if raw is None:
        return section_type()
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping")
    known = {spec.name: spec for spec in fields(section_type)}
    _warn_unknown(raw, set(known), where)
    values = {
        name: _coerce(raw[name], spec.type, f"{where}.{name}") for name, spec in known.items() if name in raw
    }
    return section_type(**values)


def _coerce(value: Any, annotation: Any, where: str) -> Any:
    if annotation in (bool, "bool"):
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise ConfigError(f"{where}: expected true or false, got {value!r}")
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise ConfigError(f"{where}: expected a string, got {value!r}")
    return str(value)


def _warn_unknown(raw: Mapping[str, Any], known: set[str], where: str) -> None:
    for key in raw:
        if key not in known:
            log.warning("%s: ignoring unknown config key %r", where, key)
