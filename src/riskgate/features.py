"""Hard signals: turn a diff, scanner reports, coverage, SBOMs and area trust into normalized features.

Every feature has an unnormalized ``raw`` value (for humans) and a ``value`` in [0, 1] (for scoring).
Scanner findings are scoped to the change: a SAST finding counts only if it is in a changed file, a
dependency or image finding only if its package is new or changed (secrets always count). Findings
outside the change are counted in ``ignored_findings`` and shown in the report but do not move the score.
"""

from __future__ import annotations

import json
import logging
import math
import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from riskgate.areas import areas_of, normalize_path
from riskgate.diffutil import FileChange
from riskgate.policy import FEATURE_KEYS, SEVERITIES, SEVERITY_RANK, Policy, matches_any
from riskgate.supplychain import (
    Component,
    SbomDiff,
    diff_sbom,
    license_violations,
    normalize_package_name,
)

FEATURES_SCHEMA = "riskgate.features/v1"

DIFF_SIZE_SATURATION_LINES = 800
FILES_SATURATION = 25
NEW_DEPENDENCIES_SATURATION = 5
COVERAGE_DROP_SATURATION_PCT = 5.0
FIX_ATTEMPTS_SATURATION = 3
AREA_FAILURE_RATE_SATURATION = 0.5
# Mean of the Ledger's Beta(1, 9) prior: the failure rate assumed for an area without history.
PRIOR_FAILURE_RATE = 0.1
MAX_LISTED_COMPONENTS = 50

SECRET_DETECTION = "secret_detection"  # noqa: S105 - a scanner category, not a credential
CONTAINER_SCANNING = "container_scanning"
_CATEGORY_BY_FILENAME = {
    "gl-secret-detection-report.json": SECRET_DETECTION,
    "gl-sast-report.json": "sast",
    "gl-dependency-scanning-report.json": "dependency_scanning",
    "gl-container-scanning-report.json": CONTAINER_SCANNING,
    "gl-dast-report.json": "dast",
}

_TEST_DEFINITION = re.compile(r"\bdef\s+test_")
_ASSERTION = re.compile(r"^\s*(?:assert\b|self\.assert[A-Z_]\w*\s*\()")
_SKIP_MARKER = re.compile(r"pytest\.mark\.skip|pytest\.skip\(|@unittest\.skip")
_IMAGE_RECIPE = re.compile(r"(?:^|/)(?:docker|container)file(?:\.[^/]*)?$|\.(?:docker|container)file$", re.I)
_COBERTURA_LINE_RATE = re.compile(r"<coverage\b[^>]*?\sline-rate=[\"']([0-9.eE+-]+)[\"']")

log = logging.getLogger(__name__)


@dataclass
class FeatureInputs:
    changes: list[FileChange]
    reports: dict[str, dict] = field(default_factory=dict)  # filename -> parsed GitLab security report
    coverage_pct: float | None = None
    baseline_coverage_pct: float | None = None
    sbom: list[Component] | None = None
    baseline_sbom: list[Component] | None = None
    fix_attempts: int = 0
    area_trust: dict[str, dict] | None = None  # area -> {"successes", "failures", "failure_rate"}
    verified_revert: bool = False


@dataclass
class Features:
    raw: dict[str, float | int | None]
    values: dict[str, float]
    changed_files: list[str]
    areas: list[str]
    findings: list[dict]
    secrets_found: bool
    max_severity: str | None
    license_violations: list[dict]
    verified_revert: bool
    missing_inputs: list[str]
    new_components: list[str] = field(default_factory=list)
    ignored_findings: int = 0


# --------------------------------------------------------------------------- input loaders


def load_security_reports(dir: str | Path) -> dict[str, dict]:
    """Load ``gl-*-report.json`` and ``reports/*.json`` files that follow the GitLab security schema."""
    root = Path(dir)
    reports: dict[str, dict] = {}
    for file in sorted(root.glob("gl-*-report.json")) + sorted(root.glob("reports/*.json")):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.warning("ignoring unreadable report %s: %s", file, exc)
            continue
        if isinstance(data, dict) and isinstance(data.get("vulnerabilities"), list):
            reports[file.relative_to(root).as_posix()] = data
        else:
            log.debug("ignoring %s: not a GitLab security report", file)
    return reports


def coverage_from_cobertura(path: str | Path) -> float | None:
    """Line coverage in percent from a Cobertura XML file (root ``line-rate`` * 100), None if unavailable."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _COBERTURA_LINE_RATE.search(text)
    if match is None:
        return None
    try:
        rate = float(match.group(1))
    except ValueError:
        return None
    return round(rate * 100, 2) if math.isfinite(rate) else None


def area_trust_from_api(payload: Mapping[str, Any] | None) -> dict[str, dict] | None:
    """Convert a Ledger ``/api/trust`` response (``{"areas": [...]}``) into ``FeatureInputs.area_trust``."""
    if payload is None:
        return None
    entries = payload.get("areas")
    if not isinstance(entries, list):
        return None
    return {
        entry["area"]: {key: entry.get(key) for key in ("successes", "failures", "failure_rate")}
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("area"), str)
    }


# --------------------------------------------------------------------------- feature computation


class _FeatureTable:
    """Collects raw values and their [0, 1] normalization side by side."""

    def __init__(self) -> None:
        self.raw: dict[str, float | int | None] = {}
        self.values: dict[str, float] = {}

    def put(self, key: str, raw_value: float | int | None, value: float) -> None:
        self.raw[key] = raw_value
        self.values[key] = round(min(max(value, 0.0), 1.0), 4)


def compute_features(inputs: FeatureInputs, policy: Policy) -> Features:
    changes = inputs.changes
    changed_files = sorted({normalize_path(p) for change in changes for p in change.touched_paths})
    table = _FeatureTable()
    missing: list[str] = []

    lines = sum(len(change.added) + len(change.removed) for change in changes)
    table.put("diff_size", lines, math.log1p(lines) / math.log1p(DIFF_SIZE_SATURATION_LINES))
    table.put("files_changed", len(changes), len(changes) / FILES_SATURATION)

    sensitive = [path for path in changed_files if matches_any(path, policy.sensitive_paths)]
    sensitive_value = max(0.5, len(sensitive) / len(changed_files)) if sensitive else 0.0
    table.put("sensitive_paths", len(sensitive), sensitive_value)

    manifests = [path for path in changed_files if _is_manifest(path, policy.dependency_manifests)]
    table.put("dependency_changes", len(manifests), 1.0 if manifests else 0.0)

    sbom_diff = _sbom_diff(inputs, missing)
    new_count = len(sbom_diff.added) if sbom_diff else None
    table.put("new_dependencies", new_count, (new_count or 0) / NEW_DEPENDENCIES_SATURATION)

    if not inputs.reports:
        missing.append("security_reports")
    image_inputs_changed = bool(manifests) or any(_IMAGE_RECIPE.search(path) for path in changed_files)
    findings, ignored = _scoped_findings(inputs.reports, set(changed_files), sbom_diff, image_inputs_changed)
    severity_sum = sum(policy.severity_weights[finding["severity"]] for finding in findings)
    table.put("vulnerabilities", round(severity_sum, 4), severity_sum)

    missing_tests = _missing_tests(changes, changed_files, policy)
    table.put("missing_tests", missing_tests, missing_tests)
    weakened = tests_weakened_score(changes, policy)
    table.put("tests_weakened", weakened, weakened)
    _put_coverage(table, inputs, missing)
    attempts = max(inputs.fix_attempts, 0)
    table.put("fix_attempts", attempts, attempts / FIX_ATTEMPTS_SATURATION)

    features = Features(
        raw=table.raw,
        values=table.values,
        changed_files=changed_files,
        areas=areas_of(changed_files),
        findings=findings,
        secrets_found=any(finding["category"] == SECRET_DETECTION for finding in findings),
        max_severity=max((f["severity"] for f in findings), key=SEVERITY_RANK.__getitem__, default=None),
        license_violations=_license_violations(sbom_diff, policy),
        verified_revert=inputs.verified_revert,
        missing_inputs=missing,
        new_components=[c.label for c in sbom_diff.added[:MAX_LISTED_COMPONENTS]] if sbom_diff else [],
        ignored_findings=ignored,
    )
    return apply_area_trust(features, inputs.area_trust)


def apply_area_trust(features: Features, area_trust: Mapping[str, Mapping[str, Any]] | None) -> Features:
    """Set ``area_failure_rate`` from per-area trust; areas without history get the prior rate.

    ``None`` means the Ledger was unavailable: the prior is used and ``area_trust`` is recorded as missing.
    """
    known = area_trust or {}
    rates = [_failure_rate(known.get(area)) for area in features.areas]
    rate = max(rates, default=0.0)
    missing = [item for item in features.missing_inputs if item != "area_trust"]
    if area_trust is None:
        missing.append("area_trust")
    return replace(
        features,
        raw={**features.raw, "area_failure_rate": round(rate, 4)},
        values={
            **features.values,
            "area_failure_rate": round(min(rate / AREA_FAILURE_RATE_SATURATION, 1.0), 4),
        },
        missing_inputs=missing,
    )


def _failure_rate(entry: Mapping[str, Any] | None) -> float:
    if not entry:
        return PRIOR_FAILURE_RATE
    rate = entry.get("failure_rate")
    if isinstance(rate, int | float) and not isinstance(rate, bool) and math.isfinite(rate):
        return min(max(float(rate), 0.0), 1.0)
    failures, successes = _count(entry.get("failures")), _count(entry.get("successes"))
    return (1 + failures) / (10 + failures + successes)  # posterior mean under the Beta(1, 9) prior


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _is_manifest(path: str, patterns: Iterable[str]) -> bool:
    """Patterns without a ``/`` match the file name at any depth (``web/package.json``)."""
    patterns = tuple(patterns)
    name_patterns = [pattern for pattern in patterns if "/" not in pattern]
    return matches_any(path, patterns) or matches_any(posixpath.basename(path), name_patterns)


def _sbom_diff(inputs: FeatureInputs, missing: list[str]) -> SbomDiff | None:
    if inputs.sbom is None:
        missing.append("sbom")
    if inputs.baseline_sbom is None:
        missing.append("baseline_sbom")
    if inputs.sbom is None or inputs.baseline_sbom is None:
        return None
    return diff_sbom(inputs.sbom, inputs.baseline_sbom)


def _license_violations(sbom_diff: SbomDiff | None, policy: Policy) -> list[dict]:
    """Deny-listed licenses among new components and new versions of existing ones."""
    if sbom_diff is None:
        return []
    candidates = [*sbom_diff.added, *(current for _, current in sbom_diff.changed)]
    return [
        {"component": component.name, "version": component.version, "license": license_id}
        for component, license_id in license_violations(candidates, policy.license_denylist)
    ]


def _missing_tests(changes: list[FileChange], changed_files: list[str], policy: Policy) -> float:
    code_changed = any(
        change.status != "deleted"
        and matches_any(change.path, policy.code_paths)
        and not matches_any(change.path, policy.test_paths)
        for change in changes
    )
    tests_changed = any(matches_any(path, policy.test_paths) for path in changed_files)
    return 1.0 if code_changed and not tests_changed else 0.0


def _put_coverage(table: _FeatureTable, inputs: FeatureInputs, missing: list[str]) -> None:
    if inputs.coverage_pct is None:
        missing.append("coverage")
    if inputs.baseline_coverage_pct is None:
        missing.append("baseline_coverage")
    if inputs.coverage_pct is None or inputs.baseline_coverage_pct is None:
        table.put("coverage_drop", None, 0.0)
        return
    drop = round(inputs.baseline_coverage_pct - inputs.coverage_pct, 2)
    table.put("coverage_drop", drop, drop / COVERAGE_DROP_SATURATION_PCT)


# --------------------------------------------------------------------------- tests weakened


def tests_weakened_score(changes: list[FileChange], policy: Policy) -> float:
    """0..1 heuristic for removed or skipped Python tests.

    A deleted test file (or one renamed out of the test paths) scores 1.0. Otherwise, per test file:
    +0.4 per net removed ``def test_`` line, +0.1 per net removed assertion, +0.5 per added skip
    marker and +0.3 per added ``xfail``. Net means removed minus added in the same file, so a test
    that is edited in place does not count as weakened.
    """
    score = 0.0
    for change in changes:
        source = change.old_path if change.status == "renamed" and change.old_path else change.path
        was_test = _is_python_test(source, policy)
        is_test = _is_python_test(change.path, policy)
        if not (was_test or is_test):
            continue
        if change.status == "deleted" or (was_test and not is_test):
            return 1.0
        score += 0.4 * _net_removed(change, _TEST_DEFINITION)
        score += 0.1 * _net_removed(change, _ASSERTION)
        score += 0.5 * sum(1 for line in change.added if _SKIP_MARKER.search(line))
        score += 0.3 * sum(1 for line in change.added if "xfail" in line)
    return round(min(score, 1.0), 4)


def _is_python_test(path: str, policy: Policy) -> bool:
    return path.endswith(".py") and matches_any(path, policy.test_paths)


def _net_removed(change: FileChange, pattern: re.Pattern[str]) -> int:
    removed = sum(1 for line in change.removed if pattern.search(line))
    added = sum(1 for line in change.added if pattern.search(line))
    return max(removed - added, 0)


# --------------------------------------------------------------------------- findings


def _scoped_findings(
    reports: Mapping[str, Mapping[str, Any]],
    changed_paths: set[str],
    sbom_diff: SbomDiff | None,
    image_inputs_changed: bool,
) -> tuple[list[dict], int]:
    """Findings attributable to this change, plus the number of pre-existing ones that were skipped."""
    changed_packages = None
    if sbom_diff is not None:
        components = [*sbom_diff.added, *(current for _, current in sbom_diff.changed)]
        changed_packages = {normalize_package_name(component.name) for component in components}
    findings: list[dict] = []
    ignored = 0
    for report_name, report in sorted(reports.items()):
        category = _category(report_name, report)
        for vulnerability in report.get("vulnerabilities") or []:
            if not isinstance(vulnerability, dict):
                continue
            location = vulnerability.get("location")
            location = location if isinstance(location, dict) else {}
            if _attributable(category, location, changed_paths, changed_packages, image_inputs_changed):
                findings.append(_finding(report_name, category, vulnerability, location))
            else:
                ignored += 1
    findings.sort(key=lambda f: (-SEVERITY_RANK[f["severity"]], f["report"], f["location"], f["name"]))
    return findings, ignored


def _category(report_name: str, report: Mapping[str, Any]) -> str:
    scan = report.get("scan")
    if isinstance(scan, dict) and isinstance(scan.get("type"), str):
        return scan["type"]
    return _CATEGORY_BY_FILENAME.get(posixpath.basename(report_name), "unknown")


def _package(location: Mapping[str, Any]) -> tuple[str | None, str]:
    dependency = location.get("dependency")
    if not isinstance(dependency, dict):
        return None, ""
    package = dependency.get("package")
    name = package.get("name") if isinstance(package, dict) else None
    return (name if isinstance(name, str) and name else None), str(dependency.get("version") or "")


def _attributable(
    category: str,
    location: Mapping[str, Any],
    changed_paths: set[str],
    changed_packages: set[str] | None,
    image_inputs_changed: bool,
) -> bool:
    if category == SECRET_DETECTION:
        return True  # MR pipelines scan the MR's own commits; a leaked secret stays in history
    package, _ = _package(location)
    if package is not None:
        if changed_packages is not None:
            return normalize_package_name(package) in changed_packages
        if category == CONTAINER_SCANNING:
            return image_inputs_changed
    file = location.get("file")
    if isinstance(file, str) and file:
        return normalize_path(file) in changed_paths
    return True  # nothing to attribute it by: count it


def _finding(
    report_name: str, category: str, vulnerability: Mapping[str, Any], location: Mapping[str, Any]
) -> dict:
    severity = str(vulnerability.get("severity") or "unknown").strip().lower()
    return {
        "report": report_name,
        "category": category,
        "severity": severity if severity in SEVERITIES else "unknown",
        "name": _finding_name(vulnerability),
        "location": _location_label(location),
    }


def _finding_name(vulnerability: Mapping[str, Any]) -> str:
    for key in ("name", "message", "cve", "id"):
        value = vulnerability.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    identifiers = vulnerability.get("identifiers")
    if isinstance(identifiers, list) and identifiers and isinstance(identifiers[0], dict):
        return str(identifiers[0].get("name") or identifiers[0].get("value") or "unnamed finding")
    return "unnamed finding"


def _location_label(location: Mapping[str, Any]) -> str:
    where = location.get("file") or location.get("image") or ""
    line = location.get("start_line")
    if where and isinstance(line, int):
        where = f"{where}:{line}"
    package, version = _package(location)
    if package:
        return f"{where}: {package} {version}".strip(": ")
    return str(where)


# --------------------------------------------------------------------------- serialization


def to_json(f: Features) -> dict:
    return {"schema": FEATURES_SCHEMA, **asdict(f)}


def from_json(d: dict) -> Features:
    if not isinstance(d, dict):
        raise ValueError("features JSON must be an object")
    schema = d.get("schema", FEATURES_SCHEMA)
    if schema != FEATURES_SCHEMA:
        raise ValueError(f"unsupported features schema {schema!r}; expected {FEATURES_SCHEMA!r}")
    values = d.get("values")
    if not isinstance(values, dict):
        raise ValueError("features JSON needs a 'values' object")
    missing = [key for key in FEATURE_KEYS if key not in values]
    if missing:
        raise ValueError(f"features JSON is missing normalized values for: {', '.join(missing)}")
    try:
        return Features(
            raw=dict(d.get("raw") or {}),
            values={key: float(value) for key, value in values.items()},
            changed_files=list(d.get("changed_files") or []),
            areas=list(d.get("areas") or []),
            findings=list(d.get("findings") or []),
            secrets_found=bool(d.get("secrets_found", False)),
            max_severity=d.get("max_severity"),
            license_violations=list(d.get("license_violations") or []),
            verified_revert=bool(d.get("verified_revert", False)),
            missing_inputs=list(d.get("missing_inputs") or []),
            new_components=list(d.get("new_components") or []),
            ignored_findings=int(d.get("ignored_findings") or 0),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid features JSON: {exc}") from exc
