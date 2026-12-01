"""Update check and in-app update from the project's GitHub releases.

Releases are tagged with the bare version (e.g. ``0.1.0-alpha``) and carry the platform builds plus one ``.md5`` file
per build (``<hash>  <file name>``), and the App's short release notes as ``release-notes.md``. An update downloads the
build for this platform, checks its MD5, and swaps it in after the app quits: a small script waits for the process to
end, replaces the program and starts it again.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import plistlib
import re
import shlex
import subprocess
import sys
import sysconfig
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..core import devmode
from ..core.errors import ServiceError
from bmpt.engine import get_version_info

logger = logging.getLogger(__name__)

REPO = "Clench5676/BlueArchive-Modding-and-Patching-Tool"
API = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
USER_AGENT = "Blue-Archive-Modding-and-Patching-Tool-updater"
CHUNK = 1 << 16
# The short notes the update popup shows; the release body, which may be longer, is the fallback.
NOTES_ASSET = "release-notes.md"
NOTES_LIMIT = 256 * 1024  # bytes; a larger notes asset is ignored
NOTES_TIMEOUT = 5.0  # seconds

_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def parse_version(text: str) -> tuple | None:
    """Return a sortable key following SemVer 2.0.0 precedence, or None when ``text`` is not a version.

    A leading ``v`` and build metadata are allowed. A version without a pre-release ranks above the same version with
    one; pre-release identifiers compare one by one, numbers numerically and below any text. The key's fourth item
    starts with 0 for a pre-release and 1 for a release.
    """
    m = _SEMVER.match(text.strip())
    if not m:
        return None
    core = tuple(int(x) for x in m.group(1, 2, 3))
    pre = m.group(4)
    if not pre:
        return core + ((1,),)
    ids = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return core + ((0, ids),)


def prerelease_previews(version: str) -> bool:
    """Whether a version is a SemVer pre-release, development's ``-dev`` included.

    Pre-releases show the features kept out of releases: Troubleshoot Mods and the tours approved for pre-releases.
    """
    key = parse_version(version) if isinstance(version, str) else None
    return key is not None and key[3][0] == 0


def button_size_tags(version: str) -> bool:
    """Whether a version shows the button size tags.

    They mark pre-release builds and development runs, but not a packaged release candidate (``-rc...``), which shows
    the App as a stable release will.
    """
    if not prerelease_previews(version):
        return False
    pre = version.strip().split("-", 1)[1]
    return pre.endswith("-dev") or pre == "dev" or not pre.startswith("rc")


def current_version() -> str:
    """Return this build's version; development runs report ``<version>-dev``."""
    return get_version_info().get("version") or "0.0.0"


def is_compiled() -> bool:
    """Whether this is a packaged build rather than a run from source."""
    return "__compiled__" in globals() or getattr(sys, "frozen", False)


@dataclass
class Asset:
    """A file attached to a GitHub release: its name, download URL and size in bytes (0 when unknown)."""

    name: str
    url: str
    size: int

    def to_json(self) -> dict:
        """Return what the front end shows of it: name and size."""
        return {"name": self.name, "size": self.size}


@dataclass
class UpdateInfo:
    """A newer release: its version (without ``v``), this build's version, its release page and notes.

    ``asset`` and ``checksum`` are this platform's build and its ``.md5`` file, None when the release has none;
    ``installable`` says whether this build can download and swap it in by itself. ``notes`` starts as the release
    body; ``notes_asset`` is the release's short notes file, which ``check`` reads in its place.
    """

    version: str
    current: str
    page: str
    asset: Asset | None
    checksum: Asset | None
    prerelease: bool = False
    installable: bool = field(default=False)
    notes: str = ""
    notes_asset: Asset | None = None

    def to_json(self) -> dict:
        """Return the update for the front end; of the downloads, only the build's name and size."""
        return {
            "version": self.version,
            "current": self.current,
            "page": self.page,
            "prerelease": self.prerelease,
            "asset": self.asset.to_json() if self.asset else None,
            "installable": self.installable,
            "notes": self.notes,
        }


def platform_suffix() -> str | None:
    """Return the end of this platform's build name (``-macos-arm64.dmg``, ``-windows-x64.exe``), or None for none."""
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        return f"-macos-{'arm64' if machine in ('arm64', 'aarch64') else 'x86_64'}.dmg"
    if sys.platform == "win32":
        # The x64 build also runs on ARM hosts; only x64 Windows assets are published.
        return "-windows-x64.exe" if sysconfig.get_platform().lower() == "win-amd64" else None
    return None


def pick_assets(assets: list[dict], suffix: str | None, version: str) -> tuple[Asset | None, Asset | None]:
    """Pick the GUI build for this platform and its ``.md5`` file from a release's assets.

    The CLI builds, named ``...-cli-...``, are skipped; of several builds the first by name is taken.

    Args:
        assets: The release's ``assets`` from GitHub's API.
        suffix: This platform's build name ending (``platform_suffix``); None finds nothing.
        version: The release's version, without ``v``; a build's name ends in ``-<version><suffix>``.

    Returns:
        ``(build, checksum)``; either is None when missing.
    """
    if not suffix:
        return None, None
    by_name = {a["name"]: Asset(a["name"], a["browser_download_url"], int(a.get("size") or 0)) for a in assets}
    builds = [a for n, a in by_name.items() if n.endswith(f"-{version}{suffix}") and "-cli-" not in n.lower()]
    if not builds:
        return None, None
    build = sorted(builds, key=lambda a: a.name)[0]
    return build, by_name.get(build.name + ".md5")


def notes_asset(assets: list[dict]) -> Asset | None:
    """Return a release's short notes file (``NOTES_ASSET``), or None when it has none."""
    for a in assets:
        if a.get("name") == NOTES_ASSET and a.get("browser_download_url"):
            return Asset(a["name"], a["browser_download_url"], int(a.get("size") or 0))
    return None


def read_notes(info: UpdateInfo, timeout: float = NOTES_TIMEOUT) -> None:
    """Replace an update's notes with its short notes file, keeping the release body when that cannot be read.

    Releases before the notes file, a file that is empty, too large, not UTF-8 or out of reach keep the body.

    Args:
        info: The update; its ``notes`` change in place.
        timeout: Seconds for the request.
    """
    asset = info.notes_asset
    if asset is None or asset.size > NOTES_LIMIT:
        return
    try:
        data = _get(asset.url, timeout)
        text = data.decode("utf-8") if len(data) <= NOTES_LIMIT else ""
    except Exception as e:  # network errors, HTTP errors, bad encoding
        logger.info("release notes file unavailable, using the release body: %s", e)
        return
    if text.strip():
        info.notes = text


def _get(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read()


def latest(releases: list[dict], current: str, suffix: str | None) -> UpdateInfo | None:
    """Return the newest release above the running version, drafts skipped and pre-releases included.

    A release with this platform's build and checksum is preferred over a newer one without them (a pre-release often
    ships no Windows build); the newest release overall is the fallback when none has both. Never a downgrade.

    Args:
        releases: The releases from GitHub's API.
        current: The running version; a ``-dev`` suffix is ignored, and one that does not parse counts as 0.0.0.
        suffix: This platform's build name ending (``platform_suffix``); None finds no build.

    Returns:
        The update, or None when no release is newer.
    """
    mine = parse_version(current.removesuffix("-dev")) or parse_version("0.0.0")
    best = None
    best_built = None
    for rel in releases:
        if rel.get("draft"):
            continue
        key = parse_version(rel.get("tag_name", ""))
        if key is None or key <= mine:
            continue
        version = rel["tag_name"].removeprefix("v")
        asset, checksum = pick_assets(rel.get("assets", []), suffix, version)
        candidate = (key, rel, version, asset, checksum)
        if best is None or key > best[0]:
            best = candidate
        if asset and checksum and (best_built is None or key > best_built[0]):
            best_built = candidate
    chosen = best_built or best
    if chosen is None:
        return None
    _, rel, version, asset, checksum = chosen
    return UpdateInfo(
        version=version,
        current=current,
        page=f"https://github.com/{REPO}/releases/tag/{rel['tag_name']}",
        asset=asset,
        checksum=checksum,
        prerelease=bool(rel.get("prerelease")),
        notes=rel.get("body") if isinstance(rel.get("body"), str) else "",
        notes_asset=notes_asset(rel.get("assets", [])),
        installable=bool(asset and checksum and is_compiled() and install_target() is not None),
    )


def check(timeout: float = 10.0) -> UpdateInfo | None:
    """Ask GitHub for a release newer than this build.

    Args:
        timeout: Seconds for the request.

    Returns:
        The update, or None when there is none.

    Raises:
        ServiceError: ``update_check_failed`` when GitHub cannot be reached or answers with no list of releases.
    """
    try:
        releases = json.loads(_get(API, timeout))
    except Exception as e:  # network errors, HTTP errors, bad JSON
        raise ServiceError("update_check_failed", error=str(e)) from e
    info = latest(releases, current_version(), platform_suffix())
    if info is not None:
        read_notes(info, min(timeout, NOTES_TIMEOUT))
    return info


def parse_md5(text: str, name: str) -> str | None:
    """Return the lower-case hash for ``name`` in an md5sum-style file (``<hash>  <name>``) or a lone hash, or None."""
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts or not re.fullmatch(r"[0-9a-fA-F]{32}", parts[0]):
            continue
        if len(parts) == 1 or parts[-1].lstrip("*") == name:
            return parts[0].lower()
    return None


def md5_of(path: Path) -> str:
    """Return a file's MD5 in lower-case hex."""
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def download(
    info: UpdateInfo, dest: Path, progress: Callable[[int, int, str], None] | None = None, timeout: float = 30.0
) -> tuple[Path, str]:
    """Download this platform's build of an update and verify it against the release's ``.md5`` file.

    The build is written to a ``.part`` file first and renamed when its MD5 matches.

    Args:
        info: The update, with its build and checksum.
        dest: The folder the build is saved in; created when missing.
        progress: Called with bytes done, bytes in total (0 when unknown) and the build's file name after each chunk.
        timeout: Seconds for each request.

    Returns:
        The build's path and the MD5 to hand to ``install``.

    Raises:
        ServiceError: ``update_unavailable`` without a build or checksum, ``update_download_failed`` on a network or
            file error, ``update_checksum_mismatch`` when the checksum file names no hash or the MD5 differs.
    """
    if not info.asset or not info.checksum:
        raise ServiceError("update_unavailable", version=info.version)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        expected = parse_md5(_get(info.checksum.url, timeout).decode("utf-8", "replace"), info.asset.name)
    except Exception as e:
        raise ServiceError("update_download_failed", error=str(e)) from e
    if not expected:
        raise ServiceError("update_checksum_mismatch", file=info.asset.name)
    target = dest / info.asset.name
    partial = target.with_suffix(target.suffix + ".part")
    try:
        req = urllib.request.Request(info.asset.url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as res, partial.open("wb") as out:
            total = int(res.headers.get("Content-Length") or info.asset.size or 0)
            done = 0
            while True:
                chunk = res.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total, info.asset.name)
    except Exception as e:
        partial.unlink(missing_ok=True)
        raise ServiceError("update_download_failed", error=str(e)) from e
    if md5_of(partial) != expected:
        partial.unlink(missing_ok=True)
        raise ServiceError("update_checksum_mismatch", file=info.asset.name)
    os.replace(partial, target)
    return target, expected


# --- installing: a script swaps the program in once this process has quit ---


def install_target() -> Path | None:
    """Return the writable ``.app`` bundle or ``.exe`` an update can replace, or None.

    None in dev mode (a build under test never replaces itself), for an app run from a disk image or translocated by
    macOS, and for a program in a folder this process cannot write.
    """
    if devmode.active():
        return None
    target = None
    if sys.platform == "darwin":
        for parent in Path(sys.executable).resolve().parents:
            if parent.suffix == ".app":
                if parent.is_relative_to("/Volumes") or "AppTranslocation" in parent.parts:
                    return None
                target = parent
                break
    elif sys.platform == "win32":
        # Nuitka onefile runs from a temporary folder; argv[0] is the program the user started
        exe = Path(sys.argv[0]).resolve()
        if exe.suffix.lower() == ".exe" and exe.is_file():
            target = exe
    if target is None or not os.access(target.parent, os.W_OK) or not os.access(target, os.W_OK):
        return None
    try:
        # Windows os.access does not check directory ACLs (notably those on Program Files).
        with tempfile.TemporaryFile(prefix=".bamt-write-test-", dir=target.parent):
            pass
    except OSError:
        return None
    return target


_HANDOFF = "BAMT_UPDATE_APPLIED"


def _program_path() -> Path:
    if sys.platform == "darwin":
        return next(
            (path for path in Path(sys.executable).resolve().parents if path.suffix == ".app"),
            Path(sys.executable).resolve(),
        )
    return Path(sys.argv[0]).resolve()


def _product_name(name: str) -> bool:
    normal = re.sub(r"[^a-z0-9]", "", name.lower())
    return any(word in normal for word in ("bluearchivemodding", "bamoddingtoolkit", "bmpt", "bamt"))


def _windows_product(path: Path) -> str:
    import ctypes

    version = ctypes.WinDLL("version", use_last_error=True)
    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return ""
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, buffer):
        return ""
    return buffer.raw.decode("utf-16-le", errors="ignore").replace("\x00", " ")


def _has_older_neighbor(program: Path) -> bool:
    current = parse_version(current_version())
    for other in program.parent.iterdir():
        if other == program or other.suffix.lower() != program.suffix.lower():
            continue
        if sys.platform == "darwin":
            try:
                with (other / "Contents" / "Info.plist").open("rb") as stream:
                    metadata = plistlib.load(stream)
            except (OSError, ValueError):
                if _product_name(other.stem):
                    return True
                continue
            text = " ".join(
                str(metadata.get(key, "")) for key in ("CFBundleIdentifier", "CFBundleName", "CFBundleDisplayName")
            )
            if not (_product_name(text) or _product_name(other.stem)):
                continue
            candidate = str(metadata.get("CFBundleShortVersionString", ""))
        else:
            text = _windows_product(other)
            if not (_product_name(text) or _product_name(other.stem)):
                continue
            match = re.search(r"(?:ProductVersion|FileVersion)\s+(\d+\.\d+\.\d+(?:-[a-zA-Z0-9.]+)?)", text)
            if not match:
                match = re.search(r"(?:^|[- _])(\d+\.\d+\.\d+(?:-[a-zA-Z0-9.]+)?)", other.stem)
            candidate = match[1] if match else ""
        found = parse_version(candidate)
        if found is None or current is None or found < current:
            return True
    return False


def consume_upgrade_handoff() -> bool:
    """Recognize the updater's successful restart only without a neighboring older build.

    Older builds' Windows updater starts the replaced program with ``BAMT_UPDATE_EXE`` and ``BAMT_UPDATE_MD5`` in
    its environment and no handoff flag, so on Windows a matching path and digest are the evidence. Their macOS
    updater leaves nothing behind, so there only the flag counts.
    """
    flagged = os.environ.pop(_HANDOFF, "") == "1"
    if sys.platform not in ("darwin", "win32") or (sys.platform == "darwin" and not flagged):
        return False
    program = _program_path()
    try:
        if sys.platform == "win32":
            # One recognition per start: a child process must not read the same evidence again.
            supplied = os.environ.pop("BAMT_UPDATE_EXE", "")
            if not supplied or Path(supplied).resolve() != program:
                return False
            if md5_of(program).lower() != os.environ.pop("BAMT_UPDATE_MD5", "").lower():
                return False
        elif program.suffix != ".app":
            return False
        return not _has_older_neighbor(program)
    except (OSError, ValueError):
        return False


def _previous_app(app: Path) -> Path:
    """Where the swap helper keeps the installed app until the new one is in its place."""
    return app.with_name(f".{app.name}.previous")


def macos_script(dmg: Path, app: Path, pid: int) -> str:
    """Return the shell script that swaps the app for the one in a disk image once this process has quit.

    The installed app is renamed aside first and moved back when the new one cannot take its place.

    Args:
        dmg: The downloaded disk image; removed after the swap.
        app: The installed ``.app`` bundle, replaced and started again.
        pid: The process the script waits for.
    """
    q = shlex.quote
    staged = app.with_name(f".{app.stem}.update.app")
    previous = _previous_app(app)
    return f"""#!/bin/sh
# waits for the app to quit, then replaces it with the one in the downloaded disk image and starts it again
while kill -0 {pid} 2>/dev/null; do sleep 0.5; done
swap() {{
  # the installed app is kept aside until the new one is in place, and moved back if that fails
  rm -rf {q(str(previous))}
  [ ! -e {q(str(previous))} ] || return 1
  mv {q(str(app))} {q(str(previous))} || return 1
  if mv {q(str(staged))} {q(str(app))}; then
    rm -rf {q(str(previous))}
    return 0
  fi
  mv {q(str(previous))} {q(str(app))}
  return 1
}}
MNT=$(mktemp -d)
hdiutil attach -nobrowse -readonly -mountpoint "$MNT" {q(str(dmg))} >/dev/null
STATUS=$?
if [ "$STATUS" -ne 0 ]; then
  # the disk image did not mount: start the installed app again, then report the failure
  rmdir "$MNT"
  open {q(str(app))}
  exit "$STATUS"
fi
SRC=$(find "$MNT" -maxdepth 1 -name '*.app' | head -n 1)
UPDATED=0
if [ -n "$SRC" ]; then
  rm -rf {q(str(staged))}
  if ditto "$SRC" {q(str(staged))} && swap; then
    UPDATED=1
  fi
  rm -rf {q(str(staged))}
fi
hdiutil detach "$MNT" >/dev/null
rmdir "$MNT"
xattr -dr com.apple.quarantine {q(str(app))} 2>/dev/null
rm -f {q(str(dmg))}
if [ "$UPDATED" -eq 1 ]; then
  open --env BAMT_UPDATE_APPLIED=1 {q(str(app))} || open {q(str(app))}
else
  open {q(str(app))}
fi
"""


def windows_script(pids: list[int]) -> str:
    """Return the batch script that swaps the program for the downloaded build once it has quit.

    The script is ASCII: its paths and the expected MD5 arrive through the ``BAMT_UPDATE_*`` environment variables
    (Unicode), expanded only once. A failed replacement starts the original program again.

    Args:
        pids: The processes the script waits for (a onefile build's launcher and this process).
    """
    labels = "\n".join(
        f":wait{pid}\n"
        + f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && (timeout /t 1 /nobreak >nul & goto wait{pid})'
        for pid in pids
    )
    return f"""@echo off
setlocal DisableDelayedExpansion
rem waits for the program (the onefile launcher and the program it started) to quit, then replaces it with the
rem downloaded build and starts it again; the move is retried while Windows still holds the old file
{labels}
rem stage beside the existing executable, preserving its path and every neighbouring user file
powershell -NoProfile -NonInteractive -Command "try {{ Copy-Item -LiteralPath $env:BAMT_UPDATE_NEW_EXE -Destination $env:BAMT_UPDATE_STAGE -ErrorAction Stop; if ((Get-FileHash -LiteralPath $env:BAMT_UPDATE_STAGE -Algorithm MD5).Hash -ne $env:BAMT_UPDATE_MD5) {{ exit 1 }} }} catch {{ exit 1 }}" >nul 2>&1
if errorlevel 1 goto failed
set tries=0
:move
powershell -NoProfile -NonInteractive -Command "try {{ [System.IO.File]::Replace($env:BAMT_UPDATE_STAGE,$env:BAMT_UPDATE_EXE,$env:BAMT_UPDATE_BACKUP); exit 0 }} catch {{ exit 1 }}" >nul 2>&1
if not errorlevel 1 goto start
set /a tries+=1
if %tries% geq 60 goto failed
timeout /t 1 /nobreak >nul
goto move
:start
set BAMT_UPDATE_APPLIED=1
start "" /D "%BAMT_UPDATE_DIR%" "%BAMT_UPDATE_EXE%"
if errorlevel 1 goto rollback
del "%BAMT_UPDATE_NEW_EXE%" >nul 2>&1
goto end
:rollback
set BAMT_UPDATE_APPLIED=
powershell -NoProfile -NonInteractive -Command "if (Test-Path -LiteralPath $env:BAMT_UPDATE_BACKUP) {{ [System.IO.File]::Replace($env:BAMT_UPDATE_BACKUP,$env:BAMT_UPDATE_EXE,$null) }}" >nul 2>&1
:failed
rem a failed replacement leaves the original executable usable
start "" /D "%BAMT_UPDATE_DIR%" "%BAMT_UPDATE_EXE%"
:end
del "%BAMT_UPDATE_STAGE%" >nul 2>&1
del "%~f0"
"""  # noqa: E501 - each PowerShell command must stay on one script line


def install(downloaded: Path, expected_md5: str) -> None:
    """Recheck the MD5 retained from ``download``, then start the swap helper; the caller must quit.

    Raises:
        ServiceError: As ``prepare_install`` raises.
    """
    prepare_install(downloaded, expected_md5)()


def prepare_install(downloaded: Path, expected_md5: str) -> Callable[[], None]:
    """Recheck a downloaded build's MD5 and write the swap helper, returning its launch for a confirmed native close.

    Args:
        downloaded: The build ``download`` saved.
        expected_md5: The MD5 ``download`` returned.

    Returns:
        A function that starts the helper; the App must quit after calling it.

    Raises:
        ServiceError: ``update_unsupported`` for a run from source, a program that cannot be replaced or another
            platform; ``update_checksum_mismatch`` when the file's MD5 differs; ``update_download_failed`` when the
            file cannot be read.
    """
    target = install_target()
    if not is_compiled() or target is None:
        raise ServiceError("update_unsupported")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", expected_md5):
        raise ServiceError("update_checksum_mismatch", file=downloaded.name)
    try:
        actual = md5_of(downloaded)
    except OSError as e:
        raise ServiceError("update_download_failed", error=str(e)) from e
    if actual != expected_md5.lower():
        raise ServiceError("update_checksum_mismatch", file=downloaded.name)
    pid = os.getpid()
    if sys.platform == "darwin":
        fd, name = tempfile.mkstemp(prefix="bamt-update-", suffix=".sh")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(macos_script(downloaded, target, pid))
        os.chmod(name, 0o755)

        def launch() -> None:
            subprocess.Popen(
                ["/bin/sh", name],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        return launch
    elif sys.platform == "win32":
        fd, name = tempfile.mkstemp(prefix="bamt-update-", suffix=".cmd")
        with os.fdopen(fd, "w", encoding="ascii") as f:
            # a onefile build runs as a launcher process plus this one; wait for both
            parent = os.environ.get("NUITKA_ONEFILE_PARENT", "")
            pids = [pid] + ([int(parent)] if parent.isdigit() else [])
            f.write(windows_script(pids))
        env = os.environ.copy()
        env.update(
            BAMT_UPDATE_SCRIPT=name,
            BAMT_UPDATE_NEW_EXE=str(downloaded.resolve()),
            BAMT_UPDATE_EXE=str(target),
            BAMT_UPDATE_DIR=str(target.parent),
            BAMT_UPDATE_MD5=expected_md5.lower(),
            BAMT_UPDATE_STAGE=str(target.with_name(f".{target.name}.update-{pid}.exe")),
            BAMT_UPDATE_BACKUP=str(target.with_name(f".{target.name}.update-{pid}.bak")),
        )
        # cmd expands these variables once. Literal percent signs in their values are not expanded again.
        # Quoting the variable also protects the helper's own path when TEMP contains spaces or percent signs.
        cmd = env.get("COMSPEC", "cmd.exe")
        command = f'"{cmd}" /d /v:off /s /c ""%BAMT_UPDATE_SCRIPT%""'
        hidden = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW

        def launch() -> None:
            subprocess.Popen(command, env=env, creationflags=hidden, close_fds=True)

        return launch
    else:
        raise ServiceError("update_unsupported")


def finalize_windows_update() -> None:
    """Remove the backup the swap helper kept of the previous program, once the new one shows its first screen.

    Only the backup the helper named in ``BAMT_UPDATE_BACKUP``, beside the program, is removed; Windows builds only.
    """
    if sys.platform != "win32" or devmode.active() or not is_compiled():
        return
    name = os.environ.pop("BAMT_UPDATE_BACKUP", "")
    target = install_target()
    if not name or target is None:
        return
    backup = Path(name).resolve()
    if backup.parent != target.parent or not re.fullmatch(
        re.escape("." + target.name) + r"\.update-\d+\.bak", backup.name
    ):
        return
    try:
        backup.unlink(missing_ok=True)
    except OSError:
        logger.warning("Update backup retained until it can be removed")
