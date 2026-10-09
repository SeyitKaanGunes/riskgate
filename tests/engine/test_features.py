from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from riskgate import features as feature_engine
from riskgate.features import (
    PRIOR_FAILURE_RATE,
    FeatureInputs,
    Features,
    apply_area_trust,
    area_trust_from_api,
    compute_features,
    coverage_from_cobertura,
    from_json,
    load_security_reports,
    to_json,
)
from riskgate.policy import FEATURE_KEYS, Policy
from riskgate.supplychain import Component, load_sbom

from .helpers import change, load_diff


def _inputs(changes: list, **overrides: object) -> FeatureInputs:
    defaults: dict[str, object] = {
        "reports": {"gl-sast-report.json": {"vulnerabilities": []}},
        "coverage_pct": 90.0,
        "baseline_coverage_pct": 90.0,
        "sbom": [],
        "baseline_sbom": [],
        "area_trust": {},
    }
    return FeatureInputs(changes=changes, **(defaults | overrides))  # type: ignore[arg-type]


# --------------------------------------------------------------------------- loaders


def test_load_security_reports_keeps_only_gitlab_security_reports(fixtures: Path) -> None:
    reports = load_security_reports(fixtures / "reports" / "clean")
    assert sorted(reports) == [
        "gl-container-scanning-report.json",
        "gl-sast-report.json",
        "gl-secret-detection-report.json",
    ]


def test_load_security_reports_reads_reports_dir_and_skips_bad_json(tmp_path: Path) -> None:
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "custom.json").write_text(json.dumps({"vulnerabilities": []}), encoding="utf-8")
    (tmp_path / "gl-dast-report.json").write_text("{broken", encoding="utf-8")
    assert list(load_security_reports(tmp_path)) == ["reports/custom.json"]
    assert load_security_reports(tmp_path / "absent") == {}


def test_coverage_from_cobertura(fixtures: Path, tmp_path: Path) -> None:
    assert coverage_from_cobertura(fixtures / "coverage" / "coverage.xml") == 87.31
    assert coverage_from_cobertura(tmp_path / "absent.xml") is None
    junk = tmp_path / "junk.xml"
    junk.write_text("<coverage branch-rate='1'/>", encoding="utf-8")
    assert coverage_from_cobertura(junk) is None
    single_quotes = tmp_path / "single.xml"
    single_quotes.write_text(
        "<?xml version='1.0'?>\n<coverage version='7' line-rate='1'>\n</coverage>", encoding="utf-8"
    )
    assert coverage_from_cobertura(single_quotes) == 100.0


def test_area_trust_from_api() -> None:
    payload = {
        "areas": [
            {"area": "src/shop", "successes": 4, "failures": 1, "failure_rate": 0.133},
            {"successes": 1},
            "junk",
        ],
        "max_failure_rate": 0.133,
    }
    assert area_trust_from_api(payload) == {
        "src/shop": {"successes": 4, "failures": 1, "failure_rate": 0.133}
    }
    assert area_trust_from_api(None) is None
    assert area_trust_from_api({"areas": "nope"}) is None


# --------------------------------------------------------------------------- normalized features


def test_small_feature_values(policy: Policy) -> None:
    features = compute_features(_inputs(load_diff("small_feature")), policy)
    lines = features.raw["diff_size"]
    assert lines == 20
    assert features.values["diff_size"] == round(math.log1p(20) / math.log1p(800), 4)
    assert features.raw["files_changed"] == 2
    assert features.values["files_changed"] == 0.08
    assert features.values["sensitive_paths"] == 0.0
    assert features.values["missing_tests"] == 0.0
    assert features.values["tests_weakened"] == 0.0
    assert features.changed_files == ["src/shop/cart.py", "tests/shop/test_cart.py"]
    assert features.areas == ["src/shop", "tests/shop"]
    assert features.missing_inputs == []
    assert set(features.values) == set(FEATURE_KEYS)
    assert all(0.0 <= value <= 1.0 for value in features.values.values())


def test_saturation_and_clipping(policy: Policy) -> None:
    big = [change(f"src/pkg/m{i}.py", added=["x"] * 40) for i in range(30)]
    features = compute_features(
        _inputs(big, coverage_pct=70.0, baseline_coverage_pct=90.0, fix_attempts=7), policy
    )
    assert features.values["diff_size"] == 1.0
    assert features.values["files_changed"] == 1.0
    assert features.values["missing_tests"] == 1.0
    assert features.raw["coverage_drop"] == 20.0
    assert features.values["coverage_drop"] == 1.0
    assert features.raw["fix_attempts"] == 7
    assert features.values["fix_attempts"] == 1.0


def test_coverage_increase_is_not_negative(policy: Policy) -> None:
    features = compute_features(
        _inputs(load_diff("small_feature"), coverage_pct=95.0, baseline_coverage_pct=90.0), policy
    )
    assert features.raw["coverage_drop"] == -5.0
    assert features.values["coverage_drop"] == 0.0


def test_sensitive_paths_share_with_floor(policy: Policy) -> None:
    mixed = [change(f"src/shop/m{i}.py") for i in range(9)] + [change("infra/terraform/main.tf")]
    assert compute_features(_inputs(mixed), policy).values["sensitive_paths"] == 0.5
    infra_only = [change("infra/terraform/main.tf"), change("Dockerfile")]
    features = compute_features(_inputs(infra_only), policy)
    assert features.raw["sensitive_paths"] == 2
    assert features.values["sensitive_paths"] == 1.0


def test_rename_source_counts_for_guarded_paths(policy: Policy) -> None:
    moved = [change("attic/policy.yml", status="renamed", old_path=".riskgate/policy.yml")]
    features = compute_features(_inputs(moved), policy)
    assert features.changed_files == [".riskgate/policy.yml", "attic/policy.yml"]
    assert features.raw["sensitive_paths"] == 1
    assert features.raw["files_changed"] == 1


def test_dependency_manifests_match_nested_file_names(policy: Policy) -> None:
    changes = [change("web/package.json"), change("requirements-dev.txt"), change("docs/pyproject.toml.md")]
    features = compute_features(_inputs(changes), policy)
    assert features.raw["dependency_changes"] == 2
    assert features.values["dependency_changes"] == 1.0


def test_missing_tests_rules(policy: Policy) -> None:
    only_code = [change("src/shop/cart.py", added=["x = 1"])]
    assert compute_features(_inputs(only_code), policy).values["missing_tests"] == 1.0
    deletion = [change("src/shop/old.py", status="deleted", removed=["x = 1"])]
    assert compute_features(_inputs(deletion), policy).values["missing_tests"] == 0.0
    docs = [change("docs/a.md")]
    assert compute_features(_inputs(docs), policy).values["missing_tests"] == 0.0


def test_missing_inputs_are_recorded(policy: Policy) -> None:
    inputs = FeatureInputs(
        changes=load_diff("small_feature"), reports={}, coverage_pct=None, baseline_coverage_pct=None
    )
    features = compute_features(inputs, policy)
    assert features.missing_inputs == [
        "sbom",
        "baseline_sbom",
        "security_reports",
        "coverage",
        "baseline_coverage",
        "area_trust",
    ]
    assert features.raw["new_dependencies"] is None
    assert features.raw["coverage_drop"] is None
    assert features.values["new_dependencies"] == 0.0
    assert features.values["area_failure_rate"] == PRIOR_FAILURE_RATE / 0.5


def test_empty_change_set(policy: Policy) -> None:
    features = compute_features(_inputs([]), policy)
    assert features.changed_files == [] and features.areas == []
    assert features.values["diff_size"] == 0.0
    assert features.values["area_failure_rate"] == 0.0


# --------------------------------------------------------------------------- supply chain


def test_new_dependencies_and_license_violations(policy: Policy, fixtures: Path) -> None:
    features = compute_features(
        _inputs(
            load_diff("dependency_change"),
            sbom=load_sbom(fixtures / "sbom" / "current.cdx.json"),
            baseline_sbom=load_sbom(fixtures / "sbom" / "baseline.cdx.json"),
        ),
        policy,
    )
    assert features.raw["new_dependencies"] == 3
    assert features.values["new_dependencies"] == 0.6
    assert features.values["dependency_changes"] == 1.0
    assert features.new_components == ["dual-licensed 1.0.0", "readline-gpl 6.2.4", "vendored-helper 0.1.0"]
    assert features.license_violations == [
        {"component": "readline-gpl", "version": "6.2.4", "license": "GPL-3.0-only"}
    ]


def test_license_change_on_version_bump_is_a_violation(policy: Policy) -> None:
    baseline = [Component("lib", "1.0", "pkg:pypi/lib@1.0", ["MIT"])]
    current = [Component("lib", "2.0", "pkg:pypi/lib@2.0", ["AGPL-3.0-only"])]
    features = compute_features(_inputs([change("uv.lock")], sbom=current, baseline_sbom=baseline), policy)
    assert features.raw["new_dependencies"] == 0
    assert features.license_violations == [{"component": "lib", "version": "2.0", "license": "AGPL-3.0-only"}]


# --------------------------------------------------------------------------- findings


def test_preexisting_findings_are_not_scored(policy: Policy, fixtures: Path) -> None:
    reports = load_security_reports(fixtures / "reports" / "clean")
    features = compute_features(_inputs(load_diff("small_feature"), reports=reports), policy)
    assert features.findings == []
    assert features.ignored_findings == 2  # SAST in an untouched file, image CVE in an unchanged package
    assert features.values["vulnerabilities"] == 0.0
    assert features.max_severity is None
    assert not features.secrets_found


def test_findings_in_changed_files_are_scored(policy: Policy, fixtures: Path) -> None:
    reports = load_security_reports(fixtures / "reports" / "sast_in_change")
    features = compute_features(_inputs(load_diff("tiny_change"), reports=reports), policy)
    assert features.findings == [
        {
            "report": "gl-sast-report.json",
            "category": "sast",
            "severity": "high",
            "name": "Improper neutralization of special elements used in an OS command",
            "location": "src/shop/cart.py:21",
        }
    ]
    assert features.ignored_findings == 1
    assert features.raw["vulnerabilities"] == 0.6
    assert features.values["vulnerabilities"] == 0.6
    assert features.max_severity == "high"


def test_secrets_always_count(policy: Policy, fixtures: Path) -> None:
    reports = load_security_reports(fixtures / "reports" / "secret")
    unrelated = [change("docs/readme.md", added=["x"])]
    features = compute_features(_inputs(unrelated, reports=reports), policy)
    assert features.secrets_found
    assert features.max_severity == "critical"
    assert features.values["vulnerabilities"] == 1.0
    assert features.findings[0]["category"] == "secret_detection"
    assert features.findings[0]["location"] == "src/shop/settings.py:1"


def _container_report(package: str, severity: str = "Critical") -> dict:
    return {
        "gl-container-scanning-report.json": {
            "scan": {"type": "container_scanning"},
            "vulnerabilities": [
                {
                    "name": f"CVE-2026-0001 in {package}",
                    "severity": severity,
                    "location": {
                        "dependency": {"package": {"name": package}, "version": "1"},
                        "image": "img:1",
                    },
                }
            ],
        }
    }


def test_container_findings_follow_the_sbom_diff(policy: Policy) -> None:
    baseline = [Component("openssl", "3.0.13", "pkg:deb/debian/openssl@3.0.13")]
    bumped = [Component("openssl", "3.0.14", "pkg:deb/debian/openssl@3.0.14")]
    reports = _container_report("openssl")
    same = compute_features(
        _inputs([change("src/a.py")], reports=reports, sbom=baseline, baseline_sbom=baseline), policy
    )
    assert same.findings == [] and same.ignored_findings == 1
    changed = compute_features(
        _inputs([change("Dockerfile")], reports=reports, sbom=bumped, baseline_sbom=baseline), policy
    )
    assert changed.max_severity == "critical"
    assert changed.findings[0]["location"] == "img:1: openssl 1"


def test_container_findings_without_sbom_follow_image_inputs(policy: Policy) -> None:
    reports = _container_report("zlib", "High")
    code_only = compute_features(_inputs([change("src/a.py")], reports=reports, sbom=None), policy)
    assert code_only.findings == []
    dockerfile = compute_features(_inputs([change("Dockerfile")], reports=reports, sbom=None), policy)
    assert dockerfile.max_severity == "high"


@pytest.mark.parametrize(
    "recipe", ["Dockerfile", "deploy/Dockerfile.prod", "ledger.dockerfile", "Containerfile"]
)
def test_dockerfile_variants_are_image_inputs(policy: Policy, recipe: str) -> None:
    features = compute_features(
        _inputs([change(recipe)], reports=_container_report("zlib"), sbom=None), policy
    )
    assert features.max_severity == "critical"


def test_unlocated_findings_and_unknown_severity_count(policy: Policy) -> None:
    reports = {
        "reports/custom.json": {
            "vulnerabilities": [
                {"severity": "Severe", "identifiers": [{"name": "CUSTOM-1"}]},
                {
                    "message": "info only",
                    "severity": "Info",
                    "location": {"file": "src/a.py", "start_line": "x"},
                },
                "junk",
            ]
        }
    }
    features = compute_features(_inputs([change("src/a.py")], reports=reports), policy)
    assert [(f["severity"], f["name"], f["location"]) for f in features.findings] == [
        ("info", "info only", "src/a.py"),
        ("unknown", "CUSTOM-1", ""),
    ]
    assert features.max_severity == "info"
    assert features.raw["vulnerabilities"] == 0.1


# --------------------------------------------------------------------------- tests weakened


def test_tests_weakened_fixture(policy: Policy) -> None:
    # one test removed (+0.4), one net assertion removed (+0.1), one skip marker (+0.5)
    assert feature_engine.tests_weakened_score(load_diff("tests_weakened"), policy) == 1.0


@pytest.mark.parametrize(
    ("changes", "score"),
    [
        ([change("tests/test_a.py", status="deleted", removed=["def test_x(): pass"])], 1.0),
        ([change("attic/a.py", status="renamed", old_path="tests/test_a.py")], 1.0),
        ([change("tests/test_b.py", status="renamed", old_path="tests/test_a.py")], 0.0),
        ([change("examples/a.py", status="added", old_path="tests/test_a.py")], 0.0),  # a copy keeps the test
        ([change("tests/test_a.py", removed=["def test_x():", "    assert f() == 1"])], 0.5),
        ([change("tests/test_a.py", removed=["    assert f() == 1"], added=["    assert f() == 2"])], 0.0),
        ([change("tests/test_a.py", removed=["def test_old():"], added=["def test_new():"])], 0.0),
        ([change("tests/test_a.py", removed=["    self.assertEqual(a, b)"])], 0.1),
        ([change("tests/test_a.py", added=["@pytest.mark.skipif(True, reason='x')"])], 0.5),
        ([change("tests/test_a.py", added=["    pytest.skip('later')"])], 0.5),
        ([change("tests/test_a.py", added=["@unittest.skip('later')"])], 0.5),
        ([change("tests/test_a.py", added=["@pytest.mark.xfail(strict=False)"])], 0.3),
        ([change("tests/test_a.py", removed=["async def test_io():"])], 0.4),
        ([change("tests/fixtures/data.json", status="deleted", removed=["{}"])], 0.0),
        ([change("tests/fixtures/x.diff", added=["+    @pytest.mark.skip"])], 0.0),
        ([change("src/riskgate/features.py", added=['_SKIP = "pytest.mark.skip"'])], 0.0),
        (
            [change("src/pkg/test_helpers.py", removed=["def test_a():", "def test_b():", "def test_c():"])],
            1.0,
        ),
    ],
)
def test_tests_weakened_heuristic(policy: Policy, changes: list, score: float) -> None:
    assert feature_engine.tests_weakened_score(changes, policy) == score


# --------------------------------------------------------------------------- area trust


def test_area_trust_uses_worst_touched_area(policy: Policy) -> None:
    trust = {
        "src/shop": {"successes": 2, "failures": 2, "failure_rate": 0.2143},
        "tests/shop": {"successes": 20, "failures": 0},
    }
    features = compute_features(_inputs(load_diff("small_feature"), area_trust=trust), policy)
    assert features.raw["area_failure_rate"] == 0.2143
    assert features.values["area_failure_rate"] == 0.4286


def test_area_trust_prior_and_posterior() -> None:
    base = Features(
        raw={},
        values={},
        changed_files=["src/a.py", "docs/b.md"],
        areas=["docs", "src"],
        findings=[],
        secrets_found=False,
        max_severity=None,
        license_violations=[],
        verified_revert=False,
        missing_inputs=["area_trust"],
    )
    unknown = apply_area_trust(base, {})
    assert unknown.raw["area_failure_rate"] == PRIOR_FAILURE_RATE
    assert unknown.missing_inputs == []
    counted = apply_area_trust(base, {"src": {"successes": 0, "failures": 3}})
    assert counted.raw["area_failure_rate"] == round(4 / 13, 4)
    assert counted.values["area_failure_rate"] == round((4 / 13) / 0.5, 4)
    unavailable = apply_area_trust(base, None)
    assert unavailable.missing_inputs == ["area_trust"]
    assert unavailable.raw["area_failure_rate"] == PRIOR_FAILURE_RATE
    malformed = apply_area_trust(base, {"src": {"successes": "many", "failures": -2, "failure_rate": "high"}})
    assert malformed.raw["area_failure_rate"] == PRIOR_FAILURE_RATE


# --------------------------------------------------------------------------- serialization


def test_json_round_trip(policy: Policy, fixtures: Path) -> None:
    features = compute_features(
        _inputs(load_diff("secret"), reports=load_security_reports(fixtures / "reports" / "secret")), policy
    )
    document = json.loads(json.dumps(to_json(features)))
    assert document["schema"] == "riskgate.features/v1"
    assert from_json(document) == features


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "must be an object"),
        ({"schema": "riskgate.features/v9", "values": {}}, "unsupported features schema"),
        ({"values": None}, "needs a 'values' object"),
        ({"values": {"diff_size": 0.1}}, "missing normalized values for: files_changed"),
        ({"values": dict.fromkeys(FEATURE_KEYS, "high")}, "invalid features JSON"),
    ],
)
def test_from_json_errors(document: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        from_json(document)  # type: ignore[arg-type]
