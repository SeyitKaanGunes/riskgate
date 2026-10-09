from __future__ import annotations

import json
from pathlib import Path

import pytest

from riskgate.supplychain import Component, diff_sbom, license_violations, load_sbom, parse_sbom

DENY = ["GPL-2.0", "GPL-2.0-only", "GPL-3.0-only", "GPL-3.0-or-later", "AGPL-3.0-only"]


def test_load_sbom_flattens_and_reads_licenses(fixtures: Path) -> None:
    components = {c.name: c for c in load_sbom(fixtures / "sbom" / "current.cdx.json")}
    assert set(components) == {
        "anyio",
        "certifi",
        "dual-licensed",
        "httpx",
        "openssl",
        "readline-gpl",
        "typing-extensions",
        "vendored-helper",
    }
    assert components["httpx"].licenses == ["BSD-3-Clause"]
    assert components["certifi"].licenses == ["MPL-2.0"]  # license.name
    assert components["dual-licensed"].licenses == ["MIT OR GPL-3.0-or-later"]  # expression
    assert components["vendored-helper"].licenses == []
    assert components["openssl"].purl == "pkg:deb/debian/openssl@3.0.13-1~deb12u1?distro=debian-12"
    assert components["readline-gpl"].label == "readline-gpl 6.2.4"


def test_parse_sbom_handles_groups_and_odd_entries() -> None:
    doc = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "components": [
            {"group": "org.apache", "name": "commons-text", "version": 1.10},
            {"name": "no-version"},
            "not-a-component",
            {"version": "1.0"},
            {
                "name": "dupe-licenses",
                "version": "1",
                "licenses": [{"license": {"id": "MIT"}}, {"license": {"id": "MIT"}}],
            },
        ],
    }
    components = {c.name: c for c in parse_sbom(doc)}
    assert set(components) == {"org.apache/commons-text", "no-version", "dupe-licenses"}
    assert components["org.apache/commons-text"].version == "1.1"
    assert components["no-version"].version == ""
    assert components["dupe-licenses"].licenses == ["MIT"]
    assert parse_sbom({"bomFormat": "CycloneDX", "specVersion": "1.6"}) == []


@pytest.mark.parametrize(
    "document",
    [[], {"bomFormat": "SPDX"}, {"bomFormat": "CycloneDX", "components": {"a": 1}}],
)
def test_parse_sbom_rejects_non_cyclonedx(document: object) -> None:
    with pytest.raises(ValueError):
        parse_sbom(document)


def test_load_sbom_reports_unreadable_files(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot read SBOM"):
        load_sbom(broken)
    with pytest.raises(ValueError, match="cannot read SBOM"):
        load_sbom(tmp_path / "absent.json")


def test_diff_sbom_against_baseline(fixtures: Path) -> None:
    diff = diff_sbom(
        load_sbom(fixtures / "sbom" / "current.cdx.json"), load_sbom(fixtures / "sbom" / "baseline.cdx.json")
    )
    assert sorted(c.label for c in diff.added) == [
        "dual-licensed 1.0.0",
        "readline-gpl 6.2.4",
        "vendored-helper 0.1.0",
    ]
    assert diff.removed == []
    assert [(old.label, new.label) for old, new in diff.changed] == [("anyio 4.6.2", "anyio 4.7.0")]


def test_diff_sbom_normalizes_names_and_separates_ecosystems() -> None:
    baseline = [
        Component("typing_extensions", "4.12.2", "pkg:pypi/typing-extensions@4.12.2"),
        Component("zlib", "1.2", "pkg:deb/debian/zlib@1.2"),
        Component("left-pad", "1.0.0", "pkg:npm/left-pad@1.0.0"),
    ]
    current = [
        Component("Typing-Extensions", "4.12.2", "pkg:pypi/typing-extensions@4.12.2"),
        Component("zlib", "1.2", "pkg:pypi/zlib@1.2"),
    ]
    diff = diff_sbom(current, baseline)
    assert [c.purl for c in diff.added] == ["pkg:pypi/zlib@1.2"]
    assert sorted(c.purl for c in diff.removed) == ["pkg:deb/debian/zlib@1.2", "pkg:npm/left-pad@1.0.0"]
    assert diff.changed == []


def test_diff_sbom_with_multiple_versions() -> None:
    baseline = [Component("lib", "1.0"), Component("lib", "2.0")]
    current = [Component("lib", "2.0"), Component("lib", "2.1"), Component("lib", "3.0")]
    diff = diff_sbom(current, baseline)
    assert [(old.version, new.version) for old, new in diff.changed] == [("1.0", "2.1")]
    assert [c.version for c in diff.added] == ["3.0"]
    assert diff.removed == []


@pytest.mark.parametrize(
    ("licenses", "expected"),
    [
        (["GPL-3.0-only"], ["GPL-3.0-only"]),
        (["gpl-3.0-only"], ["gpl-3.0-only"]),
        (["GPL-2.0+"], ["GPL-2.0+"]),
        (["MIT"], []),
        (["MIT OR GPL-3.0-only"], []),
        (["MIT AND GPL-3.0-only"], ["GPL-3.0-only"]),
        (["(MIT OR Apache-2.0) AND AGPL-3.0-only"], ["AGPL-3.0-only"]),
        (["GPL-2.0-only WITH Classpath-exception-2.0"], ["GPL-2.0-only"]),
        (["GPL-3.0-only OR AGPL-3.0-only"], ["GPL-3.0-only", "AGPL-3.0-only"]),
        (["(MIT AND GPL-3.0-only"], ["GPL-3.0-only"]),
        (["MIT", "GPL-3.0-only"], ["GPL-3.0-only"]),
        (["GNU General Public License v3"], []),
        ([], []),
    ],
)
def test_license_violations(licenses: list[str], expected: list[str]) -> None:
    component = Component("pkg", "1.0", None, licenses)
    assert [license_id for _, license_id in license_violations([component], DENY)] == expected


def test_license_violations_are_unique_per_component() -> None:
    component = Component("pkg", "1.0", None, ["GPL-3.0-only", "GPL-3.0-only AND MIT"])
    assert license_violations([component], DENY) == [(component, "GPL-3.0-only")]


def test_fixture_sbom_is_cyclonedx_16(fixtures: Path) -> None:
    for name in ("baseline.cdx.json", "current.cdx.json"):
        document = json.loads((fixtures / "sbom" / name).read_text(encoding="utf-8"))
        assert document["specVersion"] == "1.6"
