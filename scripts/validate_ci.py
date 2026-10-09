#!/usr/bin/env python3
"""Validate RiskGate's GitLab CI configuration offline (CI job ``ci:validate``).

``.gitlab-ci.yml``, every ``ci/*.yml`` and one rendered rollout child pipeline per promotion mode are
validated against the vendored GitLab CI JSON schema (``tools/schemas/gitlab-ci.json``). Then come the
checks the schema cannot express:

- every ``needs`` names a job that exists in the same or an earlier stage (jobs that only templates define
  must be ``optional: true``), and every cross-pipeline ``needs`` of a child names a parent job;
- every job's stage is declared, every job without a template behind it has ``script`` or ``trigger``, and
  trigger jobs only use the keywords GitLab allows on them;
- ``extends``, ``!reference`` and ``include: local`` targets exist;
- no ``rules:if`` reads a variable that only a dotenv report provides (GitLab ignores those in rules);
- every image and service is pinned to a version tag (never ``latest``) or a digest;
- every ``scripts/ci/*.sh`` exists when a job runs it, starts with ``#!/bin/sh`` and uses LF line endings,
  and the CI YAML files use LF line endings too.

Template, remote, component and project includes are not fetched: jobs defined only there are unknown.

Usage: python scripts/validate_ci.py [--root DIR] [--schema FILE]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft7Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
MAIN_CONFIG = ".gitlab-ci.yml"
CI_DIR = "ci"
SCRIPTS_DIR = "scripts/ci"
SCHEMA = "tools/schemas/gitlab-ci.json"

GLOBAL_KEYWORDS = frozenset(
    {
        "after_script",
        "before_script",
        "cache",
        "default",
        "image",
        "include",
        "services",
        "spec",
        "stages",
        "variables",
        "workflow",
    }
)
DEFAULT_STAGES = (".pre", "build", "test", "deploy", ".post")
IMPLICIT_STAGES = (".pre", ".post")
SCRIPT_KEYS = ("before_script", "script", "after_script")
RUNNABLE_KEYS = ("script", "run", "trigger")
# The only keywords GitLab accepts on a job with `trigger` (docs: ci/yaml, "trigger").
TRIGGER_JOB_KEYS = frozenset(
    {
        "allow_failure",
        "environment",
        "extends",
        "needs",
        "only",
        "except",
        "parallel",
        "resource_group",
        "rules",
        "stage",
        "trigger",
        "variables",
        "when",
    }
)
MAX_REFERENCE_DEPTH = 10  # GitLab's nesting limit for !reference

# Variables written by dotenv reports of the RiskGate CLIs and scripts, which the YAML cannot show:
# riskgate gate (riskgate.env), riskgate release-prep (release.env), riskgate-ops deploy (--dotenv) and
# scripts/ci/build_image.sh (build.env). config:export and inline `printf ... > file.env` lines are
# discovered from the configuration itself.
KNOWN_DOTENV_VARIABLES = frozenset(
    {
        "RISKGATE_SCORE",
        "RISKGATE_AUTONOMY",
        "RISKGATE_CANARY_PERCENT",
        "RISKGATE_BAKE_MINUTES",
        "RISKGATE_MAX_ERROR_RATIO",
        "RISKGATE_PROMOTION",
        "RISKGATE_VERSION",
        "RISKGATE_TAG",
        "RISKGATE_REVISION",
        "RISKGATE_REVISION_URL",
        "RISKGATE_SERVICE_URL",
        "RISKGATE_STABLE_REVISION",
        "RISKGATE_IMAGE",
        "RISKGATE_IMAGE_DIGEST",
    }
)

_SAMPLE_ROLLOUT = {
    "canary_percent": 40,
    "bake_minutes": 6,
    "max_error_ratio": 0.0408,
    "max_p95_ms": 1200,
    "min_requests": 30,
    "synthetic_rps": 2.0,
}
_SAMPLE_PLAN = {
    "mr_iid": 12,
    "issue_iid": 7,
    "score": 0.231,
    "gcp_enabled": True,
    "chaos_fault_rate": None,
    "image": "us-central1-docker.pkg.dev/riskgate-demo/riskgate/riskgate@sha256:" + "0" * 64,
    "version": "1.2.0",
}
# One plan per shape of the generated child pipeline.
SAMPLE_PLANS: dict[str, dict[str, Any]] = {
    "auto": {**_SAMPLE_PLAN, "autonomy": "hands-off", "rollout": {**_SAMPLE_ROLLOUT, "promotion": "auto"}},
    "manual": {
        **_SAMPLE_PLAN,
        "autonomy": "supervised",
        "score": 0.52,
        "chaos_fault_rate": 0.5,
        "rollout": {**_SAMPLE_ROLLOUT, "promotion": "manual"},
    },
    "manual_all": {
        **_SAMPLE_PLAN,
        "autonomy": "assisted",
        "score": 0.81,
        "mr_iid": None,
        "rollout": {**_SAMPLE_ROLLOUT, "promotion": "manual_all"},
    },
    "skipped": {
        **_SAMPLE_PLAN,
        "autonomy": "supervised",
        "gcp_enabled": False,
        "rollout": dict(_SAMPLE_ROLLOUT),
    },
}

_VARIABLE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
_DOTENV_ASSIGNMENT = re.compile(r"\b([A-Z_][A-Z0-9_]*)=")
_CI_SCRIPT = re.compile(r"(?<![\w./-])(scripts/ci/[\w.-]+\.sh)\b")


# --------------------------------------------------------------------------- YAML with !reference


class Reference(list):
    """A ``!reference [job, key, ...]`` tag, kept as its path (the schema treats it as a string array)."""


class CiLoader(yaml.SafeLoader):
    """SafeLoader that understands GitLab's ``!reference`` tag."""


def _construct_reference(loader: CiLoader, node: yaml.SequenceNode) -> Reference:
    return Reference(loader.construct_sequence(node))


CiLoader.add_constructor("!reference", _construct_reference)


def parse_yaml(text: str) -> Any:
    return yaml.load(text, Loader=CiLoader)  # noqa: S506 - CiLoader is a SafeLoader plus !reference


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """GitLab's merge for includes and ``extends``: mappings merge recursively, anything else is replaced."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


# --------------------------------------------------------------------------- configuration model


@dataclass
class CiConfig:
    """A configuration with its local includes merged in."""

    source: str
    data: dict[str, Any]
    external_includes: bool  # template, remote, component or project includes (not resolved here)

    @property
    def stages(self) -> list[str]:
        declared = self.data.get("stages")
        if not isinstance(declared, list):
            return list(DEFAULT_STAGES)
        first, last = IMPLICIT_STAGES
        return [first, *(stage for stage in declared if stage not in IMPLICIT_STAGES), last]

    def job_names(self) -> list[str]:
        return [
            name
            for name, value in self.data.items()
            if name not in GLOBAL_KEYWORDS and isinstance(value, Mapping) and not name.startswith(".")
        ]


class Problems:
    """Collects ``source: message`` lines."""

    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, source: str, message: str) -> None:
        self.items.append(f"{source}: {message}")


def include_entries(value: Any) -> list[dict[str, Any]]:
    """Normalize the ``include`` keyword to a list of mappings."""
    if value is None:
        return []
    entries = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, str):
            entries.append({"remote": item} if item.startswith(("http://", "https://")) else {"local": item})
        elif isinstance(item, Mapping):
            entries.append(dict(item))
    return entries


def load_config(path: Path, root: Path, problems: Problems, *, document: Any = None) -> CiConfig:
    """Load ``path`` (or an already parsed ``document`` named after it) and merge its local includes."""
    source = path.relative_to(root).as_posix() if path.is_absolute() else path.as_posix()
    data, external = _load_merged(path, root, problems, document, seen=())
    return CiConfig(source, data, external)


def _load_merged(
    path: Path, root: Path, problems: Problems, document: Any, seen: tuple[Path, ...]
) -> tuple[dict[str, Any], bool]:
    source = path.as_posix()
    if document is None:
        try:
            document = parse_yaml((root / path).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            problems.add(source, f"cannot load: {exc}")
            return {}, False
    if not isinstance(document, Mapping):
        problems.add(source, "the configuration must be a mapping")
        return {}, False
    merged: dict[str, Any] = {}
    external = False
    for entry in include_entries(document.get("include")):
        local = entry.get("local")
        if not isinstance(local, str):
            external = True
            continue
        for included in _local_paths(local, root):
            if included in seen:
                problems.add(source, f"include cycle through {included.as_posix()}")
                continue
            if not (root / included).is_file():
                problems.add(source, f"include: local file {local!r} does not exist")
                continue
            data, nested_external = _load_merged(included, root, problems, None, (*seen, path))
            merged = deep_merge(merged, data)
            external = external or nested_external
    own = {key: value for key, value in document.items() if key != "include"}
    return deep_merge(merged, own), external


def _local_paths(local: str, root: Path) -> list[Path]:
    relative = local.lstrip("/")
    if "*" in relative:
        return sorted(path.relative_to(root) for path in root.glob(relative))
    return [Path(relative)]


def resolve_reference(reference: Reference, config: CiConfig) -> Any:
    """The value a ``!reference`` points at; raises KeyError with the missing path."""
    node: Any = config.data
    for segment in reference:
        if not isinstance(node, Mapping) or segment not in node:
            raise KeyError("/".join(map(str, reference)))
        node = node[segment]
    return node


def resolve_job(
    name: str, config: CiConfig, problems: Problems, chain: tuple[str, ...] = ()
) -> dict[str, Any]:
    """A job with its ``extends`` chain merged in (parents first, later parents win)."""
    job = config.data.get(name)
    if not isinstance(job, Mapping):
        return {}
    parents = job.get("extends") or []
    merged: dict[str, Any] = {}
    for parent in [parents] if isinstance(parents, str) else parents:
        if parent in chain or parent == name:
            problems.add(config.source, f"{name}: extends cycle through {parent!r}")
        elif not isinstance(config.data.get(parent), Mapping):
            problems.add(config.source, f"{name}: extends unknown job {parent!r}")
        else:
            merged = deep_merge(merged, resolve_job(parent, config, problems, (*chain, name)))
    return deep_merge(merged, {key: value for key, value in job.items() if key != "extends"})


def expand_list(value: Any, config: CiConfig, problems: Problems, where: str, depth: int = 0) -> list[Any]:
    """Flatten a list keyword (script, rules, ...) and resolve ``!reference`` entries in it."""
    if value is None:
        return []
    if isinstance(value, Reference):
        if depth >= MAX_REFERENCE_DEPTH:
            problems.add(config.source, f"{where}: !reference nesting is deeper than {MAX_REFERENCE_DEPTH}")
            return []
        try:
            target = resolve_reference(value, config)
        except KeyError as exc:
            problems.add(config.source, f"{where}: !reference to a missing key {exc.args[0]}")
            return []
        return expand_list(target, config, problems, where, depth + 1)
    if not isinstance(value, list):
        return [value]
    items: list[Any] = []
    for item in value:
        if isinstance(item, list):
            items.extend(expand_list(item, config, problems, where, depth))
        else:
            items.append(item)
    return items


# --------------------------------------------------------------------------- checks


def schema_problems(document: Any, validator: Draft7Validator, source: str, problems: Problems) -> None:
    for error in sorted(validator.iter_errors(document), key=lambda e: [str(p) for p in e.absolute_path]):
        location = "/".join(str(part) for part in error.absolute_path) or "(root)"
        problems.add(source, f"schema: {location}: {error.message[:300]}")


@dataclass
class ResolvedJob:
    name: str
    body: dict[str, Any]

    @property
    def runnable(self) -> bool:
        return any(key in self.body for key in RUNNABLE_KEYS)


def resolved_jobs(config: CiConfig, problems: Problems) -> dict[str, ResolvedJob]:
    return {name: ResolvedJob(name, resolve_job(name, config, problems)) for name in config.job_names()}


def job_stage(job: ResolvedJob) -> str | None:
    """The job's stage, or None for a partial override of a template job that sets no stage."""
    stage = job.body.get("stage")
    if isinstance(stage, str):
        return stage
    return "test" if job.runnable else None


def check_jobs(config: CiConfig, jobs: Mapping[str, ResolvedJob], problems: Problems) -> None:
    stages = config.stages
    for job in jobs.values():
        if not job.runnable and not config.external_includes:
            problems.add(config.source, f"{job.name}: has no script, run or trigger")
        if "trigger" in job.body:
            for key in sorted(set(job.body) - TRIGGER_JOB_KEYS):
                problems.add(config.source, f"{job.name}: trigger jobs cannot use {key!r}")
        stage = job_stage(job)
        if stage is not None and stage not in stages:
            problems.add(config.source, f"{job.name}: stage {stage!r} is not declared in stages")


def check_needs(
    config: CiConfig,
    jobs: Mapping[str, ResolvedJob],
    problems: Problems,
    parent_jobs: frozenset[str] | None = None,
) -> None:
    stages = config.stages
    for job in jobs.values():
        needs = job.body.get("needs")
        for need in needs if isinstance(needs, list) else []:
            target, optional, pipeline = _need_parts(need)
            if target is None:
                continue
            if pipeline is not None:
                if parent_jobs is None:
                    problems.add(
                        config.source, f"{job.name}: needs:pipeline is only expected in child pipelines"
                    )
                elif target not in parent_jobs:
                    problems.add(
                        config.source, f"{job.name}: needs parent job {target!r}, which does not exist"
                    )
                continue
            if target not in jobs:
                if not optional:
                    problems.add(
                        config.source,
                        f"{job.name}: needs unknown job {target!r} (use optional: true "
                        "only for jobs that templates or rules may leave out)",
                    )
                continue
            own, needed = job_stage(job), job_stage(jobs[target])
            if own in stages and needed in stages and stages.index(needed) > stages.index(own):
                problems.add(config.source, f"{job.name}: needs {target!r} from the later stage {needed!r}")


def _need_parts(need: Any) -> tuple[str | None, bool, str | None]:
    if isinstance(need, str):
        return need, False, None
    if isinstance(need, Mapping) and isinstance(need.get("job"), str) and "project" not in need:
        return need["job"], bool(need.get("optional")), need.get("pipeline")
    return None, False, None


def script_lines(
    config: CiConfig, jobs: Mapping[str, ResolvedJob], problems: Problems
) -> dict[str, list[str]]:
    """Each job's before_script, script and after_script lines, with ``!reference`` entries resolved."""
    lines: dict[str, list[str]] = {}
    for job in jobs.values():
        lines[job.name] = [
            line
            for key in SCRIPT_KEYS
            for line in expand_list(job.body.get(key), config, problems, f"{job.name}.{key}")
            if isinstance(line, str)
        ]
    return lines


def dotenv_variables(jobs: Mapping[str, ResolvedJob], scripts: Mapping[str, list[str]]) -> set[str]:
    """Variables that dotenv reports provide: known CLI outputs, config:export and inline writes."""
    from riskgate.config import Config
    from riskgate.pipeline_gen import CONFIG_DOTENV_EXCLUDED, WIF_AUDIENCE_VARIABLE

    names = set(KNOWN_DOTENV_VARIABLES) | {WIF_AUDIENCE_VARIABLE}
    names.update(Config().export_env().keys() - CONFIG_DOTENV_EXCLUDED)
    for job in jobs.values():
        artifacts = job.body.get("artifacts")
        reports = artifacts.get("reports") if isinstance(artifacts, Mapping) else None
        files = reports.get("dotenv") if isinstance(reports, Mapping) else None
        targets = [files] if isinstance(files, str) else list(files or [])
        for line in scripts[job.name]:
            if any(re.search(rf">>?\s*{re.escape(target)}\b", line) for target in targets):
                names.update(_DOTENV_ASSIGNMENT.findall(line))
    return names


def check_rules_variables(
    config: CiConfig, jobs: Mapping[str, ResolvedJob], dotenv: set[str], problems: Problems
) -> None:
    sources: list[tuple[str, Any]] = [(job.name, job.body.get("rules")) for job in jobs.values()]
    workflow = config.data.get("workflow")
    if isinstance(workflow, Mapping):
        sources.append(("workflow", workflow.get("rules")))
    for where, rules in sources:
        for rule in expand_list(rules, config, problems, f"{where}.rules"):
            condition = rule.get("if") if isinstance(rule, Mapping) else None
            if not isinstance(condition, str):
                continue
            for name in sorted(set(_VARIABLE.findall(condition)) & dotenv):
                problems.add(
                    config.source, f"{where}: rules:if reads {name}, which only a dotenv report sets"
                )


def check_images(config: CiConfig, jobs: Mapping[str, ResolvedJob], problems: Problems) -> None:
    global_vars = _string_variables(config.data.get("variables"))
    default = config.data.get("default") if isinstance(config.data.get("default"), Mapping) else {}
    holders: list[tuple[str, Mapping[str, Any], dict[str, str]]] = [
        ("(global)", config.data, global_vars),
        ("default", default, global_vars),
    ]
    holders += [
        (job.name, job.body, {**global_vars, **_string_variables(job.body.get("variables"))})
        for job in jobs.values()
    ]
    for where, holder, variables in holders:
        for reference in _image_references(holder):
            problem = image_problem(_expand(reference, variables))
            if problem:
                problems.add(config.source, f"{where}: image {reference!r} {problem}")


def _string_variables(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for key, item in value.items():
        if isinstance(item, Mapping):
            item = item.get("value")
        if isinstance(item, str | int | float):
            result[str(key)] = str(item)
    return result


def _image_references(holder: Mapping[str, Any]) -> Iterator[str]:
    image = holder.get("image")
    if isinstance(image, Mapping):
        image = image.get("name")
    if isinstance(image, str):
        yield image
    services = holder.get("services")
    for service in services if isinstance(services, list) else []:
        name = service.get("name") if isinstance(service, Mapping) else service
        if isinstance(name, str):
            yield name


def _expand(text: str, variables: Mapping[str, str]) -> str:
    return _VARIABLE.sub(lambda m: variables.get(m.group(1), m.group(0)), text)


def image_problem(reference: str) -> str | None:
    """Why an image reference is not pinned, or None if it is."""
    if "$" in reference:
        return "uses a variable that the YAML does not define"
    if "@sha256:" in reference:
        return None
    name = reference.rsplit("/", 1)[-1]
    if ":" not in name:
        return "has no tag (pin a version)"
    if name.rsplit(":", 1)[1] in {"", "latest"}:
        return "uses the latest tag (pin a version)"
    return None


def check_scripts(config: CiConfig, scripts: Mapping[str, list[str]], root: Path, problems: Problems) -> None:
    for name, lines in scripts.items():
        for path in (path for line in lines for path in _CI_SCRIPT.findall(line)):
            if not (root / path).is_file():
                problems.add(config.source, f"{name}: runs {path}, which does not exist")


def check_shell_scripts(root: Path, problems: Problems) -> None:
    for script in sorted((root / SCRIPTS_DIR).glob("*.sh")):
        data = script.read_bytes()
        source = script.relative_to(root).as_posix()
        if not data.startswith(b"#!/bin/sh\n"):
            problems.add(source, "must start with #!/bin/sh (POSIX sh, LF)")
        if b"\r\n" in data:
            problems.add(source, "uses CRLF line endings; CI runs it on Linux")


def check_line_endings(paths: list[Path], root: Path, problems: Problems) -> None:
    for path in paths:
        if b"\r\n" in (root / path).read_bytes():
            problems.add(path.as_posix(), "uses CRLF line endings")


def check_config(
    config: CiConfig, root: Path, problems: Problems, parent_jobs: frozenset[str] | None = None
) -> dict[str, ResolvedJob]:
    """Every semantic check on one (merged) configuration; returns its resolved jobs."""
    jobs = resolved_jobs(config, problems)
    scripts = script_lines(config, jobs, problems)
    check_jobs(config, jobs, problems)
    check_needs(config, jobs, problems, parent_jobs)
    check_rules_variables(config, jobs, dotenv_variables(jobs, scripts), problems)
    check_images(config, jobs, problems)
    check_scripts(config, scripts, root, problems)
    return jobs


# --------------------------------------------------------------------------- driver


def ci_files(root: Path) -> list[Path]:
    return [Path(MAIN_CONFIG), *sorted(path.relative_to(root) for path in (root / CI_DIR).glob("*.yml"))]


def validate_repository(root: Path, schema_path: Path) -> list[str]:
    """Run every check on the repository at ``root``; returns the problems found."""
    problems = Problems()
    validator = Draft7Validator(json.loads(schema_path.read_text(encoding="utf-8")))
    files = ci_files(root)
    check_line_endings(files, root, problems)
    for path in files:
        try:
            document = parse_yaml((root / path).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            problems.add(path.as_posix(), f"cannot load: {exc}")
            continue
        schema_problems(document, validator, path.as_posix(), problems)

    parent = load_config(Path(MAIN_CONFIG), root, problems)
    parent_jobs = frozenset(check_config(parent, root, problems))
    check_shell_scripts(root, problems)

    from riskgate.pipeline_gen import render_child_pipeline

    for mode, plan in SAMPLE_PLANS.items():
        source = f"child pipeline ({mode})"
        document = parse_yaml(render_child_pipeline(plan))
        schema_problems(document, validator, source, problems)
        child = load_config(Path(source), root, problems, document=document)
        check_config(child, root, problems, parent_jobs)
    return problems.items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)"
    )
    parser.add_argument("--schema", type=Path, help=f"GitLab CI JSON schema (default: <root>/{SCHEMA})")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if str(root / "src") not in sys.path:
        sys.path.insert(0, str(root / "src"))
    problems = validate_repository(root, args.schema or root / SCHEMA)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"ci:validate: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print(f"ci:validate: OK ({len(ci_files(root))} files, {len(SAMPLE_PLANS)} child pipelines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
