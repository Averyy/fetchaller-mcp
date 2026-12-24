"""Print one version's CHANGELOG.md section as GitHub release notes.

GitHub renders every newline in a release body as a line break, so wrapped
lines are joined. See "How an image is published" in docs/testing.md.
"""

import argparse
import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
_BLOCK_START = re.compile(r"\s*(?:[-*+] |\d+\. |#|\||>|```)")


def _unwrap(section: str) -> str:
    lines: list[str] = []
    fenced = False
    for line in section.splitlines():
        fence = line.lstrip().startswith("```")
        joins = (
            not fenced
            and line.strip()
            and lines
            and lines[-1].strip()
            and not lines[-1].lstrip().startswith(("```", "#", "|"))
            and not _BLOCK_START.match(line)
        )
        if joins:
            lines[-1] = f"{lines[-1].rstrip()} {line.strip()}"
        else:
            lines.append(line.rstrip())
        if fence:
            fenced = not fenced
    return "\n".join(lines).strip()


def release_notes(changelog: str, version: str) -> str:
    match = re.search(
        rf"^## {re.escape(version)} \((\d{{4}}-\d{{2}}-\d{{2}})\)\n(.*?)(?=^## |\Z)",
        changelog,
        re.M | re.S,
    )
    if match is None or not match.group(2).strip():
        raise SystemExit(f"CHANGELOG.md has no dated section for {version}")
    return (
        f"Released {match.group(1)}.\n\n{_unwrap(match.group(2))}\n\n"
        "After updating, restart your MCP server.\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="for example 3.9.4 or v3.9.4")
    version = parser.parse_args().version.removeprefix("v")
    sys.stdout.write(release_notes(CHANGELOG.read_text(encoding="utf-8"), version))


if __name__ == "__main__":
    main()
