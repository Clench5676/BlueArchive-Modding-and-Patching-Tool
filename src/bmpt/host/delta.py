"""Delta updates of the macOS app: the ``.delta`` format, writing one and applying it to a staged copy of the app.

A ``.delta`` file is a zip of ``manifest.json`` and one ``<n>.zst`` member per file the release ships. The manifest
names the version the delta starts from (``from``) and the one it makes (``to``), and lists every folder, file and
symlink below the new build's ``Contents/``. A changed or new file names a member: the whole file, or a patch against
the file at the same path in the base build, compressed with zstd. Besides content and mode, each file lists its code
signature attributes: the signature of a file that is not Mach-O code lives in extended attributes, so equal bytes
alone do not verify.

A delta is untrusted input. Its paths, sizes, link targets and attribute names are checked before anything is
written, everything is written below the staged copy, and the result is compared with the manifest entry by entry.
"""

from __future__ import annotations

import base64
import ctypes
import functools
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from bmpt.engine import is_safe_relative_name

FORMAT = 1
MANIFEST = "manifest.json"
SUFFIX = ".delta"
SIGNATURE_PREFIX = "com.apple.cs."
# The attributes codesign keeps a detached signature in; a delta may write no other attribute.
SIGNATURE_ATTRIBUTES = frozenset(
    SIGNATURE_PREFIX + name for name in ("CodeDirectory", "CodeRequirements", "CodeSignature")
)

# Caps on a delta, several times what a build holds.
DELTA_LIMIT = 512 << 20  # bytes of the .delta file
MANIFEST_LIMIT = 8 << 20
ENTRY_LIMIT = 20_000
FILE_LIMIT = 256 << 20  # one file, so also one patch base and one decompressed member
TREE_LIMIT = 1 << 30  # all files together
ATTRIBUTE_LIMIT = 4 << 10  # one attribute value
ATTRIBUTES_LIMIT = 4 << 20  # all attribute values together
PATH_LIMIT = 1024

WINDOW_LOG = 28  # the largest zstd window: it spans a file of FILE_LIMIT and bounds the decompressor's memory
LEVEL = 19
CHUNK = 1 << 20

_SHA256 = re.compile(r"[0-9a-f]{64}")
_MEMBER = re.compile(r"[0-9]{1,5}\.zst")
_XATTR_NOFOLLOW = 0x0001


class DeltaError(Exception):
    """A delta that cannot be written or applied, or a staged app that does not check out."""


@dataclass
class Entry:
    """One folder, file or symlink below ``Contents/``: ``type`` is ``dir``, ``file`` or ``symlink``.

    Folders and files have a mode; files a size, a SHA-256 and their signature attributes; symlinks a target.
    """

    type: str
    mode: int = 0
    size: int = 0
    sha256: str = ""
    target: str = ""
    attributes: dict[str, bytes] = field(default_factory=dict)


@dataclass
class Shipped:
    """The member that carries a file: its name, ``whole`` or ``patch``, and the base file's SHA-256 ("" if new)."""

    member: str
    kind: str
    base: str


@dataclass
class Manifest:
    """A checked manifest: both versions, the new tree by path and the members by the path they make."""

    source: str
    target: str
    entries: dict[str, Entry]
    shipped: dict[str, Shipped]


# --- code signature attributes (macOS), through libc: Python has no calls for them there ---


@functools.cache
def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    text, data, size = ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t
    number, position = ctypes.c_int, ctypes.c_uint32
    for name, result, arguments in (
        ("listxattr", ctypes.c_ssize_t, [text, data, size, number]),
        ("getxattr", ctypes.c_ssize_t, [text, text, data, size, position, number]),
        ("setxattr", number, [text, text, data, size, position, number]),
        ("removexattr", number, [text, text, number]),
    ):
        function = getattr(libc, name)
        function.restype, function.argtypes = result, arguments
    return libc


def _checked(result: int, path: Path) -> int:
    if result < 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(path))
    return result


def _attribute_names(path: Path) -> list[str]:
    raw = os.fsencode(path)
    size = _checked(_libc().listxattr(raw, None, 0, _XATTR_NOFOLLOW), path)
    if not size:
        return []
    buffer = ctypes.create_string_buffer(size)
    size = _checked(_libc().listxattr(raw, buffer, size, _XATTR_NOFOLLOW), path)
    return [os.fsdecode(name) for name in buffer.raw[:size].split(b"\0") if name]


def _attribute(path: Path, name: str) -> bytes:
    raw, key = os.fsencode(path), os.fsencode(name)
    size = _checked(_libc().getxattr(raw, key, None, 0, 0, _XATTR_NOFOLLOW), path)
    if not size:
        return b""
    buffer = ctypes.create_string_buffer(size)
    size = _checked(_libc().getxattr(raw, key, buffer, size, 0, _XATTR_NOFOLLOW), path)
    return buffer.raw[:size]


def signature_attributes(path: Path) -> dict[str, bytes]:
    """Return the code signature attributes (``com.apple.cs.*``) of a path, links not followed; none off macOS."""
    if sys.platform != "darwin":
        return {}
    return {name: _attribute(path, name) for name in _attribute_names(path) if name.startswith(SIGNATURE_PREFIX)}


def set_signature_attributes(path: Path, wanted: dict[str, bytes]) -> None:
    """Make a file's code signature attributes exactly ``wanted``, then read them back.

    Args:
        path: A writable file.
        wanted: Attribute name to value.

    Raises:
        DeltaError: A name outside ``SIGNATURE_ATTRIBUTES``, attributes asked for off macOS, or a file that reads
            back differently.
        OSError: An attribute cannot be read, written or removed.
    """
    if not wanted.keys() <= SIGNATURE_ATTRIBUTES:
        raise DeltaError(f"illegal signature attribute: {path.name}")
    if sys.platform != "darwin":
        if wanted:
            raise DeltaError("signature attributes need macOS")
        return
    raw = os.fsencode(path)
    present = signature_attributes(path)
    for name in present.keys() - wanted.keys():
        _checked(_libc().removexattr(raw, os.fsencode(name), _XATTR_NOFOLLOW), path)
    for name, value in wanted.items():
        if present.get(name) != value:
            _checked(_libc().setxattr(raw, os.fsencode(name), value, len(value), 0, _XATTR_NOFOLLOW), path)
    if signature_attributes(path) != wanted:
        raise DeltaError(f"signature attributes differ after writing: {path.name}")


# --- trees ---


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _walk(folder: Path, prefix: str = "") -> Iterator[tuple[str, Path, os.stat_result]]:
    for name in sorted(os.listdir(folder)):
        path = folder / name
        info = path.lstat()
        yield prefix + name, path, info
        if stat.S_ISDIR(info.st_mode):
            yield from _walk(path, prefix + name + "/")


def scan(folder: Path) -> dict[str, Entry]:
    """Describe everything below a folder by its relative path, symlinks not followed.

    Raises:
        DeltaError: Something that is no folder, file or symlink, or signature attributes on a folder or link.
        OSError: The tree cannot be read.
    """
    tree = {}
    for relative, path, info in _walk(folder):
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISREG(info.st_mode):
            tree[relative] = Entry("file", mode, info.st_size, _sha256(path), attributes=signature_attributes(path))
            continue
        if stat.S_ISLNK(info.st_mode):
            tree[relative] = Entry("symlink", target=os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            tree[relative] = Entry("dir", mode)
        else:
            raise DeltaError(f"unsupported file type: {relative}")
        if signature_attributes(path):
            raise DeltaError(f"signature attributes on a folder or link: {relative}")
    return tree


def tree_digest(app: Path) -> str:
    """Return an MD5 over everything in an app: names, modes, contents, link targets and signature attributes."""
    listing = [
        [path, e.type, e.mode, e.size, e.sha256, e.target, sorted((n, v.hex()) for n, v in e.attributes.items())]
        for path, e in sorted(scan(app).items())
    ]
    return hashlib.md5(json.dumps(listing).encode("ascii")).hexdigest()


def discard(folder: Path) -> None:
    """Remove a folder, read-only subfolders included; a link is removed itself. What cannot be removed stays."""
    if folder.is_symlink():
        with suppress(OSError):
            folder.unlink()
        return
    for root, _, _ in os.walk(folder):
        with suppress(OSError):
            os.chmod(root, stat.S_IMODE(os.lstat(root).st_mode) | stat.S_IRWXU)
    shutil.rmtree(folder, ignore_errors=True)


def clone_app(installed: Path, staged: Path) -> None:
    """Copy an app's ``Contents`` into the empty folder ``staged``, as APFS clones where the volume allows it.

    Raises:
        DeltaError: The app has no ``Contents`` folder of its own.
        OSError: The copy failed.
    """
    source, target = installed / "Contents", staged / "Contents"
    if source.is_symlink() or not source.is_dir():
        raise DeltaError("the installed app has no Contents folder")
    result = subprocess.run(["/bin/cp", "-c", "-R", "-p", str(source), str(target)], capture_output=True, timeout=300)
    if result.returncode:
        discard(target)
        shutil.copytree(source, target, symlinks=True)


def verify_signature(app: Path) -> None:
    """Check an app's code signature as the build does.

    Raises:
        DeltaError: ``codesign`` rejects the app.
    """
    result = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True, timeout=300
    )
    if result.returncode:
        raise DeltaError(f"signature check failed: {result.stderr.strip()[-500:]}")


# --- the manifest ---


def _require(condition: object, problem: str) -> None:
    if not condition:
        raise DeltaError(problem)


def _number(value: Any, limit: int) -> bool:
    return type(value) is int and 0 <= value <= limit


def _hash(value: Any) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _checked_path(value: Any) -> str:
    _require(
        isinstance(value, str) and 0 < len(value) <= PATH_LIMIT and "\\" not in value and is_safe_relative_name(value),
        f"unsafe path in the manifest: {value!r:.200}",
    )
    return value


def _checked_attributes(path: str, raw: Any) -> dict[str, bytes]:
    _require(isinstance(raw, dict) and raw.keys() <= SIGNATURE_ATTRIBUTES, f"illegal signature attribute: {path}")
    values = {}
    for name, text in raw.items():
        _require(isinstance(text, str) and len(text) <= 2 * ATTRIBUTE_LIMIT, f"bad signature attribute: {path}")
        values[name] = base64.b64decode(text, validate=True)
        _require(len(values[name]) <= ATTRIBUTE_LIMIT, f"signature attribute too large: {path}")
    return values


def _checked_entry(path: str, item: dict) -> Entry:
    kind = item.get("type")
    if kind == "symlink":
        target = item.get("target")
        _require(
            isinstance(target, str)
            and 0 < len(target) <= PATH_LIMIT
            and "\0" not in target
            and not target.startswith("/"),
            f"bad link: {path}",
        )
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        _require(resolved != ".." and not resolved.startswith("../"), f"link leaves the app: {path}")
        return Entry("symlink", target=target)
    _require(kind in ("dir", "file") and _number(item.get("mode"), 0o777), f"bad entry: {path}")
    if kind == "dir":
        return Entry("dir", item["mode"])
    _require(_number(item.get("size"), FILE_LIMIT) and _hash(item.get("sha256")), f"bad file entry: {path}")
    attributes = _checked_attributes(path, item.get("xattrs", {}))
    return Entry("file", item["mode"], item["size"], item["sha256"], attributes=attributes)


def _packed_limit(size: int) -> int:
    """The most bytes a member holding a file of ``size`` bytes may take: zstd's overhead on data it cannot shrink."""
    return size + size // 128 + (64 << 10)


def _checked_member(path: str, item: dict, entry: Entry, members: dict[str, zipfile.ZipInfo]) -> Shipped:
    name, kind, base = item.get("member"), item.get("kind"), item.get("base_sha256", "")
    _require(
        entry.type == "file"
        and isinstance(name, str)
        and _MEMBER.fullmatch(name)
        and name in members
        and kind in ("whole", "patch")
        and (base == "" and kind == "whole" or _hash(base)),
        f"bad member: {path}",
    )
    info = members[name]
    _require(
        info.compress_type == zipfile.ZIP_STORED and info.file_size <= _packed_limit(entry.size),
        f"bad member size or compression: {path}",
    )
    return Shipped(name, kind, base)


def read_manifest(archive: zipfile.ZipFile) -> Manifest:
    """Read and check a delta's manifest against the limits and against the archive's members.

    Raises:
        DeltaError: Anything outside the format: an unsafe or repeated path (names differing only in case or
            Unicode form count as one), an entry below something that is not a listed folder, a link out of the
            app, a signature attribute not allowed, a size over its cap, a missing, shared or unlisted member.
    """
    infos = archive.infolist()
    members = {info.filename: info for info in infos}
    _require(len(infos) <= ENTRY_LIMIT + 1 and len(members) == len(infos), "too many or repeated members")
    _require(MANIFEST in members and members[MANIFEST].file_size <= MANIFEST_LIMIT, "no manifest, or too large")
    with archive.open(members[MANIFEST]) as stream:
        raw = stream.read(MANIFEST_LIMIT + 1)
    _require(len(raw) <= MANIFEST_LIMIT, "manifest too large")
    try:
        data = json.loads(raw.decode("utf-8"))
        _require(isinstance(data, dict) and data.get("format") == FORMAT, "unknown delta format")
        source, target, files = data.get("from"), data.get("to"), data.get("files")
        _require(isinstance(source, str) and isinstance(target, str), "no versions in the manifest")
        _require(isinstance(files, list) and len(files) <= ENTRY_LIMIT, "bad file list")
        manifest = Manifest(source, target, {}, {})
        seen: set[str] = set()
        used = {MANIFEST}
        total = attributes = 0
        for item in files:
            _require(isinstance(item, dict), "bad entry")
            path = _checked_path(item.get("path"))
            folded = unicodedata.normalize("NFD", path).casefold()
            _require(folded not in seen, f"repeated path: {path}")
            seen.add(folded)
            entry = manifest.entries[path] = _checked_entry(path, item)
            total += entry.size
            attributes += sum(len(value) for value in entry.attributes.values())
            _require(total <= TREE_LIMIT and attributes <= ATTRIBUTES_LIMIT, "the manifest's files are too large")
            if "member" in item:
                shipped = manifest.shipped[path] = _checked_member(path, item, entry, members)
                _require(shipped.member not in used, f"shared member: {path}")
                used.add(shipped.member)
    except (ValueError, RecursionError) as e:
        raise DeltaError(f"unreadable manifest: {e}") from e
    _require(used == members.keys(), "unlisted members")
    for path in manifest.entries:
        parent = posixpath.dirname(path)
        _require(
            not parent or parent in manifest.entries and manifest.entries[parent].type == "dir",
            f"entry outside the listed folders: {path}",
        )
    return manifest


# --- writing ---


def _prefix(base: bytes) -> Any:
    import zstandard

    return zstandard.ZstdCompressionDict(base, dict_type=zstandard.DICT_TYPE_RAWCONTENT)


def _compress(content: bytes, base: bytes | None = None) -> bytes:
    """Compress a file, as a patch against ``base`` when given."""
    import zstandard

    window = min(max(max(len(content), len(base or b"")).bit_length(), 10), WINDOW_LOG)
    if base:
        # The library digests a dictionary into its match tables and leaves it out of long-distance matching, so
        # the tables are sized to reach the whole base; the generator needs about 2 GB for a base of 128 MB.
        options = {"chain_log": window, "hash_log": max(window - 5, 17)}
    else:
        options = {"enable_ldm": True}
    parameters = zstandard.ZstdCompressionParameters.from_level(
        LEVEL, source_size=len(content), dict_size=len(base or b""), window_log=window, **options
    )
    dictionary = {"dict_data": _prefix(base)} if base else {}
    return zstandard.ZstdCompressor(compression_params=parameters, **dictionary).compress(content)


def _entry_json(path: str, entry: Entry) -> dict:
    item: dict[str, Any] = {"path": path, "type": entry.type}
    if entry.type == "symlink":
        return {**item, "target": entry.target}
    item["mode"] = entry.mode
    if entry.type == "file":
        item.update(size=entry.size, sha256=entry.sha256)
        if entry.attributes:
            item["xattrs"] = {n: base64.b64encode(v).decode("ascii") for n, v in sorted(entry.attributes.items())}
    return item


def write_delta(old: Path, new: Path, source: str, target: str, out: Path) -> dict[str, int]:
    """Write the delta that turns the app ``old`` into the app ``new``.

    The file is written beside ``out`` first and kept only when its manifest passes the client's checks.

    Args:
        old: The base build's ``.app``.
        new: The new build's ``.app``.
        source: The base build's version.
        target: The new build's version.
        out: The ``.delta`` file to write.

    Returns:
        How many files travel as ``patch`` and as ``whole`` members.

    Raises:
        DeltaError: The new app holds something a delta cannot carry.
        OSError: A file cannot be read or written.
    """
    extra = sorted(name for name in os.listdir(new) if name != "Contents")
    _require(not extra, f"the new app holds more than Contents: {extra}")
    before, after = scan(old / "Contents"), scan(new / "Contents")
    counts = {"patch": 0, "whole": 0}
    items = []
    partial = out.with_name(out.name + ".part")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as archive:
            for path, entry in sorted(after.items()):
                item = _entry_json(path, entry)
                items.append(item)
                base = before.get(path)
                if base is not None and base.type != "file":
                    base = None
                if entry.type != "file" or base is not None and base.sha256 == entry.sha256:
                    continue
                _require(entry.size <= FILE_LIMIT, f"file too large: {path}")
                content = (new / "Contents" / path).read_bytes()
                data, kind = _compress(content), "whole"
                if base is not None and 0 < base.size <= FILE_LIMIT:
                    patch = _compress(content, (old / "Contents" / path).read_bytes())
                    if len(patch) < len(data):
                        data, kind = patch, "patch"
                member = f"{counts['patch'] + counts['whole']}.zst"
                item.update(member=member, kind=kind)
                if base is not None:
                    item["base_sha256"] = base.sha256
                archive.writestr(member, data)
                counts[kind] += 1
            manifest = {"format": FORMAT, "from": source, "to": target, "files": items}
            archive.writestr(MANIFEST, json.dumps(manifest), compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(partial) as archive:
            read_manifest(archive)
        _require(partial.stat().st_size <= DELTA_LIMIT, "delta too large")
        os.replace(partial, out)
    finally:
        partial.unlink(missing_ok=True)
    return counts


# --- applying ---


def _sha256_below(contents: Path, path: str) -> str:
    """The SHA-256 of the file at ``path``, or "" when it is missing, no regular file or reached through a link."""
    current = contents
    parts = path.split("/")
    for index, part in enumerate(parts):
        current = current / part
        try:
            mode = current.lstat().st_mode
        except OSError:
            return ""
        if not (stat.S_ISREG(mode) if index == len(parts) - 1 else stat.S_ISDIR(mode)):
            return ""
    return _sha256(current)


def _check_base(contents: Path, manifest: Manifest) -> None:
    """Check every file the delta builds on: the kept ones, and the ones a member replaces or patches."""
    for path, entry in manifest.entries.items():
        shipped = manifest.shipped.get(path)
        expected = shipped.base if shipped else entry.sha256
        if expected:
            _require(_sha256_below(contents, path) == expected, f"base file differs: {path}")


def _prune(folder: Path, entries: dict[str, Entry], prefix: str = "") -> None:
    """Remove every link and whatever the manifest does not list as it is, and open the folders for writing."""
    folder.chmod(0o755)
    for name in os.listdir(folder):
        path = folder / name
        mode = path.lstat().st_mode
        entry = entries.get(prefix + name)
        kind = entry.type if entry else ""
        if stat.S_ISDIR(mode):
            if kind == "dir":
                _prune(path, entries, prefix + name + "/")
            else:
                discard(path)
        elif not (stat.S_ISREG(mode) and kind == "file"):
            path.unlink()


def _decompress(data: bytes, base: bytes | None, size: int, out: BinaryIO) -> str:
    """Decompress a member into exactly ``size`` bytes of ``out``, stopping as soon as it makes more.

    Returns:
        The SHA-256 of what was written.
    """
    import zstandard

    options = {"dict_data": _prefix(base)} if base else {}
    digest = hashlib.sha256()
    written = 0
    try:
        decompressor = zstandard.ZstdDecompressor(max_window_size=1 << WINDOW_LOG, **options)
        with decompressor.stream_reader(data) as reader:
            while written <= size:
                chunk = reader.read(min(CHUNK, size + 1 - written))
                if not chunk:
                    break
                written += len(chunk)
                digest.update(chunk)
                out.write(chunk)
    except zstandard.ZstdError as e:
        raise DeltaError(f"corrupt member: {e}") from e
    _require(written == size, "a member does not make the listed size")
    return digest.hexdigest()


def _write(archive: zipfile.ZipFile, contents: Path, manifest: Manifest) -> None:
    entries = sorted(manifest.entries.items())  # a folder sorts before what it holds
    for path, entry in entries:
        if entry.type == "dir":
            (contents / path).mkdir(exist_ok=True)
            (contents / path).chmod(0o755)
    for path, shipped in manifest.shipped.items():
        entry = manifest.entries[path]
        destination = contents / path
        with archive.open(shipped.member) as stream:
            data = stream.read(_packed_limit(entry.size) + 1)
        base = destination.read_bytes() if shipped.kind == "patch" else None
        handle, temporary = tempfile.mkstemp(prefix=".delta-", dir=destination.parent)
        with os.fdopen(handle, "wb") as stream:
            made = _decompress(data, base, entry.size, stream)
        _require(made == entry.sha256, f"wrong content: {path}")
        os.replace(temporary, destination)
    for path, entry in entries:
        if entry.type == "symlink":
            os.symlink(entry.target, contents / path)
        elif entry.type == "file":
            # attributes can only be written to a writable file
            (contents / path).chmod(entry.mode | stat.S_IRUSR | stat.S_IWUSR)
            set_signature_attributes(contents / path, entry.attributes)
            (contents / path).chmod(entry.mode)
    for path, entry in reversed(entries):
        if entry.type == "dir":
            (contents / path).chmod(entry.mode)


def _check_result(app: Path, manifest: Manifest) -> None:
    _require(os.listdir(app) == ["Contents"], "the staged app holds more than Contents")
    found = scan(app / "Contents")
    if found != manifest.entries:
        wrong = sorted(p for p in found.keys() | manifest.entries.keys() if found.get(p) != manifest.entries.get(p))
        raise DeltaError(f"the staged app differs from the manifest: {', '.join(wrong[:5])}")
    root = os.path.realpath(app / "Contents")
    for path, entry in manifest.entries.items():
        if entry.type == "symlink":
            # a chain of links can leave the app although each target on its own stays inside
            resolved = os.path.realpath(os.path.join(root, path))
            _require(resolved == root or resolved.startswith(root + os.sep), f"link leaves the app: {path}")


def apply_delta(delta: Path, app: Path, source: str, target: str) -> None:
    """Turn a staged copy of the app at version ``source`` into version ``target``, in place.

    Every file the delta builds on is checked before the first change, and the whole result afterwards. Never call
    it on an installed app: a failure leaves the copy half changed.

    Args:
        delta: The ``.delta`` file.
        app: The staged ``.app``, holding ``Contents`` only.
        source: The version the staged app is.
        target: The version it becomes.

    Raises:
        DeltaError: The delta is for other versions or breaks the format, the app is not its base, or the result
            differs from the manifest.
        OSError: A file cannot be read or written.
        zipfile.BadZipFile: The delta is no zip file.
    """
    contents = app / "Contents"
    _require(not contents.is_symlink() and contents.is_dir(), "the staged app has no Contents folder")
    _require(delta.stat().st_size <= DELTA_LIMIT, "delta too large")
    with zipfile.ZipFile(delta) as archive:
        manifest = read_manifest(archive)
        _require((manifest.source, manifest.target) == (source, target), "the delta is for other versions")
        _check_base(contents, manifest)
        _prune(contents, manifest.entries)
        _write(archive, contents, manifest)
    _check_result(app, manifest)
