from __future__ import annotations

import pytest

from riskgate.areas import area_of, areas_of, normalize_path


@pytest.mark.parametrize(
    ("path", "area"),
    [
        ("src/riskgate/ledger/app.py", "src/riskgate/ledger"),
        ("src/riskgate/cli.py", "src/riskgate"),
        ("README.md", "."),
        ("infra/terraform/main.tf", "infra/terraform"),
        ("a/b/c/d/e.py", "a/b/c"),
        ("./docs/x.md", "docs"),
        ("/Dockerfile", "."),
        ("docs\\guide\\setup.md", "docs/guide"),
    ],
)
def test_area_of(path: str, area: str) -> None:
    assert area_of(path) == area


def test_areas_of_is_sorted_and_unique() -> None:
    assert areas_of(["src/riskgate/cli.py", "README.md", "src/riskgate/policy.py", "a/b/c/d.py"]) == [
        ".",
        "a/b/c",
        "src/riskgate",
    ]
    assert areas_of([]) == []


def test_normalize_path() -> None:
    assert normalize_path("././src/a.py") == "src/a.py"
    assert normalize_path(" /src/a.py ") == "src/a.py"
