"""Print the changelog section for a release tag, after checking that everything matches.

Usage: python scripts/release_notes.py v0.1.0

Fails when the tag differs from the version in config/settings/base.py or pyproject.toml,
or when CHANGELOG.md has no section for it. Used by the release workflow; needs only the
standard library.
"""

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ReleaseError(Exception):
    pass


def release_notes(tag: str, root: Path = ROOT) -> str:
    version = tag.removeprefix("v")
    settings = (root / "config/settings/base.py").read_text(encoding="utf-8")
    match = re.search(r'^PULSEWATCH_VERSION = "(.+)"$', settings, re.MULTILINE)
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    found = {
        "config/settings/base.py": match[1] if match else None,
        "pyproject.toml": pyproject["project"]["version"],
    }
    for name, value in found.items():
        if value != version:
            raise ReleaseError(f"tag {tag} does not match version {value} in {name}")

    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    section = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )
    if section is None or not section[1].strip():
        raise ReleaseError(f"CHANGELOG.md has no section for {version}")
    return section[1].strip() + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        sys.stdout.write(release_notes(sys.argv[1]))
    except ReleaseError as exc:
        sys.exit(f"error: {exc}")
