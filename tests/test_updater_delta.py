"""Tests for delta updates of the macOS app, on small synthetic bundles (no network, no disk image, no codesign)."""

import hashlib
import importlib.util
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from bmpt.host import delta

zstandard = pytest.importorskip("zstandard")
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS delta updates")

DIRECTORY, REQUIREMENTS, SIGNATURE = (
    f"com.apple.cs.{name}" for name in ("CodeDirectory", "CodeRequirements", "CodeSignature")
)
NOISE = random.Random(7).randbytes(200_000)  # does not compress, so only a patch is much smaller than the file
STRINGS = "MacOS/data/strings.json"


def signed(version: str) -> dict[str, bytes]:
    """The attributes codesign leaves on a data file."""
    if sys.platform != "darwin":
        return {}
    return {DIRECTORY: f"directory {version}".encode(), REQUIREMENTS: b"requirements", SIGNATURE: b""}


# path -> (content, mode, attributes)
OLD = {
    "Info.plist": (b"version 1", 0o644, {}),
    "MacOS/program": (NOISE, 0o755, {}),
    "MacOS/same.dylib": (NOISE[:5000], 0o755, {}),
    "MacOS/data/kept.txt": (b"kept", 0o644, signed("kept")),
    "MacOS/data/resigned.txt": (b"same bytes", 0o644, signed("resigned 1")),
    "MacOS/data/mode.sh": (b"#!/bin/sh\n", 0o644, {}),
    STRINGS: (b'{"a": 1}' + NOISE[:3000], 0o444, signed("strings 1")),
    "MacOS/data/removed.txt": (b"removed", 0o644, signed("removed")),
    "MacOS/becomes-folder": (b"a file", 0o644, {}),
    "Resources/tcl/8.6/init.tcl": (b"tcl", 0o644, {}),
    "Resources/old-only/file": (b"old", 0o644, {}),
}
NEW = {
    "Info.plist": (b"version 2", 0o644, {}),
    "MacOS/program": (NOISE[:100_000] + b"changed" + NOISE[100_007:], 0o755, {}),
    "MacOS/same.dylib": OLD["MacOS/same.dylib"],
    "MacOS/data/kept.txt": OLD["MacOS/data/kept.txt"],
    "MacOS/data/resigned.txt": (b"same bytes", 0o644, signed("resigned 2")),
    "MacOS/data/mode.sh": (b"#!/bin/sh\n", 0o755, {}),
    STRINGS: (b'{"a": 2}' + NOISE[:3000], 0o444, signed("strings 2")),
    "MacOS/data/new.bin": (b"new " * 5000, 0o644, signed("new")),
    "MacOS/data/empty": (b"", 0o644, signed("empty")),
    "MacOS/becomes-folder/inside": (b"inside", 0o644, {}),
    "Resources/tcl/8.6/init.tcl": (b"tcl", 0o644, {}),
}
LINKS = {"MacOS/tcl": "../Resources/tcl"}


def build_app(app: Path, files: dict, links: dict = LINKS, folders: tuple[str, ...] = ()) -> Path:
    contents = app / "Contents"
    contents.mkdir(parents=True)
    for folder in folders:
        (contents / folder).mkdir(parents=True)
    for name, (content, mode, attributes) in files.items():
        path = contents / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        delta.set_signature_attributes(path, attributes)
        path.chmod(mode)
    for name, target in links.items():
        (contents / name).symlink_to(target)
    return app


@pytest.fixture
def old(tmp_path: Path) -> Path:
    return build_app(tmp_path / "old" / "Tool.app", OLD)


@pytest.fixture
def new(tmp_path: Path) -> Path:
    return build_app(tmp_path / "new" / "Tool.app", NEW, folders=("MacOS/empty-folder",))


def written(tmp_path: Path, old: Path, new: Path, source: str = "1.0.0", target: str = "1.1.0") -> Path:
    out = tmp_path / "deltas" / f"Tool-{target}-macos-arm64.delta"
    out.parent.mkdir(exist_ok=True)
    delta.write_delta(old, new, source, target, out)
    return out


def staged_copy(tmp_path: Path, app: Path) -> Path:
    staged = tmp_path / "staged.app"
    staged.mkdir()
    delta.clone_app(app, staged)
    return staged


def manifest_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read(delta.MANIFEST))


def rewrite(path: Path, edit=None, members=None, extra=None, compression=zipfile.ZIP_STORED) -> None:
    """Rewrite a delta: ``edit`` changes the manifest, ``members`` replaces member bytes, ``extra`` adds members."""
    with zipfile.ZipFile(path) as archive:
        held = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(held.pop(delta.MANIFEST))
    if edit:
        edit(manifest, {item["path"]: item for item in manifest["files"]})
    held.update(members(manifest, held) if members else {})
    held.update(extra or {})
    with zipfile.ZipFile(path, "w", compression) as archive:
        for name, data in held.items():
            archive.writestr(name, data)
        archive.writestr(delta.MANIFEST, json.dumps(manifest))


# --- writing and applying ---


def test_a_delta_ships_only_what_changed_and_patches_where_that_is_smaller(tmp_path, old, new):
    path = written(tmp_path, old, new)
    files = {item["path"]: item for item in manifest_of(path)["files"]}
    assert files["MacOS/program"]["kind"] == "patch"
    assert files["MacOS/program"]["base_sha256"] == hashlib.sha256(NOISE).hexdigest()
    assert files["MacOS/data/new.bin"]["kind"] == "whole" and "base_sha256" not in files["MacOS/data/new.bin"]
    assert files["Info.plist"]["kind"] == "whole" and "base_sha256" in files["Info.plist"]
    # equal content travels as no member, whatever else changed about the file
    for name in ("MacOS/same.dylib", "MacOS/data/kept.txt", "MacOS/data/resigned.txt", "MacOS/data/mode.sh"):
        assert "member" not in files[name], name
    assert files["MacOS/tcl"] == {"path": "MacOS/tcl", "type": "symlink", "target": "../Resources/tcl"}
    assert files["MacOS/empty-folder"]["type"] == "dir" and "MacOS/data/removed.txt" not in files
    assert path.stat().st_size < 20_000 and not list(path.parent.glob("*.part"))


def test_applying_a_delta_reproduces_the_new_app_and_leaves_the_base_alone(tmp_path, old, new):
    path = written(tmp_path, old, new)
    before = delta.tree_digest(old)
    staged = staged_copy(tmp_path, old)
    delta.apply_delta(path, staged, "1.0.0", "1.1.0")
    assert delta.scan(staged) == delta.scan(new)
    assert delta.tree_digest(staged) == delta.tree_digest(new)
    assert delta.tree_digest(old) == before
    assert os.readlink(staged / "Contents/MacOS/tcl") == "../Resources/tcl"
    assert stat.S_IMODE((staged / "Contents/MacOS/data/mode.sh").stat().st_mode) == 0o755
    assert not (staged / "Contents/Resources/old-only").exists()


def test_what_the_manifest_does_not_list_is_removed_from_the_staged_copy(tmp_path, old, new):
    path = written(tmp_path, old, new)
    outside = tmp_path / "outside"
    outside.write_text("untouched")
    (old / "Contents/MacOS/stray.txt").write_text("added by someone")
    (old / "Contents/MacOS/stray-link").symlink_to(outside)
    (old / "Contents/MacOS/data/new.bin").symlink_to(outside)  # in the way of a new file
    (old / "Contents/MacOS/empty-folder").symlink_to(tmp_path)  # in the way of a folder
    staged = staged_copy(tmp_path, old)
    delta.apply_delta(path, staged, "1.0.0", "1.1.0")
    assert delta.scan(staged) == delta.scan(new)
    assert outside.read_text() == "untouched" and (old / "Contents/MacOS/stray.txt").exists()


def test_a_delta_is_applied_only_between_its_own_versions(tmp_path, old, new):
    path = written(tmp_path, old, new)
    staged = staged_copy(tmp_path, old)
    for source, target in (("1.0.1", "1.1.0"), ("1.0.0", "1.2.0")):
        with pytest.raises(delta.DeltaError, match="other versions"):
            delta.apply_delta(path, staged, source, target)
    assert delta.scan(staged) == delta.scan(old)


def test_a_base_file_reached_through_a_link_is_refused(tmp_path, old, new):
    path = written(tmp_path, old, new)
    shutil.move(old / "Contents/MacOS/data", tmp_path / "moved")
    (old / "Contents/MacOS/data").symlink_to(tmp_path / "moved")
    staged = staged_copy(tmp_path, old)
    with pytest.raises(delta.DeltaError, match="base file differs"):
        delta.apply_delta(path, staged, "1.0.0", "1.1.0")


def test_writing_refuses_what_a_delta_cannot_carry(tmp_path, old, new):
    out = tmp_path / "out.delta"
    (new / "Icon").write_text("beside Contents")
    with pytest.raises(delta.DeltaError, match="more than Contents"):
        delta.write_delta(old, new, "1", "2", out)
    (new / "Icon").unlink()
    (new / "Contents/MacOS/escape").symlink_to("../../outside")
    with pytest.raises(delta.DeltaError, match="leaves the app"):
        delta.write_delta(old, new, "1", "2", out)
    assert not out.exists() and not list(tmp_path.glob("*.part"))


# --- code signature attributes ---


@mac_only
def test_attributes_are_read_written_and_removed_exactly(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"x")
    wanted = {DIRECTORY: bytes(range(184)), REQUIREMENTS: b"r", SIGNATURE: b""}
    delta.set_signature_attributes(path, wanted)
    assert delta.signature_attributes(path) == wanted
    listed = subprocess.run(["/usr/bin/xattr", str(path)], capture_output=True, text=True, check=True).stdout
    assert set(listed.split()) >= set(wanted)
    subprocess.run(["/usr/bin/xattr", "-w", "com.apple.cs.CodeEntitlements", "x", str(path)], check=True)
    subprocess.run(["/usr/bin/xattr", "-w", "user.other", "stays", str(path)], check=True)
    delta.set_signature_attributes(path, {DIRECTORY: b"changed"})
    assert delta.signature_attributes(path) == {DIRECTORY: b"changed"}
    listed = subprocess.run(["/usr/bin/xattr", str(path)], capture_output=True, text=True, check=True).stdout
    assert "user.other" in listed.split()


@pytest.mark.parametrize("name", ["com.apple.quarantine", "com.apple.cs.CodeEntitlements", "user.other"])
def test_no_other_attribute_can_be_set(tmp_path, name):
    path = tmp_path / "file"
    path.write_bytes(b"x")
    with pytest.raises(delta.DeltaError, match="illegal"):
        delta.set_signature_attributes(path, {name: b"x"})


@mac_only
def test_staging_keeps_restores_and_removes_attributes(tmp_path, old, new):
    path = written(tmp_path, old, new)
    kept, resigned = (old / "Contents/MacOS/data" / name for name in ("kept.txt", "resigned.txt"))
    # the installed files lack one attribute, hold a wrong value and carry two that the release does not have
    subprocess.run(["/usr/bin/xattr", "-d", DIRECTORY, str(kept)], check=True)
    subprocess.run(["/usr/bin/xattr", "-w", REQUIREMENTS, "wrong", str(resigned)], check=True)
    subprocess.run(["/usr/bin/xattr", "-w", "com.apple.cs.CodeEntitlements", "x", str(kept)], check=True)
    subprocess.run(["/usr/bin/xattr", "-w", SIGNATURE, "x", str(old / "Contents/MacOS/same.dylib")], check=True)
    before = delta.tree_digest(old)
    staged = staged_copy(tmp_path, old)
    delta.apply_delta(path, staged, "1.0.0", "1.1.0")
    data = staged / "Contents/MacOS/data"
    assert delta.signature_attributes(data / "kept.txt") == signed("kept")
    assert delta.signature_attributes(data / "resigned.txt") == signed("resigned 2")
    assert delta.signature_attributes(data / "strings.json") == signed("strings 2")  # a read-only file
    assert delta.signature_attributes(data / "empty") == signed("empty")
    assert delta.signature_attributes(staged / "Contents/MacOS/same.dylib") == {}
    assert delta.tree_digest(old) == before


@mac_only
def test_an_attribute_that_does_not_stick_fails_the_staging(tmp_path, old, new, monkeypatch):
    path = written(tmp_path, old, new)
    staged = staged_copy(tmp_path, old)
    libc = delta._libc()

    class Deaf:
        """libc whose setxattr reports success and writes nothing."""

        def __getattr__(self, name):
            return (lambda *args: 0) if name == "setxattr" else getattr(libc, name)

    monkeypatch.setattr(delta, "_libc", Deaf)
    with pytest.raises(delta.DeltaError, match="differ after writing"):
        delta.apply_delta(path, staged, "1.0.0", "1.1.0")


@mac_only
def test_writing_refuses_an_attribute_a_client_would_not_set(tmp_path, old, new):
    target = new / "Contents/MacOS/data/kept.txt"
    subprocess.run(["/usr/bin/xattr", "-w", "com.apple.cs.CodeEntitlements", "x", str(target)], check=True)
    with pytest.raises(delta.DeltaError, match="illegal signature attribute"):
        delta.write_delta(old, new, "1", "2", tmp_path / "out.delta")
    assert not list(tmp_path.glob("out.delta*"))


# --- the build script's tool ---


def make_delta_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "make_delta.py"
    spec = importlib.util.spec_from_file_location("make_delta", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_base_is_the_highest_earlier_version_of_the_same_build(tmp_path, capsys):
    script = make_delta_script()
    name = "Blue-Archive-Modding-and-Patching-Tool"
    for version, arch in [
        ("0.8.0", "arm64"),
        ("0.8.1-rc.2", "arm64"),
        ("0.8.1-rc.10", "arm64"),
        ("0.8.1", "arm64"),
        ("0.9.0", "arm64"),
        ("0.8.1-rc.11", "x86_64"),
    ]:
        (tmp_path / f"{name}-{version}-macos-{arch}.dmg").touch()
    (tmp_path / f"{name}-cli-0.8.1-rc.12-macos-arm64.dmg").touch()
    (tmp_path / f"{name}-0.8.1-rc.13-macos-arm64.dmg.md5").touch()
    new = tmp_path / f"{name}-0.8.1-macos-arm64.dmg"
    assert script.find_base(new) == ("0.8.1-rc.10", tmp_path / f"{name}-0.8.1-rc.10-macos-arm64.dmg")
    assert script.find_base(tmp_path / f"{name}-0.8.0-macos-arm64.dmg") is None
    assert script.main(["--find-base", str(new)]) == 0
    assert capsys.readouterr().out == f"0.8.1-rc.10\t{tmp_path / f'{name}-0.8.1-rc.10-macos-arm64.dmg'}\n"
    with pytest.raises(SystemExit):
        script.find_base(tmp_path / "other.dmg")


@pytest.mark.parametrize("from_image", [False, True])
def test_the_tool_writes_a_delta_from_an_app_or_a_disk_image(tmp_path, monkeypatch, old, new, from_image):
    script = make_delta_script()
    commands = []

    def hdiutil(command, **kwargs):
        commands.append(command)
        mount = Path(command[-2] if command[1] == "attach" else command[2])
        if command[1] == "attach":
            shutil.copytree(old, mount / "Tool.app", symlinks=True)
        else:
            shutil.rmtree(mount / "Tool.app")  # a detached mount folder is empty
        return subprocess.CompletedProcess(command, 0)

    base = old
    if from_image:
        base = tmp_path / "old.dmg"
        base.touch()
        run = subprocess.run
        monkeypatch.setattr(
            script.subprocess,
            "run",
            lambda command, **kw: hdiutil(command) if command[0] == "hdiutil" else run(command, **kw),
        )
    out = tmp_path / "Tool.delta"
    args = ["--old", str(base), "--new", str(new), "--from", "1.0.0", "--to", "1.1.0", "--out", str(out)]
    assert script.main(args) == 0
    assert (manifest_of(out)["from"], manifest_of(out)["to"]) == ("1.0.0", "1.1.0")
    if from_image:
        attach, detach = commands
        assert attach[:5] == ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint"]
        assert detach == ["hdiutil", "detach", attach[5]] and not Path(attach[5]).exists()
    staged = staged_copy(tmp_path, old)
    delta.apply_delta(out, staged, "1.0.0", "1.1.0")
    # an image copied by the stub keeps no attributes, which the delta takes from the new app anyway
    assert delta.scan(staged) == delta.scan(new)


def test_the_tool_needs_all_of_its_arguments(tmp_path):
    with pytest.raises(SystemExit):
        make_delta_script().main(["--old", str(tmp_path)])
