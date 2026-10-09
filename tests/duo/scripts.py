"""The scripts in scripts/duo, imported as modules for the tests."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "duo"


def load_script(name: str) -> ModuleType:
    """Import ``scripts/duo/<name>.py``; dataclasses need the module registered while it executes."""
    module_name = f"duo_script_{name}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


validator = load_script("validate_flows")
exporter = load_script("export_flow")
