"""The engine must stay importable and testable without Django (AGENTS.md 5.1)."""

import ast
import os
import subprocess
import sys
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[2] / "pulsewatch" / "engine"


def _imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module)
    return modules


def test_engine_never_imports_django_or_other_apps():
    offenders = []
    for path in sorted(ENGINE_DIR.glob("*.py")):
        for module in _imported_modules(path):
            top = module.split(".")[0]
            if top == "django" or (
                top == "pulsewatch" and not module.startswith("pulsewatch.engine")
            ):
                offenders.append(f"{path.name}: {module}")

    assert offenders == []


def test_engine_imports_without_django_settings():
    code = (
        "import sys, pulsewatch.engine.dns, pulsewatch.engine.http, pulsewatch.engine.ssl, "
        "pulsewatch.engine.tcp; "
        "sys.exit(1 if 'django' in sys.modules else 0)"
    )
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}

    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", code],
        cwd=ENGINE_DIR.parents[1],
        env=env,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr.decode()
