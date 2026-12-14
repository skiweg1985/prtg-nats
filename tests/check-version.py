#!/usr/bin/env python3
"""Check that every file naming the version names the same one.

The version lives in four places - see docs/releases.md - and a release or
test version that forgets one ships a package that calls itself something
else than its changelog does. Nothing would notice until somebody compared
them by hand.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# A release (0.2.0) or a test version on dev (0.2.0-dev.3). Anything else -
# an rc, a build suffix - is not part of the process and is refused rather
# than silently compared.
VERSION = re.compile(r"^\d+\.\d+\.\d+(-dev\.[1-9]\d*)?$")


def changelog_version() -> str:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(r"^## (\S+)", text, re.MULTILINE)
    return match.group(1) if match else "<no ## heading>"


def main() -> int:
    pyproject = tomllib.loads(
        (ROOT / "web/backend/pyproject.toml").read_text(encoding="utf-8")
    )
    package = json.loads(
        (ROOT / "web/frontend/package.json").read_text(encoding="utf-8")
    )
    lock = json.loads(
        (ROOT / "web/frontend/package-lock.json").read_text(encoding="utf-8")
    )
    found = {
        "web/backend/pyproject.toml": pyproject["project"]["version"],
        "web/frontend/package.json": package["version"],
        "web/frontend/package-lock.json": lock["version"],
        'web/frontend/package-lock.json packages[""]': lock["packages"][""][
            "version"
        ],
        "CHANGELOG.md": changelog_version(),
    }

    failed = False
    for place, version in found.items():
        if not VERSION.match(version):
            print(f"{place}: {version!r} is not X.Y.Z or X.Y.Z-dev.N")
            failed = True
    if len(set(found.values())) > 1:
        print("the version files disagree:")
        for place, version in found.items():
            print(f"  {version:<16} {place}")
        failed = True

    if failed:
        return 1
    print(f"version is consistent: {found['CHANGELOG.md']} in {len(found)} places")
    return 0


if __name__ == "__main__":
    sys.exit(main())
