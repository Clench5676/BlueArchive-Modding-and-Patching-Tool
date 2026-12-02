"""Tests for the update check and the update scripts (no network)."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ba_modding_toolkit.utils import paths as utils_paths
from bmpt.host import addons, updater
from ba_modding_toolkit import utils
from bmpt.core.errors import ServiceError


@pytest.fixture(autouse=True)
def outside_dev_mode(monkeypatch):
    """The updater as a user runs it: in dev mode (devmode) a build never replaces itself."""
    monkeypatch.delenv("BAMT_DEV_ROOTS", raising=False)
    monkeypatch.delenv("BAMT_DEV_WRITABLE", raising=False)


def test_semver_precedence():
    order = [
        "0.1.0-alpha",
        "0.1.0-alpha.1",
        "0.1.0-alpha.beta",
        "0.1.0-beta",
        "0.1.0-beta.2",
        "0.1.0-beta.11",
        "0.1.0-rc.1",
        "0.1.0",
        "0.1.1",
        "0.2.0",
        "1.0.0",
    ]
    keys = [updater.parse_version(v) for v in order]
    assert keys == sorted(keys)
    assert updater.parse_version("v0.1.0") == updater.parse_version("0.1.0")
    assert updater.parse_version("alpha-0.1.0") is None


def release(tag, *names, draft=False, prerelease=True):
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/{updater.REPO}/releases/tag/{tag}",
        "assets": [{"name": n, "browser_download_url": f"https://example.invalid/{n}", "size": 10} for n in names],
    }


def test_latest_picks_the_newest_newer_release():
    mac = "-macos-arm64.dmg"
    releases = [
        release("0.1.0-alpha", f"BAMPT-0.1.0-alpha{mac}", f"BAMPT-0.1.0-alpha{mac}.md5"),
        release("0.1.1-alpha", f"BAMPT-0.1.1-alpha{mac}", f"BAMPT-0.1.1-alpha{mac}.md5"),
        release("0.2.0-alpha", f"BAMPT-0.2.0-alpha{mac}", draft=True),
    ]
    info = updater.latest(releases, "0.1.0-alpha", mac, prereleases=True)
    assert info.version == "0.1.1-alpha"
    assert info.asset.name.endswith(mac) and info.checksum.name == info.asset.name + ".md5"
    assert updater.latest(releases, "0.1.1-alpha", mac, prereleases=True) is None
    # a development run counts as its base version
    assert updater.latest(releases, "0.1.1-alpha-dev", mac, prereleases=True) is None


WIN = "-windows-x64.exe"


def built(tag, suffix=WIN, checksum=True, **kwargs):
    """A release with this platform's build, and its checksum unless ``checksum`` is false."""
    name = f"BAMPT-{tag.removeprefix('v')}{suffix}"
    return release(tag, name, *([name + ".md5"] if checksum else []), **kwargs)


def test_latest_prefers_the_newest_release_with_this_platforms_build():
    # A pre-release without a Windows build does not hide the stable release that has one.
    releases = [built("0.6.1-alpha", "-macos-arm64.dmg"), built("0.6.0", prerelease=False)]
    for ordered in (releases, releases[::-1]):
        info = updater.latest(ordered, "0.5.0", WIN)
        assert info.version == "0.6.0" and info.asset.name == f"BAMPT-0.6.0{WIN}"
        assert info.checksum.name == info.asset.name + ".md5" and not info.prerelease
    # The newest of several releases with a build wins
    releases = [built("0.5.5"), built("0.6.0"), built("0.6.1-alpha", "-macos-arm64.dmg"), built("0.5.9")]
    assert updater.latest(releases, "0.5.0", WIN).version == "0.6.0"
    # A draft with a build is never offered
    assert updater.latest([built("0.7.0", draft=True), built("0.6.0")], "0.5.0", WIN).version == "0.6.0"


def test_latest_needs_the_build_and_its_checksum_to_prefer_a_release():
    assert updater.latest([built("0.6.0"), built("0.6.1", checksum=False)], "0.5.0", WIN).version == "0.6.0"
    assert updater.latest([built("0.6.0", checksum=False), built("0.6.1")], "0.5.0", WIN).version == "0.6.1"


def test_latest_never_offers_a_downgrade_to_reach_a_build():
    releases = [built("0.6.0"), built("0.6.1-alpha", "-macos-arm64.dmg")]
    # The only newer release has no build here: it is reported, but not offered as an installable download
    info = updater.latest(releases, "0.6.0", WIN, prereleases=True)
    assert info.version == "0.6.1-alpha" and info.asset is None and info.checksum is None and not info.installable
    # Running a pre-release above the one release with a build: nothing older is offered
    info = updater.latest(
        [*releases, built("0.6.1-alpha.2", "-macos-arm64.dmg")], "0.6.1-alpha.1", WIN, prereleases=True
    )
    assert info.version == "0.6.1-alpha.2" and info.asset is None
    assert updater.latest(releases, "0.6.1-alpha", WIN, prereleases=True) is None
    assert updater.latest([built("0.6.0")], "0.6.0", WIN, prereleases=True) is None


def test_latest_falls_back_to_the_newest_release_when_none_has_a_build():
    releases = [
        built("0.5.5", "-macos-arm64.dmg"),
        built("0.6.1-alpha", "-macos-arm64.dmg"),
        built("0.6.0", "-macos-arm64.dmg"),
    ]
    info = updater.latest(releases, "0.5.0", WIN, prereleases=True)
    assert info.version == "0.6.1-alpha" and info.prerelease and info.asset is None and not info.installable
    assert info.page.endswith("/releases/tag/0.6.1-alpha")
    # No platform build is published at all (suffix None): the newest release, as before
    info = updater.latest(releases, "0.5.0", None, prereleases=True)
    assert info.version == "0.6.1-alpha" and info.asset is None and info.checksum is None


def test_latest_release_notes_follow_the_chosen_release():
    chosen = {**built("0.6.0"), "body": "Stable notes"}
    skipped = {**built("0.6.1-alpha", "-macos-arm64.dmg"), "body": "Alpha notes"}
    info = updater.latest([skipped, chosen], "0.5.0", WIN)
    assert info.to_json()["notes"] == "Stable notes" and info.page.endswith("/releases/tag/0.6.0")


def test_latest_finds_the_short_notes_file_but_keeps_the_body_until_it_is_read():
    rel = {**release("0.6.0", "BAMPT-0.6.0" + WIN, "release-notes.md"), "body": "Long notes"}
    info = updater.latest([rel], "0.5.0", WIN)
    assert info.notes == "Long notes" and info.notes_asset.url.endswith("/release-notes.md")
    assert "notes_asset" not in info.to_json()
    assert updater.latest([built("0.6.0")], "0.5.0", WIN).notes_asset is None


def notes_release(size=10):
    rel = {**release("0.6.0", "release-notes.md"), "body": "Long notes"}
    rel["assets"][0]["size"] = size
    return rel


def test_check_shows_the_short_notes_file_in_place_of_the_body(monkeypatch):
    pages = {
        updater.API: json.dumps([notes_release()]).encode(),
        "https://example.invalid/release-notes.md": "短版".encode(),
    }
    monkeypatch.setattr(updater, "_get", lambda url, timeout: pages[url])
    monkeypatch.setattr(updater, "current_version", lambda: "0.5.0")
    info = updater.check()
    assert info.to_json()["notes"] == "短版"


@pytest.mark.parametrize(
    "answer",
    [OSError("offline"), b"", b"  \n", b"\xff\xfe bad", b"x" * (updater.NOTES_LIMIT + 1)],
    ids=["unreachable", "empty", "blank", "not-utf8", "too-large"],
)
def test_the_body_stays_when_the_short_notes_cannot_be_used(monkeypatch, answer):
    def get(url, timeout):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(updater, "_get", get)
    info = updater.latest([notes_release()], "0.5.0", WIN)
    updater.read_notes(info)
    assert info.notes == "Long notes"


def test_a_notes_file_listed_as_too_large_is_not_downloaded(monkeypatch):
    monkeypatch.setattr(updater, "_get", lambda url, timeout: pytest.fail("must not download"))
    info = updater.latest([notes_release(updater.NOTES_LIMIT + 1)], "0.5.0", WIN)
    updater.read_notes(info)
    assert info.notes == "Long notes"


def test_pick_assets_skips_the_cli_build():
    win = "-windows-x64.exe"
    assets = release("0.1.0", f"BAMPT-cli-0.1.0{win}", f"BAMPT-0.1.0{win}", f"BAMPT-0.1.0{win}.md5")["assets"]
    build, checksum, change = updater.pick_assets(assets, win, "0.1.0")
    assert build.name == f"BAMPT-0.1.0{win}" and checksum.name == build.name + ".md5" and change is None
    assert updater.pick_assets(assets, None, "0.1.0") == (None, None, None)


@pytest.mark.parametrize("arch", ["arm64", "x86_64"])
def test_pick_assets_finds_the_delta_named_like_the_disk_image(arch):
    suffix = f"-macos-{arch}.dmg"
    stem = f"BAMPT-0.1.1-macos-{arch}"
    names = [f"{stem}.dmg", f"{stem}.dmg.md5", f"{stem}.delta", "BAMPT-0.1.1-macos-other.delta"]
    _, _, change = updater.pick_assets(release("0.1.1", *names)["assets"], suffix, "0.1.1")
    assert change.name == f"{stem}.delta"
    # a release without one stays what it was
    build, checksum, change = updater.pick_assets(release("0.1.1", *names[:2])["assets"], suffix, "0.1.1")
    assert build and checksum and change is None
    # only disk images have deltas
    windows = [f"BAMPT-0.1.1{WIN}", f"BAMPT-0.1.1{WIN}.delta", "BAMPT-0.1.1-windows-x64.delta"]
    assert updater.pick_assets(release("0.1.1", *windows)["assets"], WIN, "0.1.1")[2] is None


def test_parse_md5():
    h = "d41d8cd98f00b204e9800998ecf8427e"
    assert updater.parse_md5(f"{h}  app.dmg\n", "app.dmg") == h
    assert updater.parse_md5(f"{h.upper()} *app.dmg", "app.dmg") == h
    assert updater.parse_md5(h, "app.dmg") == h
    assert updater.parse_md5(f"{h}  other.dmg", "app.dmg") is None


def test_parse_md5_reads_each_line_of_a_build_with_a_delta():
    image, change = "a" * 32, "b" * 32
    for newline in ("\n", "\r\n"):
        text = f"{image}  app.dmg{newline}{change}  app.delta{newline}"
        assert updater.parse_md5(text, "app.dmg") == image
        assert updater.parse_md5(text, "app.delta") == change
        assert updater.parse_md5(text, "other.delta") is None
    # a line naming the file wins over an earlier hash without a name
    assert updater.parse_md5(f"{image}\n{change}  app.delta\n", "app.delta") == change


def test_download_checks_the_md5(tmp_path, monkeypatch):
    payload = b"new build"
    good = hashlib.md5(payload).hexdigest()

    class Response:
        def __init__(self, data):
            self.data, self.headers = data, {"Content-Length": str(len(data))}

        def read(self, n=-1):
            data, self.data = self.data, b""
            return data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    info = updater.UpdateInfo(
        "0.1.1",
        "0.1.0",
        "",
        updater.Asset("app.dmg", "https://x/app.dmg", len(payload)),
        updater.Asset("app.dmg.md5", "https://x/app.dmg.md5", 40),
    )
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda req, timeout=0: Response(payload))
    monkeypatch.setattr(updater, "_get", lambda url, timeout: f"{good}  app.dmg".encode())
    seen = []
    path, expected_md5 = updater.download(info, tmp_path, lambda c, t, n: seen.append((c, t)))
    assert expected_md5 == good
    assert path.read_bytes() == payload and seen[-1] == (len(payload), len(payload))
    monkeypatch.setattr(updater, "_get", lambda url, timeout: b"0" * 32 + b"  app.dmg")
    with pytest.raises(ServiceError) as e:
        updater.download(info, tmp_path / "again")
    assert e.value.code == "update_checksum_mismatch"
    assert not list((tmp_path / "again").iterdir())


def test_scripts_wait_replace_and_restart():
    mac = updater.macos_script(Path("/tmp/u/new app.dmg"), Path("/Applications/Tool.app"), 42)
    assert "kill -0 42" in mac and "'/tmp/u/new app.dmg'" in mac and "open /Applications/Tool.app" in mac
    win = updater.windows_script([42, 7])
    assert "PID eq 42" in win and "PID eq 7" in win and "goto move" in win
    assert "[System.IO.File]::Replace" in win and "Get-FileHash" in win and ":rollback" in win
    assert 'start "" /D "%BAMT_UPDATE_DIR%" "%BAMT_UPDATE_EXE%"' in win
    assert "setlocal DisableDelayedExpansion" in win
    win.encode("ascii")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell helper")
def test_macos_helper_restarts_the_installed_app_when_the_image_cannot_mount(tmp_path):
    stubs, temporary = tmp_path / "bin", tmp_path / "tmp"
    stubs.mkdir()
    temporary.mkdir()
    opened = tmp_path / "opened.txt"
    (stubs / "hdiutil").write_text('#!/bin/sh\necho "$@" >> "$STUB_LOG"\nexit 3\n')
    (stubs / "open").write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" >> "$OPENED"\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    app = tmp_path / "Apps" / "Tool's App.app"
    app.mkdir(parents=True)
    dmg = tmp_path / "new app.dmg"
    dmg.write_bytes(b"not an image")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    script = tmp_path / "helper.sh"
    script.write_text(updater.macos_script(dmg, app, gone.pid))
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "TMPDIR": str(temporary),
        "OPENED": str(opened),
        "STUB_LOG": str(tmp_path / "hdiutil.txt"),
    }
    result = subprocess.run(["/bin/sh", str(script)], env=env, timeout=30)
    assert result.returncode == 3
    assert opened.read_text().splitlines() == [str(app)]
    assert app.is_dir() and dmg.read_bytes() == b"not an image"
    assert "attach" in (tmp_path / "hdiutil.txt").read_text()
    assert list(temporary.iterdir()) == []


def run_helper(tmp_path: Path, script: str, stubs: dict[str, str]) -> subprocess.CompletedProcess:
    """Run a macOS swap helper with stand-ins for ``open`` and whatever else ``stubs`` names."""
    folder, temporary = tmp_path / "bin", tmp_path / "tmp"
    folder.mkdir()
    temporary.mkdir()
    stubs = {"open": 'printf \'%s\\n\' "$@" >> "$OPENED"', **stubs}
    for name, body in stubs.items():
        (folder / name).write_text(f"#!/bin/sh\n{body}\n")
        (folder / name).chmod(0o755)
    helper = tmp_path / "helper.sh"
    helper.write_text(script)
    env = {"PATH": f"{folder}:/usr/bin:/bin", "TMPDIR": str(temporary), "OPENED": str(tmp_path / "opened.txt")}
    return subprocess.run(["/bin/sh", str(helper)], env=env, timeout=30)


def swap_fixture(tmp_path: Path, source: str) -> tuple[Path, Path, int]:
    """An installed app holding "old", a new one holding "new" at ``source``, and a process that has ended."""
    apps = tmp_path / "Apps"
    app = apps / "Tool's App.app"
    app.mkdir(parents=True)
    (app / "version").write_text("old")
    new = apps / source
    new.mkdir(parents=True)
    (new / "version").write_text("new")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    return app, new, gone.pid


# refuses to move the new app, whose path the stub recognizes, and runs every other move
FAILING_MOVE = 'case "$1" in *{marker}*) exit 1 ;; esac\nexec /bin/mv "$@"'


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS swap helper")
@pytest.mark.parametrize("fails", [False, True])
def test_macos_helper_moves_a_staged_app_into_place_or_keeps_the_old_one(tmp_path, fails):
    app, staged, pid = swap_fixture(tmp_path, ".Tool's App.delta-x1.app")
    script = updater.macos_script(staged, app, pid)
    assert "hdiutil" not in script and "ditto" not in script
    stubs = {"hdiutil": "exit 9"}
    if fails:
        stubs["mv"] = FAILING_MOVE.format(marker=".delta-x1")
    assert run_helper(tmp_path, script, stubs).returncode == 0
    assert (app / "version").read_text() == ("old" if fails else "new")
    assert sorted(p.name for p in app.parent.iterdir()) == [app.name]  # nothing staged or kept aside remains
    opened = (tmp_path / "opened.txt").read_text().splitlines()
    assert opened == ([str(app)] if fails else ["--env", "BAMT_UPDATE_APPLIED=1", str(app)])


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS swap helper")
@pytest.mark.parametrize("fails", [False, True])
def test_macos_helper_keeps_the_old_app_until_the_images_app_is_in_place(tmp_path, fails):
    app, image, pid = swap_fixture(tmp_path, "image/New.app")
    dmg = tmp_path / "new app.dmg"
    dmg.write_bytes(b"image")
    # attach: -nobrowse -readonly -mountpoint <folder> <image>
    hdiutil = f'if [ "$1" = attach ]; then cp -R "{image.parent}/New.app" "$5/"; else rm -rf "$2/New.app"; fi'
    stubs = {"hdiutil": hdiutil}
    if fails:
        stubs["mv"] = FAILING_MOVE.format(marker=".update.app")
    assert run_helper(tmp_path, updater.macos_script(dmg, app, pid), stubs).returncode == 0
    assert (app / "version").read_text() == ("old" if fails else "new")
    assert sorted(p.name for p in app.parent.iterdir()) == sorted([app.name, "image"])
    assert not dmg.exists()
    assert (tmp_path / "opened.txt").read_text().splitlines()[-1] == str(app)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS swap helper")
def test_macos_helper_installs_nothing_when_the_old_app_cannot_be_set_aside(tmp_path):
    app, staged, pid = swap_fixture(tmp_path, ".Tool's App.delta-x1.app")
    # the first move, the installed app's, fails
    stubs = {"mv": "exit 1"}
    assert run_helper(tmp_path, updater.macos_script(staged, app, pid), stubs).returncode == 0
    assert (app / "version").read_text() == "old" and not staged.exists()


def test_install_refuses_development_runs(tmp_path):
    with pytest.raises(ServiceError) as e:
        updater.install(tmp_path / "x.dmg", "0" * 32)
    assert e.value.code == "update_unsupported"


@pytest.mark.parametrize("tag", ["0.1.0", "0.1.0-alpha.2", "v0.1.0"])
@pytest.mark.parametrize("suffix", ["-macos-arm64.dmg", "-windows-x64.exe"])
def test_latest_assets_match_the_release_version(tag: str, suffix: str) -> None:
    version = tag.removeprefix("v")
    stale = [f"BAMPT-{v}{suffix}" for v in ("0.1.0-alpha", "0.1.0-alpha.1", "0.0.9", "0.2.0")]
    expected = f"BAMPT-{version}{suffix}"
    info = updater.latest([release(tag, *stale, expected, expected + ".md5")], "0.0.1", suffix, prereleases=True)
    assert info.asset.name == expected
    assert info.checksum.name == expected + ".md5"
    info = updater.latest([release(tag, *stale)], "0.0.1", suffix, prereleases=True)
    assert info.asset is None and info.checksum is None and not info.installable


@pytest.mark.parametrize("build, expected", [("win-amd64", "-windows-x64.exe"), ("win-arm64", None), ("win32", None)])
def test_windows_suffix_uses_the_running_build_on_arm_hosts(
    monkeypatch: pytest.MonkeyPatch,
    build: str,
    expected: str | None,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(updater.platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(updater.sysconfig, "get_platform", lambda: build)
    assert updater.platform_suffix() == expected


@pytest.mark.parametrize("system", ["darwin", "win32"])
@pytest.mark.parametrize("denied", ["target", "parent", None])
def test_install_target_requires_writable_target_and_parent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    denied: str | None,
) -> None:
    if system == "darwin":
        target = tmp_path / "Tool.app"
        executable = target / "Contents" / "MacOS" / "Tool"
    else:
        executable = target = tmp_path / "Tool.exe"
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.touch()
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "argv", [str(executable)])
    blocked = target if denied == "target" else target.parent if denied == "parent" else None
    monkeypatch.setattr(updater.os, "access", lambda path, mode: path != blocked)
    monkeypatch.setattr(updater, "is_compiled", lambda: True)
    assert updater.install_target() == (target if denied is None else None)
    suffix = "-macos-arm64.dmg" if system == "darwin" else "-windows-x64.exe"
    name = f"BAMPT-0.1.1{suffix}"
    info = updater.latest([release("0.1.1", name, name + ".md5")], "0.1.0", suffix)
    assert info.installable == (denied is None)


@pytest.mark.parametrize(
    "executable",
    [
        "/Volumes/Tool/Tool.app/Contents/MacOS/Tool",
        "/private/var/folders/test/AppTranslocation/random/d/Tool.app/Contents/MacOS/Tool",
    ],
)
def test_install_target_rejects_mounted_or_translocated_apps(
    monkeypatch: pytest.MonkeyPatch,
    executable: str,
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "executable", executable)
    monkeypatch.setattr(updater.os, "access", lambda *args: True)
    assert updater.install_target() is None


def test_install_target_probes_directory_permissions_even_when_os_access_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = tmp_path / "Tool.exe"
    exe.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", [str(exe)])
    monkeypatch.setattr(updater.os, "access", lambda *args: True)

    def deny_write(**kwargs) -> None:
        raise PermissionError("directory ACL denies writing")

    monkeypatch.setattr(updater.tempfile, "TemporaryFile", deny_write)
    assert updater.install_target() is None


@pytest.mark.parametrize("system", ["darwin", "win32"])
@pytest.mark.parametrize("change", ["tampered", "missing", "invalid_digest"])
def test_install_rejects_changed_or_unverified_downloads_before_spawning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    change: str,
) -> None:
    downloaded = tmp_path / "new build"
    downloaded.write_bytes(b"verified build")
    expected = updater.md5_of(downloaded)
    if change == "tampered":
        downloaded.write_bytes(b"different build with the same file name")
    elif change == "missing":
        downloaded.unlink()
    else:
        expected = "not a checksum"
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(updater, "is_compiled", lambda: True)
    monkeypatch.setattr(updater, "install_target", lambda: tmp_path / "Tool")
    monkeypatch.setattr(updater.tempfile, "mkstemp", lambda **kw: pytest.fail("must not create a swap helper"))
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **kw: pytest.fail("must not start a swap helper"))
    with pytest.raises(ServiceError) as exc:
        updater.install(downloaded, expected)
    assert exc.value.code == ("update_download_failed" if change == "missing" else "update_checksum_mismatch")


@pytest.mark.parametrize("system", ["darwin", "win32"])
@pytest.mark.parametrize("deferred", [False, True])
def test_install_handoff_preserves_paths_and_hides_windows_console(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    deferred: bool,
) -> None:
    folder = tmp_path / "Möds 100% %PATH% !keep!"
    folder.mkdir()
    downloaded = folder / "new build.exe"
    downloaded.write_bytes(b"verified build")
    target = folder / "Tool.exe"
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(updater, "is_compiled", lambda: True)
    monkeypatch.setattr(updater, "install_target", lambda: target)
    monkeypatch.setattr(updater.os, "getpid", lambda: 42)
    monkeypatch.setenv("NUITKA_ONEFILE_PARENT", "7")
    make_temp = updater.tempfile.mkstemp
    monkeypatch.setattr(updater.tempfile, "mkstemp", lambda **kw: make_temp(dir=folder, **kw))
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))
    if deferred:
        launch = updater.prepare_install(downloaded, updater.md5_of(downloaded).upper())
        assert calls == []  # preparing a restart never starts a helper before the native window closes
        launch()
    else:
        updater.install(downloaded, updater.md5_of(downloaded).upper())
    args, kwargs = calls[0]
    if system == "darwin":
        assert args[0][0] == "/bin/sh" and kwargs["start_new_session"]
        script = Path(args[0][1]).read_text(encoding="utf-8")
        assert str(downloaded) in script and str(target) in script
    else:
        assert args[0].endswith('/d /v:off /s /c ""%BAMT_UPDATE_SCRIPT%""')
        assert kwargs["creationflags"] == 0x08000200
        assert not kwargs["creationflags"] & 0x00000008  # DETACHED_PROCESS cancels CREATE_NO_WINDOW
        assert kwargs["close_fds"]
        env = kwargs["env"]
        assert env["BAMT_UPDATE_NEW_EXE"] == str(downloaded.resolve())
        assert env["BAMT_UPDATE_EXE"] == str(target)
        script = Path(env["BAMT_UPDATE_SCRIPT"]).read_text(encoding="ascii")
        assert "PID eq 42" in script and "PID eq 7" in script
        assert str(folder) not in script


@pytest.mark.skipif(sys.platform != "win32", reason="requires the native Windows command interpreter")
def test_windows_helper_moves_with_literal_unicode_and_percent_paths(tmp_path: Path) -> None:
    folder = tmp_path / "Möds 100% %PATH% !keep!"
    folder.mkdir()
    new = folder / "new.exe"
    target = folder / "installed.exe"
    # A system executable can run from the temporary directory without Python's adjacent DLLs.
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "where.exe", new)
    expected = updater.md5_of(new)
    target.write_text("old build", encoding="ascii")
    script = folder / "update.cmd"
    script.write_text(updater.windows_script([]), encoding="ascii")
    env = dict(
        os.environ,
        BAMT_UPDATE_SCRIPT=str(script),
        BAMT_UPDATE_NEW_EXE=str(new),
        BAMT_UPDATE_EXE=str(target),
        BAMT_UPDATE_MD5=expected,
        BAMT_UPDATE_DIR=str(folder),
        BAMT_UPDATE_STAGE=str(folder / "stage.exe"),
        BAMT_UPDATE_BACKUP=str(folder / "backup.exe"),
    )
    command = f'"{env.get("COMSPEC", "cmd.exe")}" /d /v:off /s /c ""%BAMT_UPDATE_SCRIPT%""'
    subprocess.run(command, env=env, creationflags=0x08000200, check=True, timeout=10)
    assert updater.md5_of(target) == expected
    assert not new.exists() and not script.exists()


@pytest.mark.parametrize("macos", [False, True])
def test_compiled_addons_are_copied_once_and_existing_maps_are_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    macos: bool,
) -> None:
    portable = tmp_path / "portable"
    extracted = tmp_path / "extracted"
    portable.mkdir()
    bundled = extracted / "Addons"
    bundled.mkdir(parents=True)
    csv = "BA-Characters-Internal-ID.csv"
    license_name = "BA-Characters-Internal-ID-LICENSE.txt"
    (bundled / csv).write_text("bundled map")
    (bundled / license_name).write_text("CC BY-SA 4.0")
    monkeypatch.setattr(
        utils_paths,
        "__compiled__",
        SimpleNamespace(containing_dir=str(portable), macos_bundle_mode=macos),
        raising=False,
    )
    monkeypatch.setattr(utils_paths, "__file__", str(extracted / "ba_modding_toolkit" / "utils" / "paths.py"))
    monkeypatch.setattr(utils, "PACKAGE_DIR", extracted / "ba_modding_toolkit")
    monkeypatch.setattr(sys, "executable", str(extracted / "Tool" if macos else portable / "Tool.exe"))
    monkeypatch.setattr(addons.sys, "platform", "darwin" if macos else "win32")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    expected_dir = (
        tmp_path / "Library" / "Application Support" / "bluearchive-modding-patching-tool" if macos else portable
    )
    assert utils._get_exe_dir() == expected_dir
    assert not (expected_dir / "Addons").exists()
    default_map = expected_dir / "Addons" / csv
    assert addons.character_map_path(default_map, expected_dir) == bundled / csv
    custom_map = tmp_path / "my-map.csv"
    assert addons.character_map_path(custom_map, expected_dir) == custom_map
    artifacts = expected_dir / ".bmpt-upgrade" / "artifacts"
    artifacts.mkdir(parents=True)
    addons.prepare_classic_addons(expected_dir, artifacts)
    assert (artifacts / "Addons" / csv).read_text() == "bundled map"
    assert (artifacts / "Addons" / license_name).read_text() == "CC BY-SA 4.0"
    (artifacts / "Addons" / csv).write_text("user map")
    addons.prepare_classic_addons(expected_dir, artifacts)
    assert (artifacts / "Addons" / csv).read_text() == "user map"
    assert not (expected_dir / "Addons").exists()


def test_compiled_build_without_addons_still_returns_portable_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(utils_paths, "__compiled__", SimpleNamespace(containing_dir=str(tmp_path)), raising=False)
    monkeypatch.setattr(
        utils_paths, "__file__", str(tmp_path / "extracted" / "ba_modding_toolkit" / "utils" / "paths.py")
    )
    assert utils._get_exe_dir() == tmp_path
    assert not (tmp_path / "Addons").exists()


def test_bundled_addons_do_not_prevent_launch_from_an_unwritable_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundled = tmp_path / "extracted" / "Addons"
    bundled.mkdir(parents=True)
    monkeypatch.setattr(utils_paths, "__compiled__", SimpleNamespace(containing_dir=str(tmp_path)), raising=False)
    monkeypatch.setattr(
        utils_paths, "__file__", str(tmp_path / "extracted" / "ba_modding_toolkit" / "utils" / "paths.py")
    )

    monkeypatch.setattr(addons, "bundled_addons", lambda: bundled)
    data = utils._get_exe_dir()
    assert data == tmp_path
    artifacts = data / ".bmpt-upgrade" / "artifacts"
    artifacts.mkdir(parents=True)

    def deny_copy(*args, **kwargs) -> None:
        raise PermissionError("copy destination is read-only")

    monkeypatch.setattr(addons.shutil, "copytree", deny_copy)
    addons.prepare_classic_addons(data, artifacts)
    assert list(artifacts.iterdir()) == []
    assert bundled.exists()


@pytest.fixture
def release_workspace(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A local Git repo with stubs that record every publish command without accessing the network."""
    if os.name == "nt":
        pytest.skip("release.sh fixtures require a POSIX shell and executable scripts")
    repo = tmp_path / "release"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts" / "release.sh", scripts / "release.sh")
    (repo / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME="Release test",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="Release test",
        GIT_COMMITTER_EMAIL="test@example.invalid",
    )
    git = shutil.which("git")
    assert git is not None
    for args in (["init", "-q"], ["add", "."], ["-c", "commit.gpgsign=false", "commit", "-qm", "fixture"]):
        subprocess.run([git, *args], cwd=repo, env=env, check=True, capture_output=True)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "python3").symlink_to(sys.executable)
    env.update(BAMT_REAL_GIT=git, BAMT_RELEASE_LOG=str(tmp_path / "publish.jsonl"), BAMT_RELEASE_EXISTS="0")
    git_stub = stubs / "git"
    git_stub.write_text(
        f"#!{sys.executable}\n"
        + """import json, os, sys
if sys.argv[1] != "push":
    os.execv(os.environ["BAMT_REAL_GIT"], [os.environ["BAMT_REAL_GIT"], *sys.argv[1:]])
with open(os.environ["BAMT_RELEASE_LOG"], "a") as log:
    log.write(json.dumps(["git", *sys.argv[1:]]) + "\\n")
"""
    )
    gh_stub = stubs / "gh"
    gh_stub.write_text(
        f"#!{sys.executable}\n"
        + """import json, os, sys
with open(os.environ["BAMT_RELEASE_LOG"], "a") as log:
    log.write(json.dumps(["gh", *sys.argv[1:]]) + "\\n")
if sys.argv[1:3] == ["release", "view"]:
    sys.exit(0 if os.environ["BAMT_RELEASE_EXISTS"] == "1" else 1)
"""
    )
    git_stub.chmod(0o755)
    gh_stub.chmod(0o755)
    env["PATH"] = str(stubs) + os.pathsep + env["PATH"]
    return repo, env


def run_release(repo: Path, env: dict[str, str], *names: str) -> subprocess.CompletedProcess:
    """Run the real release script against local fixture builds."""
    for name in names:
        (repo / name).write_bytes(b"fixture build")
    return subprocess.run(
        ["bash", "scripts/release.sh", *names], cwd=repo, env=env, capture_output=True, text=True, timeout=15
    )


@pytest.mark.parametrize(
    "name",
    [
        "Blue-Archive-Modding-and-Patching-Tool-0.1.0-alpha-macos-arm64.dmg",
        "Blue-Archive-Modding-and-Patching-Tool-0.1.0.1-macos-arm64.dmg",
        "Blue-Archive-Modding-and-Patching-Tool-0.1.1-windows-x64.exe",
        "Blue-Archive-Modding-and-Patching-Tool-0.1.0-windows-arm64.exe",
    ],
)
def test_release_rejects_wrong_version_and_unsupported_builds(release_workspace, name: str) -> None:
    repo, env = release_workspace
    result = run_release(repo, env, name)
    assert result.returncode != 0 and "is not a 0.1.0 build" in result.stderr
    assert not Path(env["BAMT_RELEASE_LOG"]).exists()


@pytest.mark.parametrize("suffix", ["macos-arm64.dmg", "macos-x86_64.dmg", "windows-x64.exe"])
def test_release_creates_exact_version_tag_and_checksum(release_workspace, suffix: str) -> None:
    repo, env = release_workspace
    name = f"Blue-Archive-Modding-and-Patching-Tool-0.1.0-{suffix}"
    result = run_release(repo, env, name)
    assert result.returncode == 0, result.stderr
    assert (repo / (name + ".md5")).read_text() == f"{hashlib.md5(b'fixture build').hexdigest()}  {name}\n"
    head = subprocess.check_output([env["BAMT_REAL_GIT"], "rev-parse", "HEAD"], cwd=repo, env=env)
    tagged = subprocess.check_output([env["BAMT_REAL_GIT"], "rev-list", "-n1", "refs/tags/0.1.0"], cwd=repo, env=env)
    assert head == tagged
    commands = [json.loads(line) for line in Path(env["BAMT_RELEASE_LOG"]).read_text().splitlines()]
    assert commands[0] == ["git", "push", "origin", "refs/tags/0.1.0"]
    assert commands[-1] == [
        "gh",
        "release",
        "create",
        "0.1.0",
        "--draft",
        "--verify-tag",
        "--title",
        "0.1.0",
        "--notes",
        "",
        name,
        name + ".md5",
    ]


def test_release_rejects_cli_builds(release_workspace) -> None:
    # The command line is not built or released; only GUI builds are uploaded.
    repo, env = release_workspace
    result = run_release(repo, env, "Blue-Archive-Modding-and-Patching-Tool-cli-0.1.0-windows-x64.exe")
    assert result.returncode != 0 and "is not a 0.1.0 build" in result.stderr
    assert not Path(env["BAMT_RELEASE_LOG"]).exists()


@pytest.mark.parametrize("annotated", [False, True])
@pytest.mark.parametrize("stale", [False, True])
def test_release_reuses_only_tags_at_head_and_uploads_existing_releases(
    release_workspace, annotated: bool, stale: bool
) -> None:
    repo, env = release_workspace
    tag_args = ["tag", "-a", "0.1.0", "-m", "release"] if annotated else ["tag", "0.1.0"]
    subprocess.run([env["BAMT_REAL_GIT"], *tag_args], cwd=repo, env=env, check=True, capture_output=True)
    if stale:
        subprocess.run(
            [env["BAMT_REAL_GIT"], "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "fix"],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
        )
    env["BAMT_RELEASE_EXISTS"] = "1"
    name = "Blue-Archive-Modding-and-Patching-Tool-0.1.0-windows-x64.exe"
    result = run_release(repo, env, name)
    if stale:
        assert result.returncode != 0 and "tag 0.1.0 does not point at HEAD" in result.stderr
        assert not Path(env["BAMT_RELEASE_LOG"]).exists()
    else:
        assert result.returncode == 0, result.stderr
        commands = [json.loads(line) for line in Path(env["BAMT_RELEASE_LOG"]).read_text().splitlines()]
        assert commands[-1] == ["gh", "release", "upload", "0.1.0", "--clobber", name, name + ".md5"]


@pytest.mark.parametrize("build_version, accepted", [("0.1.0-alpha", True), ("0.1.0-alpha.1", False), ("0.1.0", False)])
def test_release_requires_exact_prerelease_version(release_workspace, build_version: str, accepted: bool) -> None:
    repo, env = release_workspace
    (repo / "pyproject.toml").write_text('[project]\nversion = "0.1.0-alpha"\n')
    for args in (["add", "pyproject.toml"], ["-c", "commit.gpgsign=false", "commit", "-qm", "prerelease"]):
        subprocess.run([env["BAMT_REAL_GIT"], *args], cwd=repo, env=env, check=True, capture_output=True)
    name = f"Blue-Archive-Modding-and-Patching-Tool-{build_version}-macos-arm64.dmg"
    result = run_release(repo, env, name)
    if accepted:
        assert result.returncode == 0, result.stderr
        commands = [json.loads(line) for line in Path(env["BAMT_RELEASE_LOG"]).read_text().splitlines()]
        assert commands[-1][3] == "0.1.0-alpha" and "--prerelease" in commands[-1]
    else:
        assert result.returncode != 0 and "is not a 0.1.0-alpha build" in result.stderr
        assert not Path(env["BAMT_RELEASE_LOG"]).exists()


MAC_BUILD = "Blue-Archive-Modding-and-Patching-Tool-0.1.0-macos-arm64"


def uploaded(env: dict[str, str]) -> list[str]:
    return [json.loads(line) for line in Path(env["BAMT_RELEASE_LOG"]).read_text().splitlines()][-1]


@pytest.mark.parametrize("sidecar", ["missing", "image only", "no newline", "both"])
def test_release_uploads_a_delta_and_lists_it_in_the_images_md5(release_workspace, sidecar: str) -> None:
    repo, env = release_workspace
    image, change = f"{MAC_BUILD}.dmg", f"{MAC_BUILD}.delta"
    digest = hashlib.md5(b"fixture build").hexdigest()
    lines = f"{digest}  {image}\n{digest}  {change}\n"
    if sidecar != "missing":
        text = {"image only": f"{digest}  {image}\n", "no newline": f"{digest}  {image}", "both": lines}[sidecar]
        (repo / (image + ".md5")).write_text(text)
    result = run_release(repo, env, change, image)  # the order of the arguments does not matter
    assert result.returncode == 0, result.stderr
    assert (repo / (image + ".md5")).read_text() == lines
    assert uploaded(env)[-3:] == [image, image + ".md5", change]
    assert "warning: " + change not in result.stderr


@pytest.mark.parametrize(
    "names, message",
    [
        ([f"{MAC_BUILD}.delta"], "needs its disk image"),
        ([f"{MAC_BUILD}.delta", MAC_BUILD.replace("arm64", "x86_64") + ".dmg"], "needs its disk image"),
        (["Blue-Archive-Modding-and-Patching-Tool-0.1.1-macos-arm64.delta"], "is not a 0.1.0 build"),
        (["Blue-Archive-Modding-and-Patching-Tool-0.1.0-windows-x64.delta"], "is not a 0.1.0 build"),
    ],
)
def test_release_rejects_a_delta_without_its_build(release_workspace, names: list[str], message: str) -> None:
    repo, env = release_workspace
    result = run_release(repo, env, *names)
    assert result.returncode != 0 and message in result.stderr
    assert not Path(env["BAMT_RELEASE_LOG"]).exists()


def test_release_rejects_a_delta_that_differs_from_its_md5(release_workspace) -> None:
    repo, env = release_workspace
    image, change = f"{MAC_BUILD}.dmg", f"{MAC_BUILD}.delta"
    digest = hashlib.md5(b"fixture build").hexdigest()
    (repo / (image + ".md5")).write_text(f"{digest}  {image}\n{'0' * 32}  {change}\n")
    result = run_release(repo, env, image, change)
    assert result.returncode != 0 and f"MD5 mismatch: {change}" in result.stderr
    assert not Path(env["BAMT_RELEASE_LOG"]).exists()


def test_release_checks_the_images_own_line_and_warns_about_a_delta_left_out(release_workspace) -> None:
    repo, env = release_workspace
    image, change = f"{MAC_BUILD}.dmg", f"{MAC_BUILD}.delta"
    digest = hashlib.md5(b"fixture build").hexdigest()
    (repo / (image + ".md5")).write_text(f"{digest}  {change}\n{'0' * 32}  {image}\n")
    result = run_release(repo, env, image)
    assert result.returncode != 0 and f"MD5 mismatch: {image}" in result.stderr
    (repo / (image + ".md5")).write_text(f"{digest}  {image}\n{digest}  {change}\n")
    result = run_release(repo, env, image)
    assert result.returncode == 0, result.stderr
    assert f"warning: {change} is listed" in result.stderr and change not in uploaded(env)


def test_release_notes_belong_to_the_exact_detected_tag():
    old = {**release("0.5.0"), "body": "Old notes"}
    selected = {**release("v0.6.0"), "body": "<script>literal</script>\n![image](https://example.invalid/x)"}
    info = updater.latest([old, selected, {**release("0.7.0", draft=True), "body": "Draft"}], "0.4.0", None)
    assert info.to_json()["notes"] == selected["body"]
    assert info.page == f"https://github.com/{updater.REPO}/releases/tag/v0.6.0"
    for body in ("", None, {}, 42):
        assert updater.latest([{**selected, "body": body}], "0.4.0", None).notes == ""


@pytest.mark.parametrize(
    "version, expected",
    [
        ("0.6.0-alpha.9", True),
        ("0.6.0-alpha.9-dev", True),
        ("0.6.0-dev", True),
        ("0.6.0+alpha.9", False),
        ("0.6.0", False),
        ("invalid", False),
        (None, False),
    ],
)
def test_prerelease_preview_gate_uses_running_version(version, expected):
    assert updater.prerelease_previews(version) is expected


@pytest.mark.parametrize(
    "version, expected",
    [
        ("0.7.0-alpha.9", True),
        ("0.7.0-beta.3", True),
        ("0.7.0-rc.2-dev", True),
        ("0.7.0-dev", True),
        ("0.7.0-rc.2", False),
        ("0.7.0-rc", False),
        ("0.7.0", False),
        ("invalid", False),
        (None, False),
    ],
)
def test_button_size_tags_skip_packaged_release_candidates(version, expected):
    assert updater.button_size_tags(version) is expected


@pytest.mark.parametrize("version", ["0.1.0", "0.1.0-rc.2"])
def test_release_uploads_the_apps_short_notes_as_release_notes_md(release_workspace, version: str) -> None:
    repo, env = release_workspace
    notes = repo / "src" / "bmpt" / "assets" / "release-notes" / "0.1.0.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("Short notes\n")
    (repo / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
    git = [env["BAMT_REAL_GIT"], "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "."], cwd=repo, env=env, check=True, capture_output=True)
    subprocess.run([*git, "commit", "-qm", "notes"], cwd=repo, env=env, check=True, capture_output=True)
    gh_stub = Path(env["PATH"].split(os.pathsep)[0]) / "gh"
    # Record the uploaded notes' text too: the staged copy is gone once the script ends.
    gh_stub.write_text(
        gh_stub.read_text()
        + """for arg in sys.argv[1:]:
    if arg.endswith("/release-notes.md"):
        with open(os.environ["BAMT_RELEASE_LOG"] + ".notes", "w") as out:
            out.write(open(arg).read())
"""
    )
    name = f"Blue-Archive-Modding-and-Patching-Tool-{version}-windows-x64.exe"
    result = run_release(repo, env, name)
    assert result.returncode == 0, result.stderr
    create = [json.loads(line) for line in Path(env["BAMT_RELEASE_LOG"]).read_text().splitlines()][-1]
    assert create[:3] == ["gh", "release", "create"] and create[-3:-1] == [name, name + ".md5"]
    assert Path(create[-1]).name == "release-notes.md" and not Path(create[-1]).exists()
    assert Path(env["BAMT_RELEASE_LOG"] + ".notes").read_text() == "Short notes\n"


def test_latest_offers_no_pre_release_unless_asked():
    releases = [built("0.8.0", prerelease=False), built("0.8.1-rc.5"), built("0.8.1-rc.4")]
    # stable and pre-release runs alike are offered only the stable release above them
    assert updater.latest(releases, "0.7.0", WIN).version == "0.8.0"
    assert updater.latest(releases, "0.8.0", WIN) is None
    assert updater.latest(releases, "0.8.1-rc.4", WIN) is None
    assert updater.latest([*releases, built("0.8.1")], "0.8.1-rc.4", WIN).version == "0.8.1"
    assert updater.latest(releases, "0.8.0", WIN, prereleases=True).version == "0.8.1-rc.5"
