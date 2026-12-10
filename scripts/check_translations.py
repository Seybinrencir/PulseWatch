"""Fail when a locale has untranslated or fuzzy entries.

Run after `manage.py makemessages -l tr` so new strings in the code show up as
untranslated entries. Used by CI; needs only polib (a dev dependency).
"""

import sys
from pathlib import Path

import polib

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"


def main() -> int:
    failed = False
    for po_path in sorted(LOCALE_DIR.glob("*/LC_MESSAGES/django.po")):
        po = polib.pofile(str(po_path))
        problems = [("untranslated", e) for e in po.untranslated_entries()]
        problems += [("fuzzy", e) for e in po.fuzzy_entries()]
        rel = po_path.relative_to(LOCALE_DIR.parent)
        if not problems:
            print(f"{rel}: OK ({po.percent_translated()}% translated)")
            continue
        failed = True
        print(f"{rel}: {len(problems)} problem(s)")
        for kind, entry in problems:
            print(f"  [{kind}] {entry.msgid!r}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
