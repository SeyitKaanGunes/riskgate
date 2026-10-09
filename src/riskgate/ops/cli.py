"""riskgate-ops: Cloud Run deploys, traffic shifts, canary analysis, promotion, rollback and the MCP server.

Results go to stdout as JSON (``token`` prints the bare token); logs go to stderr. Exit codes: 0 success,
1 failure, 2 usage error; ``analyze`` exits 3 for a degraded canary and 4 for an inconclusive one.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

from riskgate.config import DEFAULT_CONFIG_PATH, Config, ConfigError, load_config
from riskgate.ops import canary, gcp
from riskgate.policy import DEFAULT_POLICY_PATH, PolicyError, load_policy

log = logging.getLogger("riskgate.ops")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DEGRADED = 3
EXIT_INCONCLUSIVE = 4
VERDICT_EXIT_CODES = {"healthy": EXIT_OK, "degraded": EXIT_DEGRADED, "inconclusive": EXIT_INCONCLUSIVE}
# Cloud Run metrics become visible up to ~3 minutes late; the metrics window reaches back that much further.
METRICS_LAG_MINUTES = 3
DEFAULT_BAKE_MINUTES = 5
DEFAULT_SMOKE_PATHS = "/health,/version"
ROLLOUT_KEYS = ("max_error_ratio", "max_p95_ms", "min_requests", "synthetic_rps")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

Handler = Callable[[argparse.Namespace, bool], int]


def make_cloud_run(config: Config, dry_run: bool) -> gcp.CloudRun:
    """The Cloud Run backend used by the commands (tests replace this factory)."""
    return gcp.CloudRun(config, dry_run=dry_run)


def make_http_client() -> httpx.Client:
    """The HTTP client for synthetic load and smoke checks (tests replace this factory)."""
    return httpx.Client(timeout=canary.REQUEST_TIMEOUT_SECONDS, headers={"User-Agent": canary.USER_AGENT})


# --------------------------------------------------------------------------- argument types and files


def _env_var(text: str) -> tuple[str, str]:
    name, sep, value = text.partition("=")
    if not sep or not _ENV_NAME_RE.match(name):
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE with a valid variable name, got {text!r}")
    return name, value


def _revision(text: str) -> str:
    try:
        return gcp.check_name(text)
    except gcp.GcpError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _percent(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer percent, got {text!r}") from None
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError(f"percent must be in [0, 100], got {value}")
    return value


def _paths(text: str) -> list[str]:
    paths = [item.strip() for item in text.split(",") if item.strip()]
    if not paths:
        raise argparse.ArgumentTypeError("expected a comma-separated list of paths")
    return paths


def write_dotenv(path: str | Path, values: Mapping[str, str]) -> None:
    """Write ``NAME=value`` lines (no quotes) for a GitLab ``artifacts:reports:dotenv`` file."""
    lines = []
    for name, value in values.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"dotenv value of {name} must be a single line")
        lines.append(f"{name}={value}\n")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(lines), encoding="utf-8", newline="\n")


def write_json(path: str | Path, data: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def read_rollout(path: str | Path) -> dict[str, Any]:
    """Read a rollout plan: ``rollout.json`` itself, or a decision JSON that contains one under ``rollout``."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON: {exc}") from exc
    plan = document.get("rollout", document) if isinstance(document, dict) else None
    if not isinstance(plan, dict):
        raise ValueError(f"{path}: expected a JSON object with the rollout plan")
    missing = [key for key in ROLLOUT_KEYS if key not in plan]
    if missing:
        raise ValueError(f"{path}: the rollout plan lacks {', '.join(missing)}")
    return plan


def deploy_dotenv(result: Mapping[str, Any]) -> dict[str, str]:
    """The dotenv variables later jobs need after a deploy."""
    return {
        "RISKGATE_REVISION": result["revision"],
        "RISKGATE_REVISION_URL": result.get("tag_url") or result["url"],
        "RISKGATE_SERVICE_URL": result["url"],
        gcp.STABLE_REVISION_ENV: result.get("previous_stable") or "",
    }


def _emit(data: Any) -> None:
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


# --------------------------------------------------------------------------- commands


def cmd_deploy(args: argparse.Namespace, dry_run: bool) -> int:
    cloud = make_cloud_run(load_config(args.config), dry_run)
    result = cloud.deploy_revision(
        args.env,
        args.image,
        tag=gcp.CANARY_TAG if args.canary else None,
        no_traffic=args.canary,
        env_vars=dict(args.env_var),
        revision_suffix=args.revision_suffix,
    )
    if args.dotenv:
        write_dotenv(args.dotenv, deploy_dotenv(result))
    _emit(result)
    return EXIT_OK


def cmd_shift(args: argparse.Namespace, dry_run: bool) -> int:
    _emit(
        make_cloud_run(load_config(args.config), dry_run).shift_traffic(args.env, args.revision, args.percent)
    )
    return EXIT_OK


def cmd_promote(args: argparse.Namespace, dry_run: bool) -> int:
    _emit(make_cloud_run(load_config(args.config), dry_run).promote(args.env, args.revision))
    return EXIT_OK


def cmd_rollback(args: argparse.Namespace, dry_run: bool) -> int:
    _emit(make_cloud_run(load_config(args.config), dry_run).rollback(args.env, args.to_revision))
    return EXIT_OK


def _monitoring_metrics(args: argparse.Namespace, dry_run: bool, minutes: int) -> dict[str, Any] | None:
    if dry_run:
        log.info("dry-run: Cloud Monitoring is not queried; judging on synthetic load only")
        return None
    cloud = make_cloud_run(load_config(args.config), dry_run)
    try:
        return cloud.revision_metrics(args.env, args.revision, minutes + METRICS_LAG_MINUTES)
    except gcp.GcpError as exc:
        log.warning("Cloud Monitoring unavailable, judging on synthetic load only: %s", exc)
        return None


def cmd_analyze(args: argparse.Namespace, dry_run: bool) -> int:
    rollout = read_rollout(args.rollout)
    minutes = args.minutes or int(rollout.get("bake_minutes") or DEFAULT_BAKE_MINUTES)
    paths = args.paths or list(load_policy(args.policy).slo.smoke_paths)
    seconds = args.load_seconds if args.load_seconds is not None else minutes * 60
    log.info(
        "baking %s for %d minute(s): %s rps on %s", args.revision, minutes, rollout["synthetic_rps"], paths
    )
    with make_http_client() as client:
        load = canary.run_synthetic_load(args.url, paths, float(rollout["synthetic_rps"]), seconds, client)
    metrics = _monitoring_metrics(args, dry_run, minutes)
    verdict = canary.judge(load, metrics, rollout)
    analysis = {
        "schema": "riskgate.canary-analysis/v1",
        "env": args.env,
        "revision": args.revision,
        "url": args.url,
        "paths": paths,
        "window_minutes": minutes,
        "load_seconds": seconds,
        "thresholds": {key: rollout[key] for key in ("max_error_ratio", "max_p95_ms", "min_requests")},
        "synthetic": load.to_dict(),
        "metrics": metrics,
        "verdict": verdict.to_dict(),
        "dry_run": dry_run,
    }
    if args.out:
        write_json(args.out, analysis)
    _emit(analysis)
    log.info("canary %s is %s: %s", args.revision, verdict.status, "; ".join(verdict.reasons))
    return VERDICT_EXIT_CODES[verdict.status]


def cmd_smoke(args: argparse.Namespace, dry_run: bool) -> int:
    with make_http_client() as client:
        checks = canary.smoke_check(
            args.url, args.paths, client=client, attempts=args.attempts, delay=args.retry_delay
        )
    ok = all(check["ok"] for check in checks)
    _emit({"url": args.url, "ok": ok, "checks": checks})
    for check in checks:
        if not check["ok"]:
            log.error("smoke check failed: %s answered %s", check["url"], check["status"] or "no response")
    return EXIT_OK if ok else EXIT_ERROR


def cmd_token(args: argparse.Namespace, dry_run: bool) -> int:
    token = gcp.access_token(dry_run=dry_run)
    if token:
        sys.stdout.write(token + "\n")
    return EXIT_OK


def cmd_serve_mcp(args: argparse.Namespace, dry_run: bool) -> int:
    from riskgate.ops import mcp_server

    settings = mcp_server.OpsSettings.from_env(
        config_path=args.config, policy_path=args.policy, dry_run=dry_run
    )
    mcp_server.serve(settings)
    return EXIT_OK


# --------------------------------------------------------------------------- parser and entry point


def _common_options(*, with_defaults: bool) -> argparse.ArgumentParser:
    """Global options. The subcommands accept them too, with suppressed defaults so they never reset a value
    given before the subcommand. Each parser needs its own instance: ``set_defaults`` mutates shared actions."""

    def default(value: Any) -> Any:
        return value if with_defaults else argparse.SUPPRESS

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=default(DEFAULT_CONFIG_PATH), help="RiskGate config file")
    common.add_argument("--policy", default=default(DEFAULT_POLICY_PATH), help="RiskGate policy file")
    common.add_argument(
        "--dry-run",
        action="store_true",
        default=default(False),
        help="make no Google Cloud calls; print the intended actions (also RISKGATE_DRY_RUN=1)",
    )
    common.add_argument("-v", "--verbose", action="store_true", default=default(False), help="debug logging")
    return common


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="riskgate-ops",
        description=__doc__.splitlines()[0],
        parents=[_common_options(with_defaults=True)],
    )
    sub_options = _common_options(with_defaults=False)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, handler: Handler, help_text: str) -> argparse.ArgumentParser:
        sub_parser = sub.add_parser(name, parents=[sub_options], help=help_text, description=help_text)
        sub_parser.set_defaults(handler=handler)
        return sub_parser

    envs = list(gcp.ENVIRONMENTS)
    deploy = command("deploy", cmd_deploy, "Deploy an image as a new Cloud Run revision.")
    deploy.add_argument("--env", required=True, choices=envs)
    deploy.add_argument("--image", required=True, help="image reference, preferably by digest")
    deploy.add_argument(
        "--canary", action="store_true", help="tag the revision 'canary' and give it no traffic"
    )
    deploy.add_argument("--env-var", action="append", default=[], type=_env_var, metavar="NAME=VALUE")
    deploy.add_argument("--revision-suffix", help="revision name suffix (default: a UTC timestamp)")
    deploy.add_argument("--dotenv", metavar="FILE", help="write RISKGATE_REVISION and friends to this file")

    shift = command("shift", cmd_shift, "Give a revision a percentage of traffic.")
    shift.add_argument("--env", required=True, choices=envs)
    shift.add_argument("--revision", required=True, type=_revision)
    shift.add_argument("--percent", required=True, type=_percent)

    analyze = command("analyze", cmd_analyze, "Bake a canary under synthetic load and judge it.")
    analyze.add_argument("--env", required=True, choices=envs)
    analyze.add_argument("--revision", required=True, type=_revision)
    analyze.add_argument(
        "--url", required=True, help="URL the synthetic load targets (e.g. the canary tag URL)"
    )
    analyze.add_argument("--rollout", required=True, metavar="FILE", help="rollout.json (or a decision JSON)")
    analyze.add_argument(
        "--minutes", type=int, help="bake window in minutes (default: the plan's bake_minutes)"
    )
    analyze.add_argument(
        "--load-seconds", type=float, help="synthetic load duration (default: the bake window)"
    )
    analyze.add_argument(
        "--paths", type=_paths, help="comma-separated paths (default: the policy's smoke paths)"
    )
    analyze.add_argument("--out", metavar="FILE", help="write the analysis JSON here")

    promote = command("promote", cmd_promote, "Send all traffic to a revision and drop the canary tag.")
    promote.add_argument("--env", required=True, choices=envs)
    promote.add_argument("--revision", required=True, type=_revision)

    rollback = command("rollback", cmd_rollback, "Send all traffic back to the stable revision.")
    rollback.add_argument("--env", required=True, choices=envs)
    rollback.add_argument(
        "--to-revision", type=_revision, help=f"target (default: ${gcp.STABLE_REVISION_ENV})"
    )

    smoke = command("smoke", cmd_smoke, "Check that a URL answers 2xx on the given paths.")
    smoke.add_argument("--url", required=True)
    smoke.add_argument("--paths", type=_paths, default=_paths(DEFAULT_SMOKE_PATHS))
    smoke.add_argument("--attempts", type=int, default=3)
    smoke.add_argument("--retry-delay", type=float, default=2.0, metavar="SECONDS")

    command("token", cmd_token, "Print a Google access token from Application Default Credentials.")
    command("serve-mcp", cmd_serve_mcp, "Run the riskgate-ops MCP server on $PORT.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    dry_run = args.dry_run or os.environ.get("RISKGATE_DRY_RUN") == "1"
    try:
        return args.handler(args, dry_run)
    except (gcp.GcpError, ConfigError, PolicyError, ValueError, OSError) as exc:
        log.error("%s failed: %s", args.command, exc)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
