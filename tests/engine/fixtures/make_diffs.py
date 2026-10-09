"""Regenerate the diff fixtures in ``diffs/`` with real git, so headers and hunks are authentic.

Usage: python tests/engine/fixtures/make_diffs.py  (needs git; the output is committed)
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

OUT = Path(__file__).parent / "diffs"
ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.com",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.com",
    "GIT_AUTHOR_DATE": "2026-10-01T12:00:00Z",
    "GIT_COMMITTER_DATE": "2026-10-01T12:00:00Z",
}

CART = '''"""Shopping cart totals."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Line:
    sku: str
    unit_price_cents: int
    quantity: int


def subtotal(lines: list[Line]) -> int:
    return sum(line.unit_price_cents * line.quantity for line in lines)


def total(lines: list[Line], tax_rate: float) -> int:
    return round(subtotal(lines) * (1 + tax_rate))
'''

TEST_CART = """from shop.cart import Line, subtotal, total


def test_subtotal_sums_lines():
    lines = [Line("a", 250, 2), Line("b", 100, 1)]
    assert subtotal(lines) == 600


def test_total_applies_tax():
    lines = [Line("a", 1000, 1)]
    assert total(lines, 0.2) == 1200


def test_empty_cart_is_free():
    assert subtotal([]) == 0
    assert total([], 0.2) == 0
"""

README = """# Shop

A tiny shop service.

## Running

    make run
"""

SETUP_DOC = """# Setup

1. Install Python 3.12.
2. Run `make install`.
"""

MAIN_TF = """resource "google_cloud_run_v2_service" "shop" {
  name     = "shop"
  location = var.region

  template {
    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }
    containers {
      image = var.image
    }
  }
}
"""

POLICY = """version: 1
thresholds:
  hands_off_below: 0.30
  assisted_at_or_above: 0.70
bias: -2.4
"""

PYPROJECT = """[project]
name = "shop"
version = "0.1.0"
dependencies = [
  "httpx>=0.28",
]
"""

UV_LOCK = """version = 1

[[package]]
name = "httpx"
version = "0.28.1"
"""

SCHEMA_SQL = """-- users table
CREATE TABLE users (id INTEGER PRIMARY KEY);
-- orders table
CREATE TABLE orders (id INTEGER PRIMARY KEY);
"""


LONG_LINES = [f"line {i}\n" for i in range(1, 41)]


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, env=ENV, capture_output=True, check=True)
    return result.stdout.decode("utf-8")


def write(repo: Path, rel: str, text: str | bytes) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_bytes(text.encode("utf-8"))


def base_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "core.autocrlf", "false")
    write(repo, "README.md", README)
    write(repo, "docs/guide/setup.md", SETUP_DOC)
    write(repo, "src/shop/__init__.py", "")
    write(repo, "src/shop/cart.py", CART)
    write(repo, "tests/shop/test_cart.py", TEST_CART)
    write(repo, "infra/terraform/main.tf", MAIN_TF)
    write(repo, ".riskgate/policy.yml", POLICY)
    write(repo, "pyproject.toml", PYPROJECT)
    write(repo, "uv.lock", UV_LOCK)
    write(repo, "db/schema.sql", SCHEMA_SQL)
    write(repo, "docs/old name.md", "Legacy notes\nkept for history\n")
    write(repo, "scripts/run.sh", "#!/bin/sh\necho run\n")
    write(repo, "docs/long.md", "".join(LONG_LINES))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


def scenario(name: str, mutate) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = base_repo(Path(tmp))
        git(repo, "checkout", "-q", "-b", "change")
        mutate(repo)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", name)
        diff = git(
            repo,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "-M",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "main...change",
            "--",
        )
        (OUT / f"{name}.diff").write_bytes(diff.encode("utf-8"))


def docs_only(repo: Path) -> None:
    write(repo, "README.md", README + "\n## Contributing\n\nOpen an issue with the `riskgate` label.\n")
    write(repo, "docs/guide/setup.md", SETUP_DOC + "3. Copy `.env.example` to `.env`.\n")


def small_feature(repo: Path) -> None:
    write(
        repo,
        "src/shop/cart.py",
        CART
        + '''

def apply_discount(lines: list[Line], percent: int) -> int:
    """Subtotal after a whole-percent discount, never below zero."""
    if not 0 <= percent <= 100:
        raise ValueError(f"discount must be 0..100, got {percent}")
    return subtotal(lines) * (100 - percent) // 100
''',
    )
    write(
        repo,
        "tests/shop/test_cart.py",
        TEST_CART.replace(
            "from shop.cart import Line, subtotal, total",
            "import pytest\n\nfrom shop.cart import Line, apply_discount, subtotal, total",
        )
        + """

def test_apply_discount():
    assert apply_discount([Line("a", 1000, 1)], 25) == 750


def test_apply_discount_rejects_bad_percent():
    with pytest.raises(ValueError):
        apply_discount([], 101)
""",
    )


def infra_change(repo: Path) -> None:
    write(
        repo,
        "infra/terraform/main.tf",
        MAIN_TF.replace("min_instance_count = 0", "min_instance_count = 1").replace(
            "max_instance_count = 3", "max_instance_count = 5"
        ),
    )


def policy_edit(repo: Path) -> None:
    write(repo, ".riskgate/policy.yml", POLICY.replace("hands_off_below: 0.30", "hands_off_below: 0.45"))


def tests_weakened(repo: Path) -> None:
    write(
        repo,
        "src/shop/cart.py",
        CART.replace(
            "return round(subtotal(lines) * (1 + tax_rate))", "return int(subtotal(lines) * (1 + tax_rate))"
        ),
    )
    weakened = TEST_CART.replace(
        """def test_total_applies_tax():
    lines = [Line("a", 1000, 1)]
    assert total(lines, 0.2) == 1200


""",
        "",
    ).replace(
        "from shop.cart import Line, subtotal, total",
        "import pytest\n\nfrom shop.cart import Line, subtotal, total",
    )
    weakened = weakened.replace(
        "def test_empty_cart_is_free():", '@pytest.mark.skip(reason="flaky")\ndef test_empty_cart_is_free():'
    )
    write(repo, "tests/shop/test_cart.py", weakened)


def revert(repo: Path) -> None:
    write(
        repo,
        "src/shop/cart.py",
        CART.replace(
            "    return sum(line.unit_price_cents * line.quantity for line in lines)\n",
            "    total_cents = 0\n    for line in lines:\n        total_cents += line.unit_price_cents * line.quantity\n    return total_cents\n",
        ),
    )


def secret(repo: Path) -> None:
    write(
        repo, "src/shop/settings.py", 'PAYMENT_API_KEY = "replace-me-fixture-value"\nREGION = "us-central1"\n'
    )
    write(
        repo,
        "tests/shop/test_settings.py",
        'from shop import settings\n\n\ndef test_region():\n    assert settings.REGION == "us-central1"\n',
    )


def tiny_change(repo: Path) -> None:
    write(
        repo,
        "src/shop/cart.py",
        CART.replace("round(subtotal(lines) * (1 + tax_rate))", "round(subtotal(lines) * (1.0 + tax_rate))"),
    )
    write(
        repo,
        "tests/shop/test_cart.py",
        TEST_CART.replace(
            "assert total(lines, 0.2) == 1200",
            "assert total(lines, 0.2) == 1200\n    assert total(lines, 0.0) == 1000",
        ),
    )


def dependency_change(repo: Path) -> None:
    write(
        repo,
        "pyproject.toml",
        PYPROJECT.replace('  "httpx>=0.28",\n', '  "httpx>=0.28",\n  "readline-gpl>=6.2",\n'),
    )
    write(repo, "uv.lock", UV_LOCK + '\n[[package]]\nname = "readline-gpl"\nversion = "6.2.4"\n')
    write(
        repo,
        "src/shop/cli.py",
        'import readline_gpl\n\n\ndef prompt() -> str:\n    return readline_gpl.input("> ")\n',
    )
    write(
        repo,
        "tests/shop/test_cli.py",
        "from shop import cli\n\n\ndef test_prompt_exists():\n    assert callable(cli.prompt)\n",
    )


def edge_cases(repo: Path) -> None:
    # rename with edits, pure rename with spaces, deletion, binary addition, mode change, SQL comment removal,
    # a unicode path, no newline at end of file, and multiple hunks in one file.
    git(repo, "mv", "src/shop/cart.py", "src/shop/basket.py")
    write(
        repo,
        "src/shop/basket.py",
        CART.replace('"""Shopping cart totals."""', '"""Basket totals (renamed from cart)."""'),
    )
    git(repo, "mv", "docs/old name.md", "docs/new name.md")
    git(repo, "rm", "-q", "uv.lock")
    write(repo, "docs/assets/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256)))
    os.chmod(repo / "scripts/run.sh", 0o744)  # git records any user-executable file as 100755
    git(repo, "update-index", "--chmod=+x", "scripts/run.sh")
    write(repo, "db/schema.sql", SCHEMA_SQL.replace("-- orders table\n", ""))
    write(repo, "docs/café notes.md", "Bonjour\nno trailing newline")
    lines = list(LONG_LINES)
    lines[2] = "line 3 changed\n"
    lines[35] = "line 36 changed\n"
    write(repo, "docs/long.md", "".join(lines))


SCENARIOS = [
    ("docs_only", docs_only),
    ("small_feature", small_feature),
    ("infra_change", infra_change),
    ("policy_edit", policy_edit),
    ("tests_weakened", tests_weakened),
    ("revert", revert),
    ("secret", secret),
    ("tiny_change", tiny_change),
    ("dependency_change", dependency_change),
    ("edge_cases", edge_cases),
]


def main() -> None:
    for name, mutate in SCENARIOS:
        scenario(name, mutate)
        print(f"wrote {OUT / (name + '.diff')}")


if __name__ == "__main__":
    main()
