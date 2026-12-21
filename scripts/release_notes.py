"""Print the CHANGELOG.md entry for a YIA release tag."""

import argparse
import re
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"


def release_notes(changelog, tag):
    version = tag.removeprefix("v")
    entries = []
    for section in re.split(r"^##[ \t]+", changelog, flags=re.MULTILINE)[1:]:
        heading, _, body = section.partition("\n")
        if heading.partition(" ")[0] == version:
            entries.append(body.strip())
    if len(entries) != 1 or not entries[0]:
        raise ValueError(f"Expected exactly one non-empty CHANGELOG.md entry for {tag}")
    return entries[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="Release tag (vX.Y.Z)")
    args = parser.parse_args()
    try:
        print(release_notes(CHANGELOG.read_text(encoding="utf-8"), args.tag))
    except ValueError as exc:
        parser.error(str(exc))
