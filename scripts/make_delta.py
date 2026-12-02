"""Write the delta between two macOS builds, which the in-app update downloads in place of the whole disk image.

Usage:
    python scripts/make_delta.py --old <.app or .dmg> --new <.app> --from <ver> --to <ver> --out <file.delta>
    python scripts/make_delta.py --find-base <new .dmg>

``--find-base`` prints the version and path, separated by a tab, of the disk image its delta starts from: the one
``DELTA_BASE_DMG`` names when set, else the highest earlier version of the same build beside the new one whose version
has a local git tag (a published release; ``release.sh`` creates the tag) and is a stable release. It prints nothing
when there is none: a client only reaches a delta from a version it can run, and the update check offers no
pre-release. The format is in
``bmpt.host.delta``.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

# Support direct invocation from a source checkout without installing the script.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bmpt.host import delta  # noqa: E402
from bmpt.host.updater import parse_version  # noqa: E402

BASE_VARIABLE = "DELTA_BASE_DMG"
_BUILD = re.compile(r"(?P<name>.+?)-(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)-macos-(?P<arch>arm64|x86_64)\.dmg")


def release_tags(repository: Path = Path(__file__).resolve().parents[1]) -> set[str]:
    """Return the repository's local tags, the versions published so far."""
    result = subprocess.run(["git", "-C", str(repository), "tag", "-l"], capture_output=True, text=True, check=True)
    return set(result.stdout.split())


def _build(dmg: Path) -> tuple[re.Match, tuple]:
    match = _BUILD.fullmatch(dmg.name)
    key = parse_version(match["version"]) if match else None
    if key is None:
        raise SystemExit(f"not a macOS build name: {dmg.name}")
    return match, key


def find_base(dmg: Path, tags: set[str], override: Path | None = None) -> tuple[str, Path] | None:
    """Find the disk image a new build's delta starts from.

    Args:
        dmg: The new build's disk image; its folder holds the earlier ones.
        tags: The versions published so far (``release_tags``).
        override: A base disk image named explicitly; it wins over the search.

    Returns:
        The version and path of the base: ``override``, else the highest earlier version of the same build in the
        new image's folder that is in ``tags``; None when there is none.

    Raises:
        SystemExit: A disk image's name is no build name, or ``override`` is missing, another build or not older.
    """
    new, goal = _build(dmg)
    if override is not None:
        match, key = _build(override)
        if (match["name"], match["arch"]) != (new["name"], new["arch"]) or key >= goal or not override.is_file():
            raise SystemExit(f"{BASE_VARIABLE} is no earlier build of {dmg.name}: {override}")
        return match["version"], override
    found = []
    for other in dmg.parent.iterdir():
        match = _BUILD.fullmatch(other.name)
        if not match or (match["name"], match["arch"]) != (new["name"], new["arch"]) or not other.is_file():
            continue
        key = parse_version(match["version"])
        # only a stable release is a base: the update check never offers pre-releases, so no client runs one
        if key is not None and key < goal and match["version"] in tags and key[3][0] == 1:
            found.append((key, match["version"], other))
    if not found:
        return None
    _, version, path = max(found)
    return version, path


def _detach(mount: Path) -> None:
    command = ["hdiutil", "detach", str(mount)]
    if subprocess.run(command, capture_output=True).returncode:
        subprocess.run([*command, "-force"], check=True, capture_output=True)


@contextmanager
def opened(path: Path) -> Iterator[Path]:
    """Yield the app at ``path``: the ``.app`` itself, or the one in a disk image, mounted read-only meanwhile.

    Raises:
        SystemExit: The disk image does not hold exactly one app.
        subprocess.CalledProcessError: The disk image cannot be mounted or detached.
    """
    if path.suffix != ".dmg":
        yield path
        return
    mount = Path(tempfile.mkdtemp(prefix="make-delta-"))
    try:
        subprocess.run(
            ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", str(mount), str(path)],
            check=True,
            capture_output=True,
        )
    except BaseException:
        mount.rmdir()
        raise
    try:
        apps = [app for app in mount.glob("*.app") if app.is_dir() and not app.is_symlink()]
        if len(apps) != 1:
            raise SystemExit(f"expected one app in {path.name}, found {len(apps)}")
        yield apps[0]
    finally:
        _detach(mount)
        mount.rmdir()


def main(argv: list[str] | None = None) -> int:
    """Write a delta, or print the base of one.

    Args:
        argv: Command-line arguments; None reads ``sys.argv``.

    Returns:
        The exit status, 0.

    Raises:
        SystemExit: Bad arguments, or builds a delta cannot be written from.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--find-base", type=Path, metavar="DMG")
    parser.add_argument("--old", type=Path, help="the base build's .app or .dmg")
    parser.add_argument("--new", type=Path, help="the new build's .app")
    parser.add_argument("--from", dest="source", help="the base build's version")
    parser.add_argument("--to", dest="target", help="the new build's version")
    parser.add_argument("--out", type=Path, help="the .delta file to write")
    args = parser.parse_args(argv)
    if args.find_base:
        override = os.environ.get(BASE_VARIABLE)
        base = find_base(args.find_base, release_tags(), Path(override) if override else None)
        if base:
            print(f"{base[0]}\t{base[1]}")
        return 0
    if not all((args.old, args.new, args.source, args.target, args.out)):
        parser.error("--old, --new, --from, --to and --out are required")
    try:
        with opened(args.old) as old, opened(args.new) as new:
            counts = delta.write_delta(old, new, args.source, args.target, args.out)
    except delta.DeltaError as e:
        raise SystemExit(f"cannot write the delta: {e}") from e
    print(
        f"Delta {args.source} -> {args.target}: {args.out} ({args.out.stat().st_size} bytes, "
        f"{counts['patch']} patched, {counts['whole']} whole)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
