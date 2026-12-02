"""Tests for delta updates of the macOS app, on small synthetic bundles (no network, no disk image, no codesign)."""

import base64
import hashlib
import importlib.util
import io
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

from bmpt.core.errors import ServiceError
from bmpt.host import delta, updater

zstandard = pytest.importorskip("zstandard")
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS delta updates")

MAC = "-macos-arm64.dmg"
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


# --- an update through the client ---


class Response:
    def __init__(self, data: bytes):
        self.stream, self.headers = io.BytesIO(data), {"Content-Length": str(len(data))}

    def read(self, n: int = -1) -> bytes:
        return self.stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Server:
    """A release's files by URL, and the URLs asked for."""

    def __init__(self, monkeypatch):
        self.files: dict[str, bytes] = {}
        self.asked: list[str] = []
        monkeypatch.setattr(updater, "_get", lambda url, timeout: self.get(url))
        monkeypatch.setattr(updater.urllib.request, "urlopen", lambda req, timeout=0: Response(self.get(req.full_url)))

    def get(self, url: str) -> bytes:
        self.asked.append(url)
        return self.files[url]

    def asset(self, name: str, data: bytes, size: int | None = None) -> updater.Asset:
        url = f"https://example.invalid/{name}"
        self.files[url] = data
        return updater.Asset(name, url, len(data) if size is None else size)


IMAGE = b"the whole disk image" * 10_000


class Update:
    """An installed app, a server and the update's description, with the deltas given as ``(base, version, file)``."""

    def __init__(self, tmp_path: Path, monkeypatch, installed: Path, deltas: list[tuple[str, str, Path]]):
        apps = tmp_path / "Apps"
        apps.mkdir()
        self.app = apps / "Tool.app"
        shutil.copytree(installed, self.app, symlinks=True)
        if sys.platform == "darwin":
            # copytree keeps no extended attributes on macOS
            for relative, entry in delta.scan(installed).items():
                if entry.type == "file" and entry.attributes:
                    (self.app / relative).chmod(0o644)
                    delta.set_signature_attributes(self.app / relative, entry.attributes)
                    (self.app / relative).chmod(entry.mode)
        self.dest = tmp_path / "downloads"
        self.server = Server(monkeypatch)
        self.verified: list[Path] = []
        monkeypatch.setattr(updater, "install_target", lambda: self.app)
        monkeypatch.setattr(delta, "verify_signature", self.verified.append)
        steps = []
        for base, version, path in deltas:
            data = path.read_bytes()
            checksum = f"{hashlib.md5(IMAGE).hexdigest()}  Tool-{version}{MAC}\n{hashlib.md5(data).hexdigest()}  "
            steps.append(
                updater.DeltaStep(
                    base,
                    version,
                    self.server.asset(path.name, data),
                    self.server.asset(f"Tool-{version}{MAC}.md5", (checksum + path.name + "\n").encode()),
                )
            )
        version = deltas[-1][1]
        self.info = updater.UpdateInfo(
            version,
            deltas[0][0],
            "",
            self.server.asset(f"Tool-{version}{MAC}", IMAGE),
            steps[-1].checksum,
            deltas=steps,
        )
        self.before = delta.tree_digest(self.app)

    def download(self, progress=None) -> tuple[Path, str]:
        return updater.download(self.info, self.dest, progress)

    def assert_fell_back(self) -> None:
        path, digest = self.download()
        assert path == self.dest / self.info.asset.name and path.read_bytes() == IMAGE
        assert digest == hashlib.md5(IMAGE).hexdigest()
        assert [p.name for p in self.app.parent.iterdir()] == ["Tool.app"]  # no staged copy remains
        assert [p.name for p in self.dest.iterdir()] == [path.name]  # no delta or partial file remains
        assert delta.tree_digest(self.app) == self.before


@pytest.fixture
def update(tmp_path, monkeypatch, old, new):
    return Update(tmp_path, monkeypatch, old, [("1.0.0", "1.1.0", written(tmp_path, old, new))])


@mac_only
def test_download_stages_the_new_app_beside_the_installed_one(update, new):
    seen = []
    path, digest = update.download(lambda done, total, name: seen.append((done, total, name)))
    assert path.parent == update.app.parent and path.name.startswith(".Tool.delta-") and path.suffix == ".app"
    assert delta.scan(path) == delta.scan(new)
    assert digest == delta.tree_digest(new) and update.verified == [path]
    assert stat.S_IMODE(path.stat().st_mode) == stat.S_IMODE(update.app.stat().st_mode)
    assert delta.tree_digest(update.app) == update.before
    assert list(update.dest.iterdir()) == []
    size = update.info.download_size
    assert size == update.info.deltas[0].asset.size and seen[-1] == (size, size, update.info.deltas[0].asset.name)
    assert update.info.asset.url not in update.server.asked


@mac_only
def test_download_chains_the_deltas_of_skipped_releases(tmp_path, monkeypatch, old, new):
    last_files = {**NEW, STRINGS: (b'{"a": 3}', 0o644, signed("strings 3"))}
    del last_files["MacOS/data/new.bin"]
    last = build_app(tmp_path / "last" / "Tool.app", last_files)
    deltas = [
        ("1.0.0", "1.1.0", written(tmp_path, old, new)),
        ("1.1.0", "1.2.0", written(tmp_path, new, last, "1.1.0", "1.2.0")),
    ]
    update = Update(tmp_path, monkeypatch, old, deltas)
    seen = []
    path, digest = update.download(lambda done, total, name: seen.append((done, total)))
    assert delta.scan(path) == delta.scan(last) and digest == delta.tree_digest(last)
    total = sum(p.stat().st_size for _, _, p in deltas)
    assert seen == sorted(seen) and seen[-1] == (total, total)


@mac_only
def test_download_replaces_what_an_earlier_update_left(update):
    leftover = update.app.parent / ".Tool.delta-earlier.app" / "Contents"
    leftover.mkdir(parents=True)
    leftover.chmod(0o555)
    first, _ = update.download()
    second, _ = update.download()
    assert sorted(p.name for p in update.app.parent.iterdir()) == sorted(["Tool.app", second.name])
    assert not first.exists()


def edits(change):
    """A breaker that rewrites the delta's manifest and lists the new file in the checksum."""
    return lambda update: tamper(update, edit=change)


def tamper(update, **changes) -> None:
    step = update.info.deltas[0]
    path = update.dest.parent / "tampered.delta"
    path.write_bytes(update.server.files[step.asset.url])
    rewrite(path, **changes)
    serve(update, path.read_bytes())


def serve(update, data: bytes) -> None:
    step = update.info.deltas[0]
    update.server.files[step.asset.url] = data
    update.server.files[step.checksum.url] = (
        f"{hashlib.md5(IMAGE).hexdigest()}  {update.info.asset.name}\n"
        f"{hashlib.md5(data).hexdigest()}  {step.asset.name}\n"
    ).encode()
    step.asset.size = len(data)


def installed(update, name: str) -> Path:
    path = update.app / "Contents" / name
    if path.exists():
        path.chmod(0o644)
    return path


def broken_base(name: str, content: bytes | None):
    def breaker(update):
        path = installed(update, name)
        if content is None:
            path.unlink()
        else:
            path.write_bytes(content)
        update.before = delta.tree_digest(update.app)

    return breaker


def wrong_md5(update) -> None:
    step = update.info.deltas[0]
    update.server.files[step.checksum.url] = (
        f"{hashlib.md5(IMAGE).hexdigest()}  {update.info.asset.name}\n{'0' * 32}  {step.asset.name}\n"
    ).encode()


def unlisted_md5(update) -> None:
    step = update.info.deltas[0]
    update.server.files[step.checksum.url] = f"{hashlib.md5(IMAGE).hexdigest()}  {update.info.asset.name}\n".encode()


def longer_than_listed(update) -> None:
    update.info.deltas[0].asset.size -= 1


def unreachable(update) -> None:
    del update.server.files[update.info.deltas[0].asset.url]


def corrupt_member(update) -> None:
    tamper(update, members=lambda manifest, held: {name: b"not zstd" for name in held})


def bomb(update) -> None:
    """A member that makes far more than the manifest lists."""
    huge = zstandard.ZstdCompressor().compress(bytes(20_000_000))

    def swap(manifest, held):
        return {item["member"]: huge for item in manifest["files"] if item["path"] == "MacOS/data/new.bin"}

    tamper(update, members=swap)


def other_content(update) -> None:
    """A member of the listed size whose content differs."""

    def swap(manifest, held):
        item = next(i for i in manifest["files"] if i["path"] == "MacOS/data/new.bin")
        return {item["member"]: zstandard.ZstdCompressor().compress(b"bad " * 5000)}

    tamper(update, members=swap)


def traversal(path: str):
    def change(manifest, files):
        files["MacOS/data/new.bin"]["path"] = path

    return edits(change)


def add(*items: dict):
    return edits(lambda manifest, files: manifest["files"].extend(items))


def set_field(name: str, field: str, value):
    return edits(lambda manifest, files: files[name].__setitem__(field, value))


def folder(path: str) -> dict:
    return {"path": path, "type": "dir", "mode": 0o755}


def link(path: str, target: str) -> dict:
    return {"path": path, "type": "symlink", "target": target}


ATTRIBUTE = base64.b64encode(b"x").decode()
BREAKERS = {
    "base file changed": broken_base("MacOS/program", b"modified"),
    "kept file changed": broken_base("MacOS/same.dylib", b"modified"),
    "replaced file changed": broken_base("Info.plist", b"modified"),
    "base file missing": broken_base("MacOS/program", None),
    "kept file missing": broken_base("MacOS/data/kept.txt", None),
    "wrong md5": wrong_md5,
    "md5 not listed": unlisted_md5,
    "download longer than listed": longer_than_listed,
    "download fails": unreachable,
    "no zip": lambda update: serve(update, b"not a zip"),
    "corrupt member": corrupt_member,
    "oversized output": bomb,
    "wrong content": other_content,
    "unknown format": edits(lambda manifest, files: manifest.__setitem__("format", 2)),
    "other base version": edits(lambda manifest, files: manifest.__setitem__("from", "0.9.0")),
    "parent traversal": traversal("MacOS/../../escaped"),
    "leading traversal": traversal("../escaped"),
    "absolute path": traversal("/tmp/escaped"),
    "backslash path": traversal("MacOS\\..\\escaped"),
    "dot segment": traversal("MacOS/./escaped"),
    "empty segment": traversal("MacOS//escaped"),
    "colon path": traversal("MacOS/c:escaped"),
    "path not a string": traversal(7),
    "duplicate path": add(folder("MacOS"), folder("MacOS")),
    "path differing in case": add(folder("macos")),
    "absolute link": add(link("MacOS/escape", "/etc")),
    "escaping link": add(link("MacOS/escape", "../../outside")),
    "link chain escaping": add(folder("MacOS/d"), link("MacOS/d/up", ".."), link("MacOS/d/out", "up/../..")),
    "entry below a link": add(folder("MacOS/tcl/below")),
    "entry below no folder": add(folder("MacOS/missing/below")),
    "unknown type": add({"path": "MacOS/pipe", "type": "fifo", "mode": 0o644}),
    "setuid mode": set_field("MacOS/program", "mode", 0o4755),
    "huge size": set_field("MacOS/data/new.bin", "size", delta.FILE_LIMIT + 1),
    "negative size": set_field("MacOS/data/new.bin", "size", -1),
    "unlisted member": lambda update: tamper(update, extra={"999.zst": b"x"}),
    "missing member": set_field("MacOS/program", "member", "999.zst"),
    "shared member": edits(
        lambda manifest, files: files["Info.plist"].__setitem__("member", files["MacOS/data/new.bin"]["member"])
    ),
    "patch without a base": edits(lambda manifest, files: files["MacOS/program"].pop("base_sha256")),
    "deflated member": lambda update: tamper(update, compression=zipfile.ZIP_DEFLATED),
    "quarantine attribute": set_field("MacOS/data/kept.txt", "xattrs", {"com.apple.quarantine": ATTRIBUTE}),
    "unknown signature attribute": set_field(
        "MacOS/data/kept.txt", "xattrs", {"com.apple.cs.CodeEntitlements": ATTRIBUTE}
    ),
    "attribute not base64": set_field("MacOS/data/kept.txt", "xattrs", {DIRECTORY: "not base64!"}),
    "attribute too large": set_field(
        "MacOS/data/kept.txt",
        "xattrs",
        {DIRECTORY: base64.b64encode(bytes(delta.ATTRIBUTE_LIMIT + 1)).decode()},
    ),
    "member on a folder": add({**folder("MacOS/signed"), "member": "0.zst", "kind": "whole"}),
    "manifest too deep": lambda update: serve(update, raw_delta(b"[" * 100_000)),
    "manifest not json": lambda update: serve(update, raw_delta(b"\xff not json")),
    "manifest too large": lambda update: serve(update, raw_delta(b" " * (delta.MANIFEST_LIMIT + 1))),
}


def raw_delta(manifest: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(delta.MANIFEST, manifest)
    return buffer.getvalue()


@mac_only
@pytest.mark.parametrize("breaker", BREAKERS.values(), ids=BREAKERS.keys())
def test_a_delta_that_does_not_check_out_falls_back_to_the_full_build(update, breaker, tmp_path, caplog):
    update.dest.mkdir()
    breaker(update)
    update.assert_fell_back()
    assert "delta update failed" in caplog.text
    assert not list(tmp_path.rglob("escaped"))


@mac_only
def test_an_attribute_cap_over_all_files_falls_back(update, monkeypatch):
    monkeypatch.setattr(delta, "ATTRIBUTES_LIMIT", 10)
    update.assert_fell_back()


@mac_only
def test_a_staged_app_codesign_rejects_falls_back(update, monkeypatch):
    def reject(app):
        raise delta.DeltaError("signature check failed")

    monkeypatch.setattr(delta, "verify_signature", reject)
    update.assert_fell_back()


@mac_only
def test_a_staged_copy_that_cannot_be_made_falls_back(update, monkeypatch):
    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(delta, "clone_app", full)
    update.assert_fell_back()


@mac_only
def test_only_a_failed_full_download_is_an_error(update):
    unreachable(update)
    del update.server.files[update.info.asset.url]
    with pytest.raises(ServiceError) as error:
        update.download()
    assert error.value.code == "update_download_failed"


def test_without_an_install_to_copy_the_full_build_is_downloaded(update, monkeypatch):
    monkeypatch.setattr(updater, "install_target", lambda: None)
    update.assert_fell_back()
    assert update.info.deltas[0].asset.url not in update.server.asked


def test_codesign_rejects_an_app_without_a_signature_check_passing(tmp_path, monkeypatch):
    seen = []

    def run(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 1, "", "code object is not signed at all")

    monkeypatch.setattr(delta.subprocess, "run", run)
    with pytest.raises(delta.DeltaError, match="not signed"):
        delta.verify_signature(tmp_path)
    assert seen == [["/usr/bin/codesign", "--verify", "--deep", "--strict", str(tmp_path)]]


# --- installing a staged app ---


@mac_only
@pytest.mark.parametrize("change", [None, "content", "attribute", "missing"])
def test_a_staged_app_is_checked_again_before_the_swap(update, monkeypatch, tmp_path, change):
    staged, digest = update.download()
    if change == "content":
        installed_file = staged / "Contents/MacOS/same.dylib"
        installed_file.write_bytes(b"changed after the check")
    elif change == "attribute":
        subprocess.run(["/usr/bin/xattr", "-d", DIRECTORY, str(staged / "Contents/MacOS/data/kept.txt")], check=True)
    elif change == "missing":
        shutil.rmtree(staged)
    monkeypatch.setattr(updater, "is_compiled", lambda: True)
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **kw: calls.append(a))
    make_temp = updater.tempfile.mkstemp
    monkeypatch.setattr(updater.tempfile, "mkstemp", lambda **kw: make_temp(dir=tmp_path, **kw))
    if change:
        with pytest.raises(ServiceError) as error:
            updater.prepare_install(staged, digest)
        assert error.value.code == ("update_download_failed" if change == "missing" else "update_checksum_mismatch")
        assert not list(tmp_path.glob("bamt-update-*.sh")) and calls == []
        return
    updater.prepare_install(staged, digest)()
    script = Path(calls[0][0][1]).read_text()
    assert str(staged) in script and "hdiutil" not in script


def test_start_up_discards_what_updates_left(tmp_path, monkeypatch):
    app = tmp_path / "Tool.app"
    names = [".Tool.delta-a.app", ".Tool.app.previous", ".Other.delta-a.app", "Tool.delta-b.app", ".Tool.delta-c"]
    for name in ["Tool.app", *names]:
        (tmp_path / name / "Contents").mkdir(parents=True)
    monkeypatch.delenv("BAMT_DEV_ROOTS", raising=False)
    monkeypatch.delenv("BAMT_DEV_WRITABLE", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(updater, "install_target", lambda: app)
    monkeypatch.setattr(updater, "is_compiled", lambda: False)
    updater.discard_staged_updates()
    assert len(list(tmp_path.iterdir())) == 6
    monkeypatch.setattr(updater, "is_compiled", lambda: True)
    updater.discard_staged_updates()
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["Tool.app", *names[2:]])


def test_a_staged_copy_is_no_older_neighbor_of_the_app(tmp_path, monkeypatch):
    app = tmp_path / "Blue Archive Modding and Patching Tool.app"
    app.mkdir()
    (tmp_path / ".Blue Archive Modding and Patching Tool.delta-a.app").mkdir()
    monkeypatch.setattr(sys, "platform", "darwin")
    assert updater._has_older_neighbor(app) is False
    (tmp_path / "BlueArchive Modding old.app").mkdir()
    assert updater._has_older_neighbor(app) is True


# --- choosing the deltas ---


def published(version: str, change: int | None = 10, checksum: bool = True, build: int | None = 100, draft=False):
    """A release with a disk image of ``build`` bytes and a delta of ``change`` bytes; None leaves one out."""
    stem = f"Tool-{version}-macos-arm64"
    assets = {}
    if build is not None:
        assets[f"{stem}.dmg"] = build
        if checksum:
            assets[f"{stem}.dmg.md5"] = 80
    if change is not None:
        assets[f"{stem}.delta"] = change
    return {
        "tag_name": version,
        "draft": draft,
        "assets": [{"name": n, "browser_download_url": f"https://x/{n}", "size": s} for n, s in assets.items()],
    }


def chain(
    releases: list[dict], current: str = "1.0.0", suffix: str = MAC, prereleases: bool = True
) -> list[tuple[str, str]]:
    info = updater.latest(releases, current, suffix, prereleases=prereleases)
    return [(step.base, step.version) for step in info.deltas]


def test_one_release_ahead_is_one_delta():
    releases = [published("1.0.0", change=None), published("1.1.0")]
    assert chain(releases) == [("1.0.0", "1.1.0")]
    info = updater.latest(releases, "1.0.0", MAC)
    assert info.download_size == 10 and info.asset.size == 100
    assert info.deltas[0].asset.name.endswith(".delta") and info.deltas[0].checksum.name.endswith(".dmg.md5")


def test_skipped_releases_chain_oldest_first_over_releases_with_this_build():
    releases = [
        published("1.2.0"),
        published("1.0.0"),
        published("1.1.0-rc.1"),
        published("1.1.5", build=None, change=None),  # no build for this platform: not on the way
        published("1.1.9", draft=True),  # not published
        published("1.1.0"),
        published("0.9.0"),
        published("1.3.0", checksum=False),  # not the release offered: no checksum
    ]
    assert chain(releases) == [("1.0.0", "1.1.0-rc.1"), ("1.1.0-rc.1", "1.1.0"), ("1.1.0", "1.2.0")]
    assert chain(releases, "1.1.0-rc.1") == [("1.1.0-rc.1", "1.1.0"), ("1.1.0", "1.2.0")]
    assert updater.latest(releases, "1.0.0", MAC, prereleases=True).download_size == 30
    # without pre-releases the chain runs over stable releases only, and a pre-release run has none
    assert chain(releases, prereleases=False) == [("1.0.0", "1.1.0"), ("1.1.0", "1.2.0")]
    assert chain(releases, "1.1.0-rc.1", prereleases=False) == []


@pytest.mark.parametrize(
    "releases",
    [
        [published("1.1.0"), published("1.2.0")],  # the running version is not published
        [published("1.0.0", build=None), published("1.1.0")],  # nor with this build
        [published("1.0.0"), published("1.1.0", change=None), published("1.2.0")],
        [published("1.0.0"), published("1.1.0", checksum=False), published("1.2.0")],
        [published("1.0.0"), published("1.1.0", change=0), published("1.2.0")],
        [published("1.0.0"), published("1.1.0", change=delta.DELTA_LIMIT + 1, build=10**12), published("1.2.0")],
        [published("1.0.0"), published("1.2.0", change=None)],
    ],
    ids=["unpublished", "no build", "no delta", "no checksum", "unknown size", "over the cap", "old release"],
)
def test_a_broken_chain_means_the_full_build(releases):
    info = updater.latest(releases, "1.0.0", MAC)
    assert info.version == "1.2.0" or info.version == "1.1.0"
    assert info.deltas == [] and info.download_size == info.asset.size


@pytest.mark.parametrize("sizes, used", [((30, 30), True), ((31, 30), False), ((60,), True), ((61,), False)])
def test_deltas_over_the_share_of_the_full_build_are_not_used(sizes, used):
    releases = [published("1.0.0")] + [published(f"1.{i + 1}.0", change=size) for i, size in enumerate(sizes)]
    assert bool(chain(releases)) is used


def test_other_platforms_download_the_full_build():
    releases = [published("1.0.0"), published("1.1.0")]
    for item in releases:
        for asset in item["assets"]:
            asset["name"] = asset["name"].replace("-macos-arm64.dmg", "-windows-x64.exe")
    assert chain(releases, suffix="-windows-x64.exe") == []


# --- the build script's tool ---


def make_delta_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "make_delta.py"
    spec = importlib.util.spec_from_file_location("make_delta", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD_NAME = "Blue-Archive-Modding-and-Patching-Tool"


def images(folder: Path, *builds: tuple[str, str]) -> None:
    for version, arch in builds:
        (folder / f"{BUILD_NAME}-{version}-macos-{arch}.dmg").touch()


def image(folder: Path, version: str, arch: str = "arm64") -> Path:
    return folder / f"{BUILD_NAME}-{version}-macos-{arch}.dmg"


def test_the_base_is_the_highest_earlier_tagged_release_of_the_same_build(tmp_path):
    script = make_delta_script()
    images(
        tmp_path,
        ("0.8.0", "arm64"),
        ("0.8.1-rc.2", "arm64"),
        ("0.8.1-rc.10", "arm64"),
        ("0.8.1-rc.11", "arm64"),  # a test build never published: no tag
        ("0.8.1", "arm64"),
        ("0.9.0", "arm64"),
        ("0.8.1-rc.12", "x86_64"),
    )
    (tmp_path / f"{BUILD_NAME}-cli-0.8.1-rc.12-macos-arm64.dmg").touch()
    (tmp_path / f"{BUILD_NAME}-0.8.1-rc.13-macos-arm64.dmg.md5").touch()
    tags = {"0.8.0", "0.8.1-rc.2", "0.8.1-rc.10", "0.8.1-rc.12", "0.8.1-rc.13", "0.9.0", "v0.8.1-rc.11"}
    new = image(tmp_path, "0.8.1")
    # pre-releases are never offered as updates, so none is a base however it is tagged
    assert script.find_base(new, tags) == ("0.8.0", image(tmp_path, "0.8.0"))
    assert script.find_base(new, tags | {"0.8.1-rc.11"}) == ("0.8.0", image(tmp_path, "0.8.0"))
    assert script.find_base(new, tags - {"0.8.0"}) is None
    with pytest.raises(SystemExit):
        script.find_base(tmp_path / "other.dmg", tags)


def test_no_tagged_base_means_no_delta(tmp_path, monkeypatch, capsys):
    script = make_delta_script()
    images(tmp_path, ("0.8.0", "arm64"), ("0.8.1-rc.1", "arm64"))
    new = image(tmp_path, "0.8.1-rc.2")
    assert script.find_base(new, set()) is None
    assert script.find_base(new, {"0.8.1-rc.2", "0.9.0"}) is None  # only the new version or later ones
    monkeypatch.delenv(script.BASE_VARIABLE, raising=False)
    monkeypatch.setattr(script, "release_tags", lambda: set())
    assert script.main(["--find-base", str(new)]) == 0
    assert capsys.readouterr().out == ""


def test_the_named_base_wins_over_the_tags(tmp_path, monkeypatch, capsys):
    script = make_delta_script()
    elsewhere = tmp_path / "published"
    elsewhere.mkdir()
    images(tmp_path, ("0.8.1-rc.3", "arm64"))
    images(elsewhere, ("0.8.0", "arm64"), ("0.8.1", "x86_64"), ("0.9.0", "arm64"))
    new = image(tmp_path, "0.8.1")
    named = image(elsewhere, "0.8.0")
    assert script.find_base(new, {"0.8.1-rc.3"}, named) == ("0.8.0", named)
    monkeypatch.setenv(script.BASE_VARIABLE, str(named))
    monkeypatch.setattr(script, "release_tags", lambda: {"0.8.1-rc.3"})
    assert script.main(["--find-base", str(new)]) == 0
    assert capsys.readouterr().out == f"0.8.0\t{named}\n"
    # another build, a version not below the new one, a missing file or another name stop the build
    for wrong in (image(elsewhere, "0.8.1", "x86_64"), image(elsewhere, "0.9.0"), image(elsewhere, "0.7.0")):
        with pytest.raises(SystemExit):
            script.find_base(new, set(), wrong)
    with pytest.raises(SystemExit):
        script.find_base(new, set(), elsewhere / "base.dmg")


def test_release_tags_are_read_from_the_local_repository(tmp_path):
    git = shutil.which("git")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], [*identity, "commit", "-q", "--allow-empty", "-m", "x"], ["tag", "0.8.1-rc.3"]):
        subprocess.run([git, *args], cwd=tmp_path, env=env, check=True, capture_output=True)
    subprocess.run([git, *identity, "tag", "-a", "0.8.1", "-m", "0.8.1"], cwd=tmp_path, env=env, check=True)
    assert make_delta_script().release_tags(tmp_path) == {"0.8.1-rc.3", "0.8.1"}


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
