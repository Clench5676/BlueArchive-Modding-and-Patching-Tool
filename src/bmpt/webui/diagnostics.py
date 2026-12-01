"""Local, bounded diagnostic reports. No upload and no game/library initialization."""

from __future__ import annotations

import getpass
import html
import json
import locale
import logging
import os
import platform
import re
import sys
import socket
import tempfile
import threading
import time
import traceback
import zipfile
from collections import Counter, deque
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ..host import steam_records, updater
from ..host.store_formats import RESOURCE_TYPES as LEGACY_RESOURCE_TYPES
from ..core import devmode, spans
from ..core.error_codes import code_of
from bmpt.engine import UI_LANGUAGES, i18n_manager
from . import native, system
from .session_log import redact

logger = logging.getLogger(__name__)
LOG_CAP = 512 * 1024
DATA_CAP = 256 * 1024
LOG_NAMES = ("webui.log", "webui.1.log", "webui.2.log")
CRASH_NAME = "last-backend-error.json"
# Log fields may contain unquoted names with spaces. Discard the full field through the extension. An apostrophe
# inside a word belongs to the name ("Sensei's mod.bundle"); one next to a non-word character is a quote.
_EXTENSIONS = r"bundle(?:\.backup)?|backup|skel|atlas|png|jpg|jpeg|webp|zip|glb|fbx|wav|ogg|mp3"
_ASSET_FIELD = re.compile(r"(?:[^\r\n\"'=,;<>]|(?<=\w)'(?=\w))+")
_ASSET_EXTENSION = re.compile(r"(?i)\.(" + _EXTENSIONS + r")(?![\w.])")
_ASSET_VALUE = re.compile(r"(?is)^.+?\.(" + _EXTENSIONS + r")$")
_HOME = re.compile(r"(?i)(?:[A-Z]:[/\\](?:Users|Documents and Settings)[/\\]|/(?:Users|home)/)[^/\\\r\n\"']+")
# The game's own names stay: official bundle file names, CAB ids and the App's chibi URLs (an alt key). They name
# game data, never the user, and a report without them cannot tell which game file a check refused. Official bundles
# end in _assets_all_<n> or _scenes_all_<n>, or are Unity's built-in shaders (<32 hex>_unitybuiltinshaders_<n>); an
# apostrophe occurs only inside a name (a raid scene, "netzach's"), so quotes around a name stay outside it. A match
# never starts right after an apostrophe inside a word: that keeps the search linear on long untrusted names.
_GAME_NAME = re.compile(
    r"(?i)(?<![\w.\-])(?<![\w.\-]')(?:(?:[a-z0-9_.\-]+(?:'[a-z0-9_.\-]+)*_(?:assets|scenes)_all_\d+"
    r"|[0-9a-f]{32}_unitybuiltinshaders_\d+)\.bundle(?:\.backup)?|cab-[0-9a-f]{32}(?:\.[a-z]+)?"
    r"|[a-z0-9_]+\.glb)(?![\w.\-])"
)
# A log record's own head (milliseconds, level, logger) is never part of an asset name.
_LOG_HEAD = re.compile(r"^\d{3} (?:DEBUG|INFO|WARNING|ERROR|CRITICAL) [\w.]+: ")
READ_TIMEOUT = 0.1
COLLECTION_TIMEOUT = 1.0
# The game file comparison starts first and gets longer than one read: a first Steam file list parse and the stats
# take about 0.2 s for the Global build's 26,000 bundles on a fast Mac.
GAME_FILES_TIMEOUT = 0.4
GAME_FILE_NAMES = 100


def private_text(text: str, secrets: set[str]) -> str:
    """Scrub personal data out of text for a report.

    Args:
        text: The text, such as a log excerpt; common log encodings of it are decoded first.
        secrets: Secret values to hide, as ``session_log.redact`` takes them.

    Returns:
        The text with the home folder as ``~``, user names as ``[user]``, host names as ``[host]``, credentials
        redacted and file names reduced to ``[asset].<extension>``. The game's own names (official bundles, CAB
        ids, chibi URLs) stay, as a report cannot tell which game file a check refused without them.
    """
    # Normalize common log encodings before scrubbing; the caller encodes only the sanitized result.
    for _ in range(3):
        decoded = html.unescape(unquote(text))
        decoded = re.sub(r"\\+u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), decoded)
        decoded = decoded.encode("utf-16", errors="surrogatepass").decode("utf-16", errors="replace")
        decoded = decoded.replace(r"\/", "/").replace("\\\\", "\\")
        if decoded == text:
            break
        text = decoded
    home = str(Path.home())
    for value in {home, home.replace("\\", "/"), home.replace(" ", "+")}:
        text = text.replace(value, "~")
    text = _HOME.sub("~", text)
    for name in {getpass.getuser(), Path.home().name, os.environ.get("USERNAME", "")} - {"", "root"}:
        for value in {name, name.replace(" ", "+")}:
            text = re.sub(r"(?<![\w])" + re.escape(value) + r"(?![\w])", "[user]", text, flags=re.I)
    for name in {socket.gethostname(), platform.node(), os.environ.get("COMPUTERNAME", "")} - {""}:
        text = re.sub(re.escape(name), "[host]", text, flags=re.I)
    kept: list[str] = []

    def keep(match):
        kept.append(match[0])
        return f"\0{len(kept) - 1}\0"

    text = _GAME_NAME.sub(keep, text)

    def asset_field(match):
        field = match[0]
        head = _LOG_HEAD.match(field)
        head = head[0] if head else ""
        rest = field[len(head) :]
        matches = list(_ASSET_EXTENSION.finditer(rest))
        if not matches:
            return field
        return head + " ".join("[asset]." + m[1] for m in matches) + rest[matches[-1].end() :]

    text = _ASSET_FIELD.sub(asset_field, text)
    text = redact(text, secrets)
    return re.sub("\0(\\d+)\0", lambda m: kept[int(m[1])], text)


def clean(value: Any, secrets: set[str], depth: int = 0, *, filename: bool = False) -> Any:
    """Make any value safe to put into a report.

    Args:
        value: The value; dicts, lists and strings are cleaned recursively, anything else becomes its ``str``.
        secrets: Secret values to hide, as ``session_log.redact`` takes them.
        depth: How deep ``value`` sits; callers leave it at 0. Beyond 8 levels the value becomes ``[truncated]``.
        filename: Whether the strings in ``value`` are file names, which are reduced to ``[asset].<extension>``;
            set for the values under keys such as ``file`` and ``paths``.

    Returns:
        A JSON-ready copy: at most 100 keys per dict and the last 40 items per list, values under credential-like
        keys redacted, and strings scrubbed by ``private_text`` and cut to their last 8000 characters.
    """
    if depth > 8:
        return "[truncated]"
    if isinstance(value, dict):
        return {
            str(k): (
                "[redacted]"
                if re.search(r"token|secret|password|passwd|api.?key|authorization|cookie", str(k), re.I)
                else clean(
                    v,
                    secrets,
                    depth + 1,
                    filename=str(k).lower() in {"file", "files", "filename", "filenames", "path", "paths"},
                )
            )
            for k, v in list(value.items())[:100]
        }
    if isinstance(value, (list, tuple, deque)):
        return [clean(v, secrets, depth + 1, filename=filename) for v in list(value)[-40:]]
    if isinstance(value, str):
        # Redact before truncation so a clipped credential cannot survive.
        names = [part.strip() for part in value.split(",")]
        if names and all(_GAME_NAME.fullmatch(re.split(r"[/\\]", name)[-1]) for name in names):
            return ", ".join(re.split(r"[/\\]", name)[-1] for name in names)
        asset = _ASSET_VALUE.fullmatch(value.strip())
        if filename or (asset and "\n" not in value):
            extension = re.search(r"\.[a-zA-Z0-9]{1,16}$", value.strip())
            return "[asset]" + ("." + asset[1] if asset else extension[0] if extension else "")
        return private_text(value, secrets)[-8000:]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return clean(str(value), secrets, depth + 1, filename=filename)


def differing_game_files(folder: Path, official: dict[str, steam_records.OfficialFile]) -> dict:
    """Find the bundles of an install that differ from Steam's file list by name or size.

    The comparison uses stat alone, with no hashing. The names from Steam's list are the game's own; of the bundles
    it does not list, only names in the game's own form are given.

    Args:
        folder: The install's folder.
        official: Steam's file list for it: bundle name mapped to the official file, which has a ``size``.

    Returns:
        ``listed`` and ``present`` (how many bundles), and ``sizeChanged``, ``missing`` and ``notListed``, each
        a ``count`` with at most ``GAME_FILE_NAMES`` sorted ``names``.
    """
    present: dict[str, int] = {}
    for prefix in steam_records.BUNDLE_FOLDERS:
        resource = Path(folder) / prefix
        devmode.check_read(resource)
        try:
            with os.scandir(resource) as entries:
                for entry in entries:
                    if not entry.name.lower().endswith(".bundle"):
                        continue
                    try:
                        if entry.is_file():
                            present[entry.name] = entry.stat().st_size
                    except OSError:
                        continue
        except FileNotFoundError:
            continue

    def group(names: list[str]) -> dict:
        return {"count": len(names), "names": sorted(names)[:GAME_FILE_NAMES]}

    unlisted = [name for name in present if name not in official]
    return {
        "listed": len(official),
        "present": len(present),
        "sizeChanged": group(
            [name for name, entry in official.items() if name in present and present[name] != entry.size]
        ),
        "missing": group([name for name in official if name not in present]),
        "notListed": {**group([name for name in unlisted if _GAME_NAME.fullmatch(name)]), "count": len(unlisted)},
    }


def configured_language(data_dir: Path) -> str:
    """Read only the UI language from config.toml, before startup loads settings or detects a game.

    Args:
        data_dir: The data directory that holds config.toml.

    Returns:
        The saved language; the running UI language when the file has none or cannot be read.
    """
    from bmpt.core import toml_text

    try:
        with (data_dir / "config.toml").open("r", encoding="utf-8") as stream:
            value = toml_text.loads(stream.read(DATA_CAP)).get("AppSettings", {}).get("language")
        if value in UI_LANGUAGES:
            return value
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return i18n_manager.lang


def with_ref(error: dict) -> dict:
    """Give an error the display reference of its code.

    Args:
        error: The error as the page and the logs carry it (``code``, ``ref``, ``params``).

    Returns:
        The error with its own ``ref``, or the one recorded locally for its code; unchanged when there is none.
    """
    if ref := error.get("ref") or code_of(error.get("code")):
        return {**error, "ref": ref}
    return error


def import_row(entry: dict, secrets: set[str]) -> dict:
    """Summarize one batch-import row as the logs and reports show it, redacted.

    Args:
        entry: The row of the import list: its state, error, source and target, files and how each found its
            official parts.
        secrets: Secret values to hide, as ``session_log.redact`` takes them.

    Returns:
        The row's identity, ``state``, ``code``, ``ref`` and ``params`` of its refusal, the files with their
        resource types, the ``conversionRoute`` between source and target, and the rest of what the check read.
    """
    from bmpt.engine import parse_filename

    detail = entry.get("error") if isinstance(entry.get("error"), dict) else {}
    source = entry.get("source") if isinstance(entry.get("source"), dict) else {}
    target = entry.get("target") if isinstance(entry.get("target"), dict) else {}
    files = entry.get("files") if isinstance(entry.get("files"), list) else []
    route = " -> ".join(f"{side.get('server') or '?'}/{side.get('platform') or '?'}" for side in (source, target))
    return clean(
        with_ref(
            {
                "id": entry.get("id"),
                "kind": next(
                    (old for old, current in LEGACY_RESOURCE_TYPES.items() if current == entry.get("resource_type")),
                    None,
                ),
                "state": entry.get("state"),
                "reason": entry.get("reason"),
                "code": detail.get("code")
                or entry.get("reason")
                or ("mod_parts_missing" if entry.get("state") == "incomplete" else None),
                "ref": detail.get("ref"),
                "params": detail.get("params") or entry.get("params", {}),
                "files": [
                    {
                        "filename": file.get("path"),
                        "part": parse_filename(
                            str(file.get("path", "")).replace("\\", "/").rsplit("/", 1)[-1]
                        ).res_type,
                    }
                    for file in files
                    if isinstance(file, dict)
                ],
                "source": source,
                "target": target,
                "conversionRoute": route,
                "selected": entry.get("selected"),
                "libraryId": entry.get("libraryId"),
                # what the check read of the files (build target, Unity, own CABs) and the CABs nothing held
                "bundles": entry.get("bundles"),
                "missing": entry.get("missing"),
                # how each file found its official parts, every guessed source tried, and whether the import
                # preview composed the row: a refused row that previewed disagrees with the preview's rule
                "resolution": entry.get("resolution"),
                "attempts": [
                    with_ref(attempt) if isinstance(attempt, dict) else attempt for attempt in entry["attempts"]
                ]
                if isinstance(entry.get("attempts"), list)
                else None,
                "previewed": entry.get("previewed"),
            }
        ),
        secrets,
    )


def import_snapshot(value: Any, secrets: set[str]) -> dict | None:
    """Summarize the batch import's list for a report, within half of ``DATA_CAP``.

    Args:
        value: The import's diagnostic snapshot: ``phase``, ``revision`` and ``rows``.
        secrets: Secret values to hide, as ``session_log.redact`` takes them.

    Returns:
        ``phase``, ``revision``, the ``total`` number of rows, the number ``omitted`` for the size limit and the
        summarized ``rows``; None when ``value`` is not a snapshot.
    """
    if not isinstance(value, dict) or not isinstance(value.get("rows"), list):
        return None
    rows, size = [], 0
    for entry in value["rows"]:
        if not isinstance(entry, dict):
            continue
        row = import_row(entry, secrets)
        size += len(json.dumps(row, ensure_ascii=False, indent=2).encode("utf-8")) + 256
        if size > DATA_CAP // 2:
            break
        rows.append(row)
    return {
        "phase": clean(value.get("phase"), secrets),
        "revision": clean(value.get("revision"), secrets),
        "total": len(value["rows"]),
        "omitted": len(value["rows"]) - len(rows),
        "rows": rows,
    }


def environment(safe_mode: bool = False, language: str | None = None) -> dict:
    """Describe the App and the system it runs on, for the log header.

    Args:
        safe_mode: Whether the App runs in safe mode.
        language: The UI language; None uses the running one.

    Returns:
        ``app`` (version and build), ``os``, ``locale``, ``language``, ``webview`` and ``safeMode``.
    """
    return {
        "app": {"version": updater.current_version(), "build": "compiled" if updater.is_compiled() else "source"},
        "os": {"name": platform.system(), "version": platform.version(), "arch": platform.machine()},
        "locale": locale.getlocale()[0],
        "language": language or i18n_manager.lang,
        "webview": native.engine_info(),
        "safeMode": safe_mode,
    }


def log_tail(path: Path, secrets: set[str]) -> str | None:
    """Read the end of a log file, scrubbed, within ``LOG_CAP`` bytes.

    Args:
        path: The log file.
        secrets: Secret values to hide, as ``session_log.redact`` takes them.

    Returns:
        The text, led by a note when earlier content was cut; None when the file cannot be read.
    """
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            start = max(0, stream.tell() - LOG_CAP)
            stream.seek(start)
            data = stream.read(LOG_CAP)
        if start:
            data = data.partition(b"\n")[2]
        text = private_text(data.decode("utf-8", errors="replace"), secrets)
        bounded = text.encode("utf-8")
        if len(bounded) > LOG_CAP:
            text = bounded[-LOG_CAP:].decode("utf-8", errors="ignore")
            start = 1
        return ("[Earlier log content truncated]\n" if start else "") + text
    except OSError:
        return None


class Reports:
    """Collect what a diagnostic report needs, and write it as a ZIP archive on this computer.

    The page's errors and context, the last failed job, the environment and the logs go into the report, all
    scrubbed of personal data. A report is bounded in time (each read has a timeout) and in size, and is never
    uploaded.
    """

    def __init__(self, data_dir: Path, *, services: Any = None, safe_mode: bool = False):
        """Create the collector.

        Args:
            data_dir: The data directory: the logs are read from it and automatic reports and the last backend
                error are written to it.
            services: The Services to read the library, switch state, settings and timings from; None before
                they exist.
            safe_mode: Whether the App runs in safe mode, which the report states.
        """
        self.data_dir, self.services, self.safe_mode = Path(data_dir), services, safe_mode
        self.secrets: set[str] = set()
        self.frontend: dict = {}
        self.imports: dict | None = None
        self.errors: deque = deque(maxlen=20)
        self.last_job: dict | None = None
        self.game: dict = {"found": None, "server": None, "platform": None, "resourceVersion": None}
        self._seen: dict[str, float] = {}
        self._times: deque = deque()
        self._lock = threading.RLock()
        self._writing = threading.Lock()
        self._crash_at = -float("inf")
        self.log_path = self.data_dir / "webui.log"
        self._backend_error = None
        self._reads: dict = {}
        self._reads_lock = threading.Lock()
        self._steam_files = steam_records.OfficialFiles()  # without the services' shared one

    def frontend_event(self, event: dict | None = None, context: dict | None = None) -> bool:
        """Take an error and the state of the page.

        Args:
            event: The page's error (``message``, ``stack``, ``page``, ``phase``, ``kind``, ``source``, ``code``,
                ``ref``, ``params``); None only updates the context.
            context: The page's state (``page``, ``phase``, ``language``, ``userAgent``, ``screen``, ``webgl``,
                ``timings``) and the import list as ``batchImport``.

        Returns:
            Whether the error was recorded and logged. False when there is no error to record, for a repeat of an
            error seen in the last minute, beyond ten errors in a minute, or when the lock was busy.
        """
        now = time.monotonic()
        if not self._lock.acquire(timeout=READ_TIMEOUT):
            return False
        try:
            if isinstance(context, dict):
                self.frontend = clean(
                    {
                        k: context[k]
                        for k in ("page", "phase", "language", "userAgent", "screen", "webgl", "timings")
                        if k in context
                    },
                    self.secrets,
                )
                if "batchImport" in context:
                    self.imports = import_snapshot(context["batchImport"], self.secrets)
            if not isinstance(event, dict):
                return False
            item = clean(
                with_ref(
                    {
                        k: event[k]
                        for k in ("message", "stack", "page", "phase", "kind", "source", "code", "ref", "params")
                        if k in event
                    }
                ),
                self.secrets,
            )
            key = json.dumps(item, sort_keys=True)
            self._seen = {k: t for k, t in self._seen.items() if now - t < 60}
            while self._times and now - self._times[0] >= 60:
                self._times.popleft()
            if key in self._seen or len(self._times) >= 10:
                return False
            self._seen[key] = now
            self._times.append(now)
            self.errors.append({"at": datetime.now().astimezone().isoformat(timespec="seconds"), **item})
        finally:
            self._lock.release()
        logger.error("Frontend %s", json.dumps(item, ensure_ascii=False))
        return True

    def job_finished(self, job: Any) -> None:
        """Keep a failed job for the report and log it; jobs that did not fail are ignored.

        Args:
            job: The finished ``Job``.
        """
        if job.state == "failed":
            self.last_job = clean(with_ref({"kind": job.kind, **(job.error or {})}), self.secrets)
            logger.error("Failed job %s", json.dumps(self.last_job, ensure_ascii=False))

    def library_counts(self) -> dict | None:
        """Count the library's mods per kind from its state file, without taking the library lock.

        Returns:
            Counts by resource type in the report's original format. None when state is unavailable.
        """
        s = self.services
        if s is None:
            return None
        # Read persisted metadata only; taking the library lock could hang a report during failed work.
        try:
            committed = getattr(s, "committed", None)
            if committed is not None:
                folder = committed.library_epoch
            elif hasattr(s.state, "diagnostic_state"):
                cached = s.state.diagnostic_state()
                if cached is None:
                    return None
                folder = Path(cached["libraryDir"]) if cached["libraryDir"] else self.data_dir / "library"
            else:
                folder = s.library_dir()
            path = folder / "state.json"
            devmode.check_read(path)
            with path.open("rb") as stream:
                raw = stream.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                return None
            data = json.loads(raw)
            mods = data.get("mods", {})
            items = mods.values() if isinstance(mods, dict) else mods
            counts = Counter(
                m.get("resource_type", LEGACY_RESOURCE_TYPES.get(m.get("kind", "other")))
                for m in items
                if isinstance(m, dict)
            )
            return {old: counts[current] for old, current in LEGACY_RESOURCE_TYPES.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _start(self, key: str, read) -> dict | None:
        """The running read of a field, started when none is; None while another thread holds the read table."""
        if not self._reads_lock.acquire(blocking=False):
            return None
        try:
            task = self._reads.get(key)
            if task is None:
                task = {"done": threading.Event(), "value": None}
                self._reads[key] = task

                def run():
                    try:
                        task["value"] = read()
                    except Exception:
                        pass
                    finally:
                        task["done"].set()

                threading.Thread(target=run, name="bamt-report-" + key, daemon=True).start()
        finally:
            self._reads_lock.release()
        return task

    def optional(self, key: str, read, deadline: float, timeout: float = READ_TIMEOUT):
        """Read one field of the report within a time limit, OS calls included.

        The read runs on a daemon thread, and at most one thread per field can stay stuck.

        Args:
            key: The field's name.
            read: Called without arguments to read the field.
            deadline: The monotonic time by which the whole report is due.
            timeout: The longest wait for this read, in seconds.

        Returns:
            The value; None when the time ran out or the read failed.
        """
        remaining = min(timeout, deadline - time.monotonic())
        if remaining <= 0:
            return None
        task = self._start(key, read)
        if task is None or not task["done"].wait(remaining):
            return None
        with self._reads_lock:
            self._reads.pop(key, None)
        return task["value"]

    def scan_consent(self) -> bool:
        """The Check Game Files consent, from the in-memory cache (never the state file's lock)."""
        s = self.services
        if hasattr(s.state, "diagnostic_state"):
            return ((s.state.diagnostic_state() or {}).get("consent") or {}).get("scan") is True
        return s.scan_allowed() is True

    def game_files(self) -> list | None:
        """Compare each known install with Steam's file list, only with the Check Game Files consent.

        The library lock is never taken: the installs come from the switch's snapshot, Steam's list from the cache
        the library shares.

        Returns:
            Per install with a file list: ``install``, ``server`` and what ``differing_game_files`` finds. None
            without consent, services or a switch snapshot.
        """
        s = self.services
        if s is None or not self.scan_consent():
            return None
        status = s.snapshot.status()
        if status is None:
            return None
        files = getattr(s, "steam_files", None) or self._steam_files
        out = []
        for item in status.get("installs") or []:
            folder = Path(item["folder"])
            official = files.bundles(folder)
            if official:
                out.append(
                    {"install": item.get("id"), "server": item.get("server"), **differing_game_files(folder, official)}
                )
        return out

    def _local_snapshot(self) -> dict:
        if not self._lock.acquire(timeout=READ_TIMEOUT):
            return {}
        try:
            return {
                "game": dict(self.game),
                "frontend": dict(self.frontend),
                "frontendErrors": list(self.errors),
                "lastFailedJob": self.last_job,
            }
        finally:
            self._lock.release()

    def _previous_error(self):
        if self._backend_error is not None:
            return self._backend_error
        with (self.data_dir / CRASH_NAME).open("rb") as stream:
            return json.loads(stream.read(DATA_CAP))

    def import_list(self) -> dict | None:
        """Return the batch import's list for the report: the page's last one, else the service's own.

        Returns:
            What ``import_snapshot`` makes of it; None without a batch import service.
        """
        with self._lock:
            if self.imports is not None:
                return self.imports
        batch = getattr(self.services, "batch_import", None)
        return import_snapshot(batch.diagnostic_snapshot(), self.secrets) if batch else None

    def language(self) -> str:
        """Return the language of the report: the page's, else the settings', else the one in config.toml."""
        with self._lock:
            language = self.frontend.get("language")
        if language in UI_LANGUAGES:
            return language
        settings = getattr(self.services, "settings", None)
        if settings:
            language = settings.get("language")
            if language in UI_LANGUAGES:
                return language
        return configured_language(self.data_dir)

    def snapshot(self, deadline: float | None = None) -> dict:
        """Collect the data of a report.

        Each field is read within a time limit and the whole is scrubbed of personal data; what could not be read
        in time is None.

        Args:
            deadline: The monotonic time by which collection must end; None allows ``COLLECTION_TIMEOUT`` seconds.

        Returns:
            The report's fields: ``created``, ``privacy``, ``safeMode``, ``os``, ``locale``, ``language``,
            ``webview``, the page's state and errors, ``lastFailedJob``, ``libraryCounts``, ``consent``,
            ``timings``, ``running``, ``previousBackendError``, ``app``, ``batchImport`` and ``gameFiles``.
        """
        deadline = deadline if deadline is not None else time.monotonic() + COLLECTION_TIMEOUT
        read = lambda key, fn: self.optional(key, fn, deadline)
        s = self.services
        self._start("gameFiles", self.game_files)  # Steam's file list and the stats run while the rest is read
        # Build identity is trusted metadata, separate from payload redaction and filenames.
        app = {
            "version": read("version", updater.current_version) or "unknown",
            "build": "compiled" if updater.is_compiled() else "source",
        }
        data = {
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "privacy": (
                "Redacted: home paths, user names, hostnames, credentials and file names other than the game's own. "
                "Local only; no upload."
            ),
            "safeMode": self.safe_mode,
            "os": read(
                "os", lambda: {"name": platform.system(), "version": platform.version(), "arch": platform.machine()}
            ),
            "locale": read("locale", lambda: locale.getlocale()[0]),
            "language": read("language", self.language),
            "webview": read("webview", native.engine_info),
            **dict.fromkeys(("game", "frontend", "frontendErrors", "lastFailedJob")),
            **(read("local", self._local_snapshot) or {}),
            "libraryCounts": read("library", self.library_counts),
            "consent": read(
                "consent",
                lambda: (
                    (s.state.diagnostic_state() or {}).get("consent")
                    if hasattr(s.state, "diagnostic_state")
                    else {"uiAssets": s.state.consent, "spine": s.state.spine_consent}
                ),
            )
            if s
            else None,
            "timings": read("timings", lambda: s.timings.snapshot()) if s else None,
            # what was still running when the report was taken: a timed-out request has no timing yet
            "running": read("running", spans.active),
            "previousBackendError": read("previous", self._previous_error),
        }
        sanitized = read("redaction", lambda: clean(data, self.secrets))
        return {
            **(sanitized if sanitized is not None else dict.fromkeys(data)),
            "app": app,
            "batchImport": read("batchImport", self.import_list),
            # Names are the game's own or left out (differing_game_files); no paths, so no redaction pass.
            "gameFiles": self.optional("gameFiles", self.game_files, deadline, GAME_FILES_TIMEOUT),
        }

    def generate(self, *, automatic: bool = False, trigger: dict | None = None) -> dict:
        """Write a report as a ZIP archive with a text and a JSON report and the logs.

        The archive goes to the first folder that takes it: for a report the user asked for, the Desktop and
        Downloads folders, then the data directory, then the temporary folder; for an automatic one the data
        directory comes first. A report the user asked for is also copied (its summary) and shown in the file
        manager.

        Args:
            automatic: The report is written after a backend exception, so nothing is copied or shown.
            trigger: The error that led to the report (``kind``, ``code``, ``ref``, ``params``, ``message``).

        Returns:
            ``path`` of the archive, its ``summary`` text, and whether the summary was ``copied`` and the archive
            ``revealed``.

        Raises:
            OSError: Another report is being written, or no folder can take the archive.
        """
        if not self._writing.acquire(timeout=COLLECTION_TIMEOUT):
            raise OSError("Report already in progress")
        try:
            deadline = time.monotonic() + COLLECTION_TIMEOUT
            data = self.snapshot(deadline)
            if isinstance(trigger, dict):
                data["triggeringError"] = self.optional(
                    "trigger",
                    lambda: clean(
                        with_ref({k: trigger[k] for k in ("kind", "code", "ref", "params", "message") if k in trigger}),
                        self.secrets,
                    ),
                    deadline,
                )
            folders = self.optional("folders", native.report_folders, deadline) or []
            logs = {
                name: self.optional(
                    name,
                    lambda name=name: log_tail(
                        self.log_path if name == "webui.log" else self.data_dir / name, self.secrets
                    ),
                    deadline,
                )
                for name in LOG_NAMES
            }
            last = data["lastFailedJob"] or {}
            phase = (data["frontend"] or {}).get("phase", "startup")
            latest = data["frontendErrors"][-1] if data["frontendErrors"] else {}
            reason = " ".join(
                str(
                    (data.get("triggeringError") or {}).get("code")
                    or last.get("code")
                    or latest.get("code")
                    or latest.get("message")
                    or phase
                ).split()
            )[:160]
            os_info = data["os"] or {}
            summary = (
                f"BAMT {data['app']['version']} | {os_info.get('name')} {os_info.get('arch')} | {data['language']}\n"
                f"{reason} | Safe mode: {self.safe_mode}\n"
            )
            data = {"summary": summary, **data}
            encoded = json.dumps(data, ensure_ascii=False, indent=2)
            # A malicious error payload must not inflate the archive. Keep the latest bounded fields.
            for field in (
                "previousBackendError",
                "frontendErrors",
                "lastFailedJob",
                "frontend",
                "timings",
                "running",
                "triggeringError",
                "batchImport",
                "gameFiles",
            ):
                if len(encoded.encode("utf-8")) <= DATA_CAP:
                    break
                data[field] = "[Truncated]"
                encoded = json.dumps(data, ensure_ascii=False, indent=2)
            report = (
                summary
                + "\n"
                + "\n\n".join(
                    f"[{key}]\n{json.dumps(value, ensure_ascii=False, indent=2)}"
                    for key, value in data.items()
                    if key != "summary"
                )
            )
            version = re.sub(r"[^A-Za-z0-9.+-]", "_", str(data["app"]["version"]))
            stem = f"BAMT-report-{version}-{datetime.now():%Y%m%d-%H%M}" + ("-auto" if automatic else "")
            folders = [self.data_dir, *folders] if automatic else [*folders, self.data_dir]
            folders.append(Path(tempfile.gettempdir()))
            error = None
            for folder in dict.fromkeys(folders):
                path, created = None, False
                try:
                    if folder == self.data_dir:
                        folder.mkdir(parents=True, exist_ok=True)
                    if not folder.is_dir():
                        continue
                    for number in range(1000):
                        path = folder / f"{stem}{'-' + str(number) if number else ''}.zip"
                        try:
                            stream = path.open("xb")
                            created = True
                            break
                        except FileExistsError:
                            continue
                    else:
                        raise OSError("Report names exhausted")
                    with stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
                        archive.writestr("report.txt", report)
                        archive.writestr("report.json", encoded)
                        for name in LOG_NAMES:
                            archive.writestr(name, logs[name] if logs[name] is not None else "null\n")
                    break
                except OSError as exc:
                    error = exc
                    if created:
                        try:
                            path.unlink(missing_ok=True)
                        except OSError:
                            pass
            else:
                raise OSError("No writable report folder") from error
            result = {"path": str(path), "summary": summary, "copied": False, "revealed": False}
            if not automatic:
                for action, fn, value in (("copied", native.copy_text, summary), ("revealed", system.reveal, path)):
                    try:
                        fn(value)
                        result[action] = True
                    except Exception:
                        logger.warning("Report %s unavailable", action, exc_info=True)
            return result
        finally:
            self._writing.release()

    def backend_exception(self, exc_type: type, exc: BaseException, tb: Any) -> None:
        """Record an unexpected backend exception and write an automatic report for it.

        The snapshot is kept in memory and in ``last-backend-error.json``, which the next report includes. At most
        one automatic report is written per minute, and only the newest three are kept.

        Args:
            exc_type: The exception's type.
            exc: The exception.
            tb: Its traceback.
        """
        # One automatic report per minute. Keep one snapshot for the next user report, without recursive archives.
        now = time.monotonic()
        if not self._lock.acquire(timeout=READ_TIMEOUT):
            return
        try:
            if now - self._crash_at < 60:
                return
            self._crash_at = now
        finally:
            self._lock.release()
        try:
            data = self.snapshot()
            data.pop("previousBackendError", None)
            data["error"] = private_text("".join(traceback.format_exception(exc_type, exc, tb)), self.secrets)[-32000:]
            encoded = json.dumps(data, ensure_ascii=False)
            for field in (
                "frontendErrors",
                "frontend",
                "lastFailedJob",
                "timings",
                "running",
                "batchImport",
                "gameFiles",
            ):
                if len(encoded.encode("utf-8")) <= DATA_CAP:
                    break
                data[field] = "[Truncated]"
                encoded = json.dumps(data, ensure_ascii=False)
            self._backend_error = data
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                (self.data_dir / CRASH_NAME).write_text(encoded, encoding="utf-8")
            except OSError:
                logger.warning("Backend snapshot kept in memory")
            self.generate(automatic=True)
            reports = sorted(
                (
                    p
                    for p in self.data_dir.glob("BAMT-report-*.zip")
                    if re.search(r"-\d{8}-\d{4}-auto(?:-\d+)?\.zip$", p.name)
                ),
                key=lambda p: p.stat().st_mtime,
            )
            for path in reports[:-3]:
                path.unlink()
        except Exception:
            logger.warning("Automatic report unavailable", exc_info=True)


def install_exception_hooks(reports: Reports):
    """Send uncaught exceptions, in any thread, to ``Reports.backend_exception``, then to the previous hooks.

    Args:
        reports: The report collector.

    Returns:
        A function that puts the previous hooks back.
    """
    previous, previous_thread = sys.excepthook, threading.excepthook

    def exception(kind, value, tb):
        reports.backend_exception(kind, value, tb)
        previous(kind, value, tb)

    def thread_exception(args):
        reports.backend_exception(args.exc_type, args.exc_value, args.exc_traceback)
        previous_thread(args)

    sys.excepthook, threading.excepthook = exception, thread_exception

    def restore():
        sys.excepthook, threading.excepthook = previous, previous_thread

    return restore
