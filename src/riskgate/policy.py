"""Policy as code: the autonomy vocabulary, path globs, and the validated ``.riskgate/policy.yml``."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, NoReturn

import yaml

from riskgate.areas import normalize_path

DEFAULT_POLICY_PATH = ".riskgate/policy.yml"

AUTONOMY_ORDER: list[str] = ["hands-off", "supervised", "assisted"]
BLOCKED = "blocked"

WEIGHT_KEYS: tuple[str, ...] = (
    "diff_size",
    "files_changed",
    "sensitive_paths",
    "dependency_changes",
    "new_dependencies",
    "vulnerabilities",
    "missing_tests",
    "tests_weakened",
    "coverage_drop",
    "fix_attempts",
    "area_failure_rate",
    "semantic_risk",
)
SEMANTIC_KEY = "semantic_risk"
FEATURE_KEYS: tuple[str, ...] = tuple(key for key in WEIGHT_KEYS if key != SEMANTIC_KEY)

SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low", "info", "unknown")
SEVERITY_RANK: dict[str, int] = {"unknown": 0, "info": 1, "low": 2, "medium": 3, "high": 4, "critical": 5}
PLAN_RISKS: tuple[str, ...] = ("low", "medium", "high")

RESERVED_RULE_NAMES = frozenset({"disagreement"})
CANARY_PERCENT_BOUNDS = (5, 50)

_BOOLEAN_CONDITIONS = ("secrets_found", "license_violation", "is_verified_revert", "semantic_missing")
_GLOB_CONDITIONS = ("paths_match", "only_paths_match")
WHEN_KEYS: tuple[str, ...] = (
    *_BOOLEAN_CONDITIONS,
    *_GLOB_CONDITIONS,
    "min_severity",
    "feature_at_least",
)
RULE_EFFECTS: tuple[str, ...] = ("autonomy", "min_autonomy")

_TOP_LEVEL_KEYS = (
    "version",
    "thresholds",
    "bias",
    "weights",
    "severity_weights",
    "disagreement",
    "sensitive_paths",
    "dependency_manifests",
    "test_paths",
    "code_paths",
    "license_denylist",
    "hard_rules",
    "rollout",
    "flow",
    "calibration",
    "slo",
)


class PolicyError(ValueError):
    """The policy file is missing, unreadable or invalid."""


# --------------------------------------------------------------------------- autonomy levels


def _rank(level: str) -> int:
    try:
        return AUTONOMY_ORDER.index(level)
    except ValueError:
        raise ValueError(f"unknown autonomy level {level!r}; expected one of {AUTONOMY_ORDER}") from None


def escalate(level: str, steps: int = 1) -> str:
    """Move ``level`` up (or down, for negative ``steps``) the autonomy order, saturating at the ends."""
    index = min(max(_rank(level) + steps, 0), len(AUTONOMY_ORDER) - 1)
    return AUTONOMY_ORDER[index]


def max_level(*levels: str) -> str:
    """Return the most restrictive of ``levels``."""
    if not levels:
        raise ValueError("max_level() needs at least one level")
    return max(levels, key=_rank)


# --------------------------------------------------------------------------- globs


def glob_match(path: str, pattern: str) -> bool:
    """Match a POSIX path against an fnmatch-style glob where ``**`` spans directories.

    ``*`` and ``?`` never cross ``/``. ``**/x`` also matches a root-level ``x``, ``dir/**`` matches
    everything below ``dir`` and a trailing ``/`` is shorthand for ``/**``.
    """
    return _compile_glob(pattern).fullmatch(normalize_path(path)) is not None


@lru_cache(maxsize=1024)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    normalized = normalize_path(pattern)
    if normalized.endswith("/"):
        normalized += "**"
    parts = normalized.split("/")
    last = len(parts) - 1
    pieces: list[str] = []
    for index, part in enumerate(parts):
        if part == "**":
            pieces.append(".*" if index == last else "(?:[^/]+/)*")
            continue
        pieces.append(_translate_segment(part))
        if index != last:
            pieces.append("/")
    return re.compile("".join(pieces), re.DOTALL)


def _translate_segment(segment: str) -> str:
    pieces: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "*":
            while index + 1 < len(segment) and segment[index + 1] == "*":
                index += 1
            pieces.append("[^/]*")
        elif char == "?":
            pieces.append("[^/]")
        elif char == "[" and (end := _class_end(segment, index)) > 0:
            pieces.append(_translate_class(segment[index + 1 : end]))
            index = end
        else:
            pieces.append(re.escape(char))
        index += 1
    return "".join(pieces)


def _class_end(segment: str, start: int) -> int:
    """Index of the ``]`` closing the character class opened at ``start``, or -1 if unclosed."""
    cursor = start + 1
    if cursor < len(segment) and segment[cursor] == "!":
        cursor += 1
    if cursor < len(segment) and segment[cursor] == "]":
        cursor += 1
    return segment.find("]", cursor)


def _translate_class(body: str) -> str:
    negate = body.startswith("!")
    if negate:
        body = body[1:]
    escaped = "".join(f"\\{char}" if char in "\\^[]&~|" else char for char in body)
    return f"[^/{escaped}]" if negate else f"[{escaped}]"


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    """True if ``path`` matches at least one of ``patterns``."""
    return any(glob_match(path, pattern) for pattern in patterns)


# --------------------------------------------------------------------------- policy model


@dataclass(frozen=True)
class Thresholds:
    hands_off_below: float
    assisted_at_or_above: float


@dataclass(frozen=True)
class HardRule:
    name: str
    when: Mapping[str, Any]
    reason: str
    autonomy: str | None = None
    min_autonomy: str | None = None

    @property
    def effect(self) -> str:
        """The rule's effect in the Decision JSON form, e.g. ``autonomy=assisted``."""
        if self.autonomy is not None:
            return f"autonomy={self.autonomy}"
        return f"min_autonomy={self.min_autonomy}"

    @property
    def globs(self) -> tuple[str, ...]:
        """Path globs the rule matches on (``paths_match`` plus ``only_paths_match``)."""
        return (*self.when.get("paths_match", ()), *self.when.get("only_paths_match", ()))


@dataclass(frozen=True)
class RolloutRange:
    low_risk: float
    high_risk: float


@dataclass(frozen=True)
class RolloutPolicy:
    canary_percent: RolloutRange
    bake_minutes: RolloutRange
    max_error_ratio: RolloutRange
    max_p95_ms: int
    min_requests: int
    synthetic_rps: float


@dataclass(frozen=True)
class FlowPolicy:
    max_fix_attempts: int
    max_pipeline_wait_minutes: int
    plan_approval_on_risk: tuple[str, ...]


@dataclass(frozen=True)
class CalibrationPolicy:
    min_decisions: int
    max_handsoff_failure_rate: float
    raise_step: float


@dataclass(frozen=True)
class SloPolicy:
    smoke_paths: tuple[str, ...]


@dataclass(frozen=True)
class Policy:
    raw: dict[str, Any] = field(compare=False, repr=False)
    version: int
    sha256: str
    thresholds: Thresholds
    bias: float
    weights: Mapping[str, float]
    severity_weights: Mapping[str, float]
    disagreement_threshold: float
    sensitive_paths: tuple[str, ...]
    dependency_manifests: tuple[str, ...]
    test_paths: tuple[str, ...]
    code_paths: tuple[str, ...]
    license_denylist: tuple[str, ...]
    hard_rules: tuple[HardRule, ...]
    rollout: RolloutPolicy
    flow: FlowPolicy
    calibration: CalibrationPolicy
    slo: SloPolicy

    def band(self, score: float) -> str:
        """Map a score to its autonomy band (step 1 of the rule precedence)."""
        if score < self.thresholds.hands_off_below:
            return "hands-off"
        if score >= self.thresholds.assisted_at_or_above:
            return "assisted"
        return "supervised"

    def rule(self, name: str) -> HardRule | None:
        return next((rule for rule in self.hard_rules if rule.name == name), None)

    def rule_globs(self, *names: str) -> tuple[str, ...]:
        """Path globs of the named rules, e.g. ``rule_globs("self-modification", "infrastructure")``."""
        globs: list[str] = []
        for name in names:
            rule = self.rule(name)
            if rule is not None:
                globs.extend(rule.globs)
        return tuple(globs)


def load_policy(path: str | Path = DEFAULT_POLICY_PATH) -> Policy:
    """Read and validate a policy file. ``sha256`` is taken over the file with LF line endings."""
    file = Path(path)
    try:
        data = file.read_bytes().replace(b"\r\n", b"\n")
    except OSError as exc:
        raise PolicyError(f"{file}: cannot read policy file: {exc.strerror or exc}") from exc
    try:
        raw = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PolicyError(f"{file}: invalid YAML: {exc}") from exc
    return parse_policy(raw, sha256=hashlib.sha256(data).hexdigest(), source=str(file))


def parse_policy(raw: Any, *, sha256: str | None = None, source: str = "policy") -> Policy:
    """Validate an already parsed policy document. Without ``sha256`` it hashes the canonical YAML dump."""
    v = _Validator(source)
    doc = v.mapping(raw, "")
    v.keys(doc, "", required=_TOP_LEVEL_KEYS)
    version = doc["version"]
    if version != 1 or isinstance(version, bool):
        v.fail("version", f"unsupported policy version {version!r}; expected 1")
    if sha256 is None:
        sha256 = hashlib.sha256(yaml.safe_dump(doc, sort_keys=False).encode("utf-8")).hexdigest()
    return Policy(
        raw=doc,
        version=1,
        sha256=sha256,
        thresholds=_thresholds(v, doc["thresholds"]),
        bias=v.number(doc["bias"], "bias"),
        weights=_weights(v, doc["weights"]),
        severity_weights=_severity_weights(v, doc["severity_weights"]),
        disagreement_threshold=_disagreement(v, doc["disagreement"]),
        sensitive_paths=v.strings(doc["sensitive_paths"], "sensitive_paths"),
        dependency_manifests=v.strings(doc["dependency_manifests"], "dependency_manifests"),
        test_paths=v.strings(doc["test_paths"], "test_paths"),
        code_paths=v.strings(doc["code_paths"], "code_paths"),
        license_denylist=v.strings(doc["license_denylist"], "license_denylist"),
        hard_rules=_hard_rules(v, doc["hard_rules"]),
        rollout=_rollout(v, doc["rollout"]),
        flow=_flow(v, doc["flow"]),
        calibration=_calibration(v, doc["calibration"]),
        slo=_slo(v, doc["slo"]),
    )


# --------------------------------------------------------------------------- validation


class _Validator:
    def __init__(self, source: str) -> None:
        self.source = source

    def fail(self, where: str, message: str) -> NoReturn:
        location = f"{self.source}: {where}" if where else self.source
        raise PolicyError(f"{location}: {message}")

    def mapping(self, value: Any, where: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            self.fail(where, f"expected a mapping, got {_type_name(value)}")
        return value

    def keys(
        self,
        mapping: Mapping[str, Any],
        where: str,
        required: Iterable[str],
        optional: Iterable[str] = (),
        hint: str = "",
    ) -> None:
        required = tuple(required)
        allowed = (*required, *optional)
        hint = hint or f"allowed: {', '.join(allowed)}"
        for key in mapping:
            if key not in allowed:
                self.fail(where or "top level", f"unknown key {key!r} ({hint})")
        for key in required:
            if key not in mapping:
                self.fail(where or "top level", f"missing required key {key!r}")

    def number(
        self, value: Any, where: str, *, minimum: float | None = None, maximum: float | None = None
    ) -> float:
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            self.fail(where, f"expected a finite number, got {value!r}")
        if minimum is not None and value < minimum:
            self.fail(where, f"must be >= {minimum}, got {value}")
        if maximum is not None and value > maximum:
            self.fail(where, f"must be <= {maximum}, got {value}")
        return float(value)

    def integer(self, value: Any, where: str, *, minimum: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            self.fail(where, f"expected an integer, got {value!r}")
        if value < minimum:
            self.fail(where, f"must be >= {minimum}, got {value}")
        return value

    def boolean(self, value: Any, where: str) -> bool:
        if not isinstance(value, bool):
            self.fail(where, f"expected true or false, got {value!r}")
        return value

    def choice(self, value: Any, where: str, choices: Iterable[str]) -> str:
        choices = tuple(choices)
        if value not in choices:
            self.fail(where, f"expected one of {', '.join(choices)}, got {value!r}")
        return value

    def strings(self, value: Any, where: str, *, non_empty: bool = False) -> tuple[str, ...]:
        if not isinstance(value, list):
            self.fail(where, f"expected a list of strings, got {_type_name(value)}")
        for index, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                self.fail(f"{where}[{index}]", f"expected a non-empty string, got {item!r}")
        if non_empty and not value:
            self.fail(where, "must not be empty")
        return tuple(value)


def _type_name(value: Any) -> str:
    return "null" if value is None else type(value).__name__


def _thresholds(v: _Validator, value: Any) -> Thresholds:
    doc = v.mapping(value, "thresholds")
    v.keys(doc, "thresholds", required=("hands_off_below", "assisted_at_or_above"))
    low = v.number(doc["hands_off_below"], "thresholds.hands_off_below")
    high = v.number(doc["assisted_at_or_above"], "thresholds.assisted_at_or_above")
    if not 0 < low < high < 1:
        v.fail("thresholds", f"need 0 < hands_off_below < assisted_at_or_above < 1, got {low} and {high}")
    return Thresholds(hands_off_below=low, assisted_at_or_above=high)


def _weights(v: _Validator, value: Any) -> dict[str, float]:
    doc = v.mapping(value, "weights")
    v.keys(doc, "weights", required=WEIGHT_KEYS)
    return {key: v.number(doc[key], f"weights.{key}", minimum=0) for key in WEIGHT_KEYS}


def _severity_weights(v: _Validator, value: Any) -> dict[str, float]:
    doc = v.mapping(value, "severity_weights")
    v.keys(doc, "severity_weights", required=SEVERITIES)
    return {key: v.number(doc[key], f"severity_weights.{key}", minimum=0, maximum=1) for key in SEVERITIES}


def _disagreement(v: _Validator, value: Any) -> float:
    doc = v.mapping(value, "disagreement")
    v.keys(doc, "disagreement", required=("threshold",))
    threshold = v.number(doc["threshold"], "disagreement.threshold", maximum=1)
    if threshold <= 0:
        v.fail("disagreement.threshold", f"must be > 0, got {threshold}")
    return threshold


def _hard_rules(v: _Validator, value: Any) -> tuple[HardRule, ...]:
    if not isinstance(value, list):
        v.fail("hard_rules", f"expected a list of rules, got {_type_name(value)}")
    rules: list[HardRule] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        rule = _hard_rule(v, item, f"hard_rules[{index}]")
        if rule.name in seen:
            v.fail(f"hard_rules[{index}].name", f"duplicate rule name {rule.name!r}")
        seen.add(rule.name)
        rules.append(rule)
    return tuple(rules)


def _hard_rule(v: _Validator, value: Any, where: str) -> HardRule:
    doc = v.mapping(value, where)
    v.keys(
        doc,
        where,
        required=("name", "when", "reason"),
        optional=RULE_EFFECTS,
        hint=f"a rule has name, when, reason and exactly one effect: {' or '.join(RULE_EFFECTS)}",
    )
    name = doc["name"]
    if not isinstance(name, str) or not name.strip():
        v.fail(f"{where}.name", f"expected a non-empty string, got {name!r}")
    if name in RESERVED_RULE_NAMES:
        v.fail(f"{where}.name", f"{name!r} is reserved for a built-in rule")
    where = f"hard_rules[{name}]"
    reason = doc["reason"]
    if not isinstance(reason, str) or not reason.strip():
        v.fail(f"{where}.reason", f"expected a non-empty string, got {reason!r}")
    effects = [key for key in RULE_EFFECTS if key in doc]
    if len(effects) != 1:
        v.fail(where, f"needs exactly one effect ({' or '.join(RULE_EFFECTS)}), got {len(effects)}")
    effect = effects[0]
    level = v.choice(doc[effect], f"{where}.{effect}", AUTONOMY_ORDER)
    return HardRule(
        name=name,
        when=_when(v, doc["when"], f"{where}.when"),
        reason=reason.strip(),
        autonomy=level if effect == "autonomy" else None,
        min_autonomy=level if effect == "min_autonomy" else None,
    )


def _when(v: _Validator, value: Any, where: str) -> dict[str, Any]:
    doc = v.mapping(value, where)
    if not doc:
        v.fail(where, "needs at least one condition")
    conditions: dict[str, Any] = {}
    for key, condition in doc.items():
        check = _CONDITION_CHECKS.get(key)
        if check is None:
            v.fail(where, f"unknown condition {key!r} (supported: {', '.join(WHEN_KEYS)})")
        conditions[key] = check(v, condition, f"{where}.{key}")
    return conditions


def _check_feature_at_least(v: _Validator, value: Any, where: str) -> dict[str, Any]:
    doc = v.mapping(value, where)
    v.keys(doc, where, required=("feature", "value"))
    feature = v.choice(doc["feature"], f"{where}.feature", WEIGHT_KEYS)
    threshold = v.number(doc["value"], f"{where}.value", minimum=0, maximum=1)
    return {"feature": feature, "value": threshold}


_CONDITION_CHECKS: dict[str, Callable[[_Validator, Any, str], Any]] = {
    **{key: _Validator.boolean for key in _BOOLEAN_CONDITIONS},
    **{
        key: lambda v, value, where: list(v.strings(value, where, non_empty=True)) for key in _GLOB_CONDITIONS
    },
    "min_severity": lambda v, value, where: v.choice(value, where, SEVERITIES),
    "feature_at_least": _check_feature_at_least,
}


def _range(v: _Validator, value: Any, where: str, *, minimum: float, maximum: float | None) -> RolloutRange:
    doc = v.mapping(value, where)
    v.keys(doc, where, required=("low_risk", "high_risk"))
    return RolloutRange(
        low_risk=v.number(doc["low_risk"], f"{where}.low_risk", minimum=minimum, maximum=maximum),
        high_risk=v.number(doc["high_risk"], f"{where}.high_risk", minimum=minimum, maximum=maximum),
    )


def _rollout(v: _Validator, value: Any) -> RolloutPolicy:
    doc = v.mapping(value, "rollout")
    v.keys(
        doc,
        "rollout",
        required=(
            "canary_percent",
            "bake_minutes",
            "max_error_ratio",
            "max_p95_ms",
            "min_requests",
            "synthetic_rps",
        ),
    )
    low, high = CANARY_PERCENT_BOUNDS
    rps = v.number(doc["synthetic_rps"], "rollout.synthetic_rps")
    if rps <= 0:
        v.fail("rollout.synthetic_rps", f"must be > 0, got {rps}")
    return RolloutPolicy(
        canary_percent=_range(v, doc["canary_percent"], "rollout.canary_percent", minimum=low, maximum=high),
        bake_minutes=_range(v, doc["bake_minutes"], "rollout.bake_minutes", minimum=0, maximum=None),
        max_error_ratio=_range(v, doc["max_error_ratio"], "rollout.max_error_ratio", minimum=0, maximum=1),
        max_p95_ms=v.integer(doc["max_p95_ms"], "rollout.max_p95_ms", minimum=1),
        min_requests=v.integer(doc["min_requests"], "rollout.min_requests", minimum=0),
        synthetic_rps=rps,
    )


def _flow(v: _Validator, value: Any) -> FlowPolicy:
    doc = v.mapping(value, "flow")
    v.keys(doc, "flow", required=("max_fix_attempts", "max_pipeline_wait_minutes", "plan_approval_on_risk"))
    risks = v.strings(doc["plan_approval_on_risk"], "flow.plan_approval_on_risk")
    for index, risk in enumerate(risks):
        v.choice(risk, f"flow.plan_approval_on_risk[{index}]", PLAN_RISKS)
    return FlowPolicy(
        max_fix_attempts=v.integer(doc["max_fix_attempts"], "flow.max_fix_attempts", minimum=0),
        max_pipeline_wait_minutes=v.integer(
            doc["max_pipeline_wait_minutes"], "flow.max_pipeline_wait_minutes", minimum=1
        ),
        plan_approval_on_risk=risks,
    )


def _calibration(v: _Validator, value: Any) -> CalibrationPolicy:
    doc = v.mapping(value, "calibration")
    v.keys(doc, "calibration", required=("min_decisions", "max_handsoff_failure_rate", "raise_step"))
    raise_step = v.number(doc["raise_step"], "calibration.raise_step", maximum=0.5)
    if raise_step <= 0:
        v.fail("calibration.raise_step", f"must be > 0, got {raise_step}")
    return CalibrationPolicy(
        min_decisions=v.integer(doc["min_decisions"], "calibration.min_decisions", minimum=1),
        max_handsoff_failure_rate=v.number(
            doc["max_handsoff_failure_rate"], "calibration.max_handsoff_failure_rate", minimum=0, maximum=1
        ),
        raise_step=raise_step,
    )


def _slo(v: _Validator, value: Any) -> SloPolicy:
    doc = v.mapping(value, "slo")
    v.keys(doc, "slo", required=("smoke_paths",))
    paths = v.strings(doc["smoke_paths"], "slo.smoke_paths", non_empty=True)
    for index, path in enumerate(paths):
        if not path.startswith("/"):
            v.fail(f"slo.smoke_paths[{index}]", f"must start with '/', got {path!r}")
    return SloPolicy(smoke_paths=paths)
