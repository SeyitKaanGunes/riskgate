"""Runtime settings of the Autonomy Ledger, read from ``RISKGATE_*`` environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from riskgate import __version__
from riskgate.auth import DEFAULT_ISSUER


def _csv(value: str | None) -> frozenset[str]:
    return frozenset(item.strip() for item in (value or "").split(",") if item.strip())


def _fault_rate(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        rate = float(value)
    except ValueError:
        raise ValueError(f"RISKGATE_FAULT_RATE must be a number in [0, 1], got {value!r}") from None
    if not 0.0 <= rate <= 1.0:
        raise ValueError(f"RISKGATE_FAULT_RATE must be in [0, 1], got {rate}")
    return rate


@dataclass(frozen=True)
class LedgerSettings:
    env: str = "local"
    version: str = __version__
    revision: str = "local"
    store: str = "memory"
    gcp_project: str | None = None
    fault_rate: float = 0.0
    fault_seed: str | None = None
    audience: str = "riskgate"
    issuer: str = DEFAULT_ISSUER
    allowed_project_ids: frozenset[str] = frozenset()
    static_tokens: frozenset[str] = frozenset()
    seed_demo: bool = False
    gitlab_url: str = "https://gitlab.com"
    flags_project_id: str | None = None
    unleash_instance_id: str | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> LedgerSettings:
        env = os.environ if environ is None else environ
        on_cloud_run = bool(env.get("K_SERVICE"))
        return cls(
            env=env.get("RISKGATE_ENV") or "local",
            version=env.get("RISKGATE_VERSION") or __version__,
            revision=env.get("K_REVISION") or "local",
            store=env.get("RISKGATE_STORE") or ("firestore" if on_cloud_run else "memory"),
            gcp_project=env.get("RISKGATE_GCP_PROJECT") or None,
            fault_rate=_fault_rate(env.get("RISKGATE_FAULT_RATE")),
            fault_seed=env.get("RISKGATE_FAULT_SEED") or None,
            audience=env.get("RISKGATE_OIDC_AUDIENCE") or "riskgate",
            issuer=env.get("RISKGATE_OIDC_ISSUER") or DEFAULT_ISSUER,
            allowed_project_ids=_csv(env.get("RISKGATE_ALLOWED_PROJECT_IDS")),
            static_tokens=_csv(env.get("RISKGATE_LEDGER_TOKENS")),
            seed_demo=env.get("RISKGATE_SEED_DEMO") == "1",
            gitlab_url=env.get("RISKGATE_GITLAB_URL") or "https://gitlab.com",
            flags_project_id=env.get("RISKGATE_GITLAB_PROJECT_ID") or None,
            unleash_instance_id=env.get("RISKGATE_UNLEASH_INSTANCE_ID") or None,
        )

    @property
    def flags_enabled(self) -> bool:
        return bool(self.flags_project_id and self.unleash_instance_id)
