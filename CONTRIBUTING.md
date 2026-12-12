# Contributing

Thanks for helping with PulseWatch. Bug reports, translations and pull requests are welcome.

## Before you start

- **Bugs:** open an issue with the steps to reproduce it and your version. Remove tokens, passwords and private URLs from logs.
- **Features:** open an issue first. The scope of each release is fixed (see the roadmap in the [README](README.md#roadmap)); new ideas get the label `later`.
- **Security problems:** see [SECURITY.md](SECURITY.md), not the issue tracker.

## Setup

See [Development](README.md#development) in the README. The architecture and its rules are in [AGENTS.md](AGENTS.md); please read the section about the part you change. Three of them matter most:

- `pulsewatch/engine` never imports Django.
- Every outgoing HTTP request goes through `engine/netguard.py`.
- Secrets never appear in logs, error messages or pages.

## Pull requests

1. Branch off `main`.
2. Add tests. Tests never touch the real network.
3. Wrap every text users can see for translation and add the Turkish one (below). If you do not speak Turkish, say so in the pull request.
4. Run what CI runs:

   ```bash
   uv run ruff check . && uv run ruff format .
   uv run mypy pulsewatch config
   uv run mypy --strict pulsewatch/engine
   uv run python scripts/check_translations.py
   uv run pytest
   ```

5. Write commit messages as [Conventional Commits](https://www.conventionalcommits.org/), e.g. `fix(checks): ...`, in English.

CI also runs the tests on Python 3.12 and PostgreSQL, which can fail where your machine does not.

## Translations

```bash
uv run python manage.py makemessages -l tr --no-obsolete --no-location --ignore ".venv/*" --ignore "tests/*"
# edit locale/tr/LC_MESSAGES/django.po
uv run python scripts/check_translations.py
```

`makemessages` needs GNU gettext. Stored codes, logs and webhook keys stay English.

## Releasing (maintainer)

1. Set the version in `config/settings/base.py` (`PULSEWATCH_VERSION`) and `pyproject.toml`, then run `uv lock`.
2. Move the entries under `Unreleased` in `CHANGELOG.md` to a section such as `## [0.2.0] - 2027-01-31`.
3. Merge this to `main` and wait for CI.
4. Tag it: `git tag v0.2.0 && git push origin v0.2.0`.

The release workflow checks that the versions match, runs CI, publishes the image to GHCR for amd64 and arm64, and creates the GitHub release from the changelog. A tag such as `v0.2.0-rc.1` makes a pre-release and does not move `latest`.
