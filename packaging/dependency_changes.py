"""Show which package versions changed in `uv.lock` since the last commit.

Prints one row per changed package as a plain-text table, ready to paste into
the commit message of a dependency update. A long "Pulled in by" list continues
on the next lines, so every line fits a commit body. The "Pulled in by" column
is best-effort: it names `pyproject.toml` for a direct dependency, the `[extra]`
that lists the package, or the packages that require it.

A package the lock holds in two versions, split by Python version, shows both,
e.g. `12.3.0 ➜ 12.3.0 / 13.0.0`.

Exits with status 1 when anything changed, so `just requirements` fails while
the committed lock is out of date.
"""

import subprocess
import sys
import textwrap
import tomllib
from collections import defaultdict
from pathlib import Path

ARROW = "➜"
HEADERS = ("Package", "Version change", "Pulled in by")
PROJECT = "easyspeak-linux"
WIDTH = 80


def version_key(version):
    """Sort versions by their numeric parts, so 1.10 comes after 1.9."""
    return tuple(int(part) if part.isdigit() else -1 for part in version.split("."))


def versions_by_name(lock):
    """Collect each package's locked versions; a split package has several."""
    versions = defaultdict(set)
    for package in lock.get("package", []):
        if "version" in package:
            versions[package["name"]].add(package["version"])
    return versions


def pulled_in_by(lock):
    """Name, for every locked package, what makes the project depend on it."""
    packages = lock.get("package", [])
    project = next((p for p in packages if p["name"] == PROJECT), {})
    direct = {dep["name"] for dep in project.get("dependencies", [])}
    extras = {
        extra: {dep["name"] for dep in deps}
        for extra, deps in project.get("optional-dependencies", {}).items()
    }
    requirers = defaultdict(set)
    for package in packages:
        if package["name"] == PROJECT:
            continue
        optional = package.get("optional-dependencies", {}).values()
        for dep in [
            *package.get("dependencies", []),
            *(d for deps in optional for d in deps),
        ]:
            requirers[dep["name"]].add(package["name"])

    def label(name):
        if name in direct:
            return "pyproject.toml"
        listed_in = sorted(
            extra for extra, members in extras.items() if name in members
        )
        if len(listed_in) >= 3:
            return "(direct)"
        if listed_in:
            return ", ".join(f"[{extra}]" for extra in listed_in)
        return ", ".join(sorted(requirers.get(name, {"?"})))

    return {package["name"]: label(package["name"]) for package in packages}


def changes(before, after):
    """List `(package, version change, pulled in by)` for every changed package."""
    old, new = versions_by_name(before), versions_by_name(after)
    labels = pulled_in_by(after)
    rows = []
    for name in sorted(set(old) | set(new)):
        was, now = old.get(name, set()), new.get(name, set())
        removed, added = was - now, now - was
        if not (removed or added):
            continue
        if removed and added:
            was, now = removed, added
        was, now = (" / ".join(sorted(v, key=version_key)) or "—" for v in (was, now))
        rows.append((name, f"{was} {ARROW} {now}", labels.get(name, "?")))
    return rows


def table(rows):
    """Lay the rows out in columns, each underlined as wide as its content."""
    name_width = max(len(HEADERS[0]), *(len(name) for name, _, _ in rows))
    version_width = max(len(HEADERS[1]), *(len(version) for _, version, _ in rows))
    indent = " " * (name_width + version_width + 4)
    wrapped = [
        textwrap.wrap(
            by, WIDTH - len(indent), break_on_hyphens=False, break_long_words=False
        )
        for _, _, by in rows
    ]
    by_width = max(len(HEADERS[2]), *(len(line) for lines in wrapped for line in lines))
    lines = [
        f"{HEADERS[0]:<{name_width}}  {HEADERS[1]:<{version_width}}  {HEADERS[2]}",
        f"{'-' * name_width}  {'-' * version_width}  {'-' * by_width}",
    ]
    for (name, version, _), by_lines in zip(rows, wrapped, strict=True):
        lines.append(f"{name:<{name_width}}  {version:<{version_width}}  {by_lines[0]}")
        lines.extend(f"{indent}{line}" for line in by_lines[1:])
    return "\n".join(lines)


def main():
    """Print the table of changed packages; return 1 when there are any."""
    committed = subprocess.run(
        ["git", "show", "HEAD:uv.lock"], capture_output=True, check=True
    ).stdout
    before = tomllib.loads(committed.decode())
    after = tomllib.loads(Path("uv.lock").read_text(encoding="utf-8"))
    rows = changes(before, after)
    if not rows:
        return 0
    print(table(rows))
    return 1


if __name__ == "__main__":
    sys.exit(main())
