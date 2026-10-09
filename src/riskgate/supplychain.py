"""Supply-chain signals: CycloneDX SBOM loading, SBOM diff against a baseline, license deny list."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_SPDX_TOKEN = re.compile(r"\(|\)|[^\s()]+")


@dataclass
class Component:
    name: str
    version: str
    purl: str | None = None
    licenses: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        """``name version`` as shown in reports."""
        return f"{self.name} {self.version}".strip()

    @property
    def key(self) -> tuple[str, str]:
        """Identity across versions: package ecosystem (from the purl) plus normalized name."""
        ecosystem = ""
        if self.purl and self.purl.startswith("pkg:"):
            ecosystem = self.purl[4:].split("/", 1)[0].lower()
        return ecosystem, normalize_package_name(self.name)


def normalize_package_name(name: str) -> str:
    """PEP 503 style normalization so ``Foo_Bar`` and ``foo-bar`` compare equal."""
    return re.sub(r"[-_.]+", "-", name.strip().lower())


@dataclass
class SbomDiff:
    added: list[Component] = field(default_factory=list)
    removed: list[Component] = field(default_factory=list)
    changed: list[tuple[Component, Component]] = field(default_factory=list)  # (baseline, current)


def load_sbom(path: str | Path) -> list[Component]:
    """Load the components of a CycloneDX JSON SBOM (nested components are flattened)."""
    file = Path(path)
    try:
        document = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{file}: cannot read SBOM: {exc}") from exc
    return parse_sbom(document, source=str(file))


def parse_sbom(document: Any, source: str = "SBOM") -> list[Component]:
    if not isinstance(document, dict) or document.get("bomFormat") != "CycloneDX":
        raise ValueError(f"{source}: not a CycloneDX JSON document")
    components = document.get("components", [])
    if not isinstance(components, list):
        raise ValueError(f"{source}: 'components' must be a list")
    return sorted(_flatten(components), key=lambda c: (c.name, c.version))


def _flatten(items: Iterable[Any]) -> Iterable[Component]:
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        group = item.get("group")
        name = f"{group}/{item['name']}" if isinstance(group, str) and group else item["name"]
        purl = item.get("purl")
        yield Component(
            name=name,
            version=str(item.get("version") or ""),
            purl=purl if isinstance(purl, str) else None,
            licenses=_licenses(item.get("licenses")),
        )
        nested = item.get("components")
        if isinstance(nested, list):
            yield from _flatten(nested)


def _licenses(entries: Any) -> list[str]:
    """License ids, names or SPDX expressions from a CycloneDX ``licenses`` array."""
    if not isinstance(entries, list):
        return []
    found: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        value: Any = entry.get("expression")
        if not isinstance(value, str):
            license_ = entry.get("license")
            value = (license_.get("id") or license_.get("name")) if isinstance(license_, dict) else None
        if isinstance(value, str) and value.strip() and value.strip() not in found:
            found.append(value.strip())
    return found


def diff_sbom(current: Iterable[Component], baseline: Iterable[Component]) -> SbomDiff:
    """Compare SBOMs by package identity; a version bump is ``changed``, not added plus removed."""
    current_by_key = _versions_by_key(current)
    baseline_by_key = _versions_by_key(baseline)
    diff = SbomDiff()
    for key in sorted(current_by_key.keys() | baseline_by_key.keys()):
        now = current_by_key.get(key, {})
        before = baseline_by_key.get(key, {})
        new_versions = sorted(now.keys() - before.keys())
        old_versions = sorted(before.keys() - now.keys())
        for old_version, new_version in zip(old_versions, new_versions, strict=False):
            diff.changed.append((before[old_version], now[new_version]))
        paired = min(len(old_versions), len(new_versions))
        diff.added.extend(now[version] for version in new_versions[paired:])
        diff.removed.extend(before[version] for version in old_versions[paired:])
    return diff


def _versions_by_key(components: Iterable[Component]) -> Mapping[tuple[str, str], dict[str, Component]]:
    grouped: dict[tuple[str, str], dict[str, Component]] = defaultdict(dict)
    for component in components:
        grouped[component.key].setdefault(component.version, component)
    return grouped


def license_violations(
    components: Iterable[Component], denylist: Iterable[str]
) -> list[tuple[Component, str]]:
    """Components whose license cannot be satisfied without a denied license.

    SPDX expressions are evaluated: ``MIT OR GPL-3.0-only`` is acceptable (MIT can be chosen),
    ``MIT AND GPL-3.0-only`` is not. Matching is case-insensitive and ``GPL-2.0+`` counts as ``GPL-2.0``.
    """
    denied = {item.lower() for item in denylist}
    violations: list[tuple[Component, str]] = []
    for component in components:
        for license_expression in component.licenses:
            for license_id in _denied_ids(license_expression, denied):
                if (component, license_id) not in violations:
                    violations.append((component, license_id))
    return violations


def _denied_ids(expression: str, denied: set[str]) -> list[str]:
    tokens = _SPDX_TOKEN.findall(expression)
    if len(tokens) <= 1:
        return [expression] if _is_denied(expression, denied) else []
    try:
        acceptable, _ = _parse_or(tokens, 0, denied)
    except IndexError:
        acceptable = False
    if acceptable:
        return []
    return [
        token
        for token in tokens
        if token.upper() not in ("AND", "OR", "WITH", "(", ")") and _is_denied(token, denied)
    ]


def _is_denied(license_id: str, denied: set[str]) -> bool:
    lowered = license_id.lower()
    return lowered in denied or (lowered.endswith("+") and lowered[:-1] in denied)


def _parse_or(tokens: list[str], index: int, denied: set[str]) -> tuple[bool, int]:
    acceptable, index = _parse_and(tokens, index, denied)
    while index < len(tokens) and tokens[index].upper() == "OR":
        right, index = _parse_and(tokens, index + 1, denied)
        acceptable = acceptable or right
    return acceptable, index


def _parse_and(tokens: list[str], index: int, denied: set[str]) -> tuple[bool, int]:
    acceptable, index = _parse_atom(tokens, index, denied)
    while index < len(tokens) and tokens[index].upper() == "AND":
        right, index = _parse_atom(tokens, index + 1, denied)
        acceptable = acceptable and right
    return acceptable, index


def _parse_atom(tokens: list[str], index: int, denied: set[str]) -> tuple[bool, int]:
    if tokens[index] == "(":
        acceptable, index = _parse_or(tokens, index + 1, denied)
        return acceptable, index + 1  # skip ")"
    acceptable = not _is_denied(tokens[index], denied)
    index += 1
    if index < len(tokens) and tokens[index].upper() == "WITH":
        index += 2  # an exception does not change which license applies
    return acceptable, index
