from __future__ import annotations

from pathlib import Path

from riskgate.diffutil import FileChange, parse_unified_diff
from riskgate.features import Features
from riskgate.policy import FEATURE_KEYS

FIXTURES = Path(__file__).parent / "fixtures"


def load_diff(name: str) -> list[FileChange]:
    return parse_unified_diff((FIXTURES / "diffs" / f"{name}.diff").read_text(encoding="utf-8"))


def change(
    path: str,
    status: str = "modified",
    added: list[str] | None = None,
    removed: list[str] | None = None,
    old_path: str | None = None,
) -> FileChange:
    return FileChange(path=path, old_path=old_path, status=status, added=added or [], removed=removed or [])


def features(
    changed_files: list[str] | None = None,
    values: dict[str, float] | None = None,
    **overrides: object,
) -> Features:
    """Hand-built features: every normalized value is 0 unless given."""
    files = changed_files if changed_files is not None else ["src/shop/cart.py"]
    all_values = dict.fromkeys(FEATURE_KEYS, 0.0) | (values or {})
    base: dict[str, object] = {
        "raw": dict.fromkeys(FEATURE_KEYS, 0),
        "values": all_values,
        "changed_files": files,
        "areas": sorted({path.rsplit("/", 1)[0] if "/" in path else "." for path in files}),
        "findings": [],
        "secrets_found": False,
        "max_severity": None,
        "license_violations": [],
        "verified_revert": False,
        "missing_inputs": [],
    }
    base.update(overrides)
    return Features(**base)  # type: ignore[arg-type]
