"""Code areas: the unit at which RiskGate tracks runtime trust.

An area is the directory of a changed file, truncated to its first three segments, so trust
accumulates per component (``src/riskgate/ledger``) rather than per file.
"""

from __future__ import annotations

from collections.abc import Iterable

MAX_AREA_DEPTH = 3
ROOT_AREA = "."


def normalize_path(path: str) -> str:
    """Return a repository-relative POSIX path without a leading ``./`` or ``/``."""
    normalized = path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/")


def area_of(path: str) -> str:
    """Map a file path to its area: the directory part, truncated to its first 3 segments."""
    segments = [segment for segment in normalize_path(path).split("/") if segment]
    directories = segments[:-1]
    if not directories:
        return ROOT_AREA
    return "/".join(directories[:MAX_AREA_DEPTH])


def areas_of(paths: Iterable[str]) -> list[str]:
    """Return the sorted unique areas of ``paths``."""
    return sorted({area_of(path) for path in paths})
