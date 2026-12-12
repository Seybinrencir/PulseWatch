"""The release workflow refuses a tag that does not match the code or the changelog."""

import pytest
from django.conf import settings

from scripts.release_notes import ReleaseError, release_notes

CHANGELOG = """# Changelog

## [Unreleased]

## [1.2.0] - 2026-01-02

### Added

- New thing.

## [1.1.0] - 2026-01-01

- Old thing.
"""


@pytest.fixture
def project(tmp_path):
    def _project(code="1.2.0", package="1.2.0", changelog=CHANGELOG):
        (tmp_path / "config/settings").mkdir(parents=True, exist_ok=True)
        (tmp_path / "config/settings/base.py").write_text(f'PULSEWATCH_VERSION = "{code}"\n')
        (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{package}"\n')
        (tmp_path / "CHANGELOG.md").write_text(changelog)
        return tmp_path

    return _project


def test_prints_only_its_own_section(project):
    assert release_notes("v1.2.0", project()) == "### Added\n\n- New thing.\n"


@pytest.mark.parametrize(
    ("versions", "message"),
    [
        ({"code": "1.1.0"}, "base.py"),
        ({"package": "1.1.0"}, "pyproject.toml"),
        ({"changelog": "# Changelog\n\n## [Unreleased]\n"}, "no section"),
        ({"changelog": "## [1.2.0] - 2026-01-02\n\n## [1.1.0]\n\n- x\n"}, "no section"),
    ],
)
def test_refuses_a_mismatch(project, versions, message):
    with pytest.raises(ReleaseError, match=message):
        release_notes("v1.2.0", project(**versions))


def test_this_repository_is_consistent():
    """The version in the code always has a changelog section."""
    assert release_notes(f"v{settings.PULSEWATCH_VERSION}")
