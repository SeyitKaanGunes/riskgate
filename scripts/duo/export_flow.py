#!/usr/bin/env python3
"""Print a flow's bare ``definition`` as YAML, ready to paste into GitLab (AI > Flows > New flow).

The files in ``flows/`` use the AI Catalog sync wrapper (name, description, public, definition); the
GitLab UI takes only the definition. Comments are kept when the block can be cut out verbatim.

Usage: python scripts/duo/export_flow.py flows/riskgate-delivery.yml > /tmp/delivery.yml
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_flows import export_definition  # noqa: E402 - sibling script, importable once on sys.path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the bare flow definition YAML of a flows/*.yml file.")
    parser.add_argument("file", type=Path, help="flow file with a top-level `definition`")
    args = parser.parse_args(argv)
    try:
        definition = export_definition(args.file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"export_flow: {args.file}: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(definition)
    return 0


if __name__ == "__main__":
    sys.exit(main())
