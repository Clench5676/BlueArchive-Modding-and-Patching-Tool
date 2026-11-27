"""The scan consent, the scan and the jobs of the web UI's services, a mixin of ``Services``."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..core import preview_gate
from ..core.errors import ServiceError
from ..library import toggle_timing
from bmpt.engine import parse_filename
from .jobs import MAINTENANCE, START, USER, Handover
from .thumbnail_defaults import KIND as DEFAULTS_KIND


logger = logging.getLogger("bmpt.webui.services")  # the services log under one name


PRUNE_WAIT = 120.0  # seconds the start scan waits for the library.prune job submitted with the library
PROGRESS_PUBLISH = 0.25  # seconds between two mods.state events while a toggle reports its progress
SCAN_WRITER_POLL = 0.2  # seconds between two looks of a waiting scan at the writer jobs (_scan)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _changed_of(result: Any) -> dict[str, list[str]]:
    """Return the cores and resource types a job changed for the library.changed event."""
    from ..library.judge import core_of, resource_type_of_file, sorted_resource_types

    if hasattr(result, "duplicates") or (
        isinstance(result, list) and any(isinstance(m, dict) and "target" in m for m in result)
    ):
        switched = [
            *getattr(result, "applied", []),
            *getattr(result, "configured", []),
            *getattr(result, "installed", []),
        ]
        return {
            "cores": sorted({m.core for m in switched}),
            "resource_types": sorted_resource_types({m.resource_type for m in switched}),
            "mods": True,
        }
    cores, resource_types = getattr(result, "cores", None), getattr(result, "resource_types", None)
    if cores is not None and resource_types is not None:
        return {
            "cores": sorted(cores),
            "resource_types": sorted_resource_types(resource_types),
            **(
                {"mods": True}
                if getattr(result, "mods_changed", False)
                or any(item.get("kept_current") for item in getattr(result, "done", []))
                else {}
            ),
        }
    files = getattr(result, "files", None)
    if isinstance(files, list):
        names = [core_of(Path(f).name) for f in files if isinstance(f, (str, Path))]
        cores = sorted({c for c in names if c})
        resource_types = sorted_resource_types(
            {
                resource_type_of_file(Path(f).name)
                or ("portrait" if parse_filename(Path(f).name).core.endswith("_spr") else "memorialLobby")
                for f in files
                if isinstance(f, (str, Path))
            }
        )
        return {
            "cores": cores,
            "resource_types": resource_types,
            **({"mods": True} if getattr(result, "kept_current", False) else {}),
        }
    mod = getattr(result, "mod", None)
    if mod is not None and getattr(mod, "core", None):
        return {
            "cores": [mod.core],
            "resource_types": [mod.resource_type],
            **({"mods": True} if hasattr(result, "report") else {}),
        }
    return {"cores": [], "resource_types": []}


class _Steps:
    """The step boundary of a resumable start-up job: a yield to the shown page's previews, then whether to stop.

    ``check`` is the ``cancel`` its library work asks between entries; ``end`` raises ``Handover`` once it said
    stop, after that work returned.
    """

    def __init__(self, step_out: Callable[[], bool]):
        self._step_out = step_out
        self.asked = False

    def check(self) -> bool:
        preview_gate.step(self._step_out)
        if self._step_out():
            self.asked = True
        return self.asked

    def end(self) -> None:
        if self.asked:
            raise Handover


class _Count:
    """One count over a start-up job's phases and its runs after a handover, as Tasks shows it.

    Each phase reports its items from 1 of its own total; a job run again after a handover counts what is left
    from 1. Wrapped, the job counts on from the items already shown, and its total is those items plus the phase's
    own and an estimate of the phases still to come, so the count never jumps back. ``phase`` starts the next
    phase, or the first of a run again; the wrapper is made once per job, outside its run.
    """

    def __init__(self, progress: Callable[..., Any] | None = None):
        self.progress = progress
        self.base = 0  # the items of the phases (and runs) before this one
        self.shown = 0  # the last item shown
        self.later = 0  # the estimate of the items of the phases after this one

    def phase(self, progress: Callable[..., Any], later: int = 0) -> Callable[..., Any]:
        """Start a phase: its items count on after those already shown.

        Args:
            progress: The job's progress callback of this run.
            later: How many items the phases after this one are expected to have.

        Returns:
            The progress callback the phase reports to.
        """
        self.progress, self.base, self.later = progress, self.shown, max(0, int(later))
        return self.report

    def report(self, current: int | dict[str, Any], total: int | None = None, label: str = "") -> None:
        """Pass a phase's report on, its item and total counted over the whole job."""
        if self.progress is None:
            return
        if isinstance(current, dict):
            if not isinstance(current.get("current"), int):
                self.progress(current, total, label)
                return
            at = self.base + current["current"]
            self.shown = max(self.shown, at)
            whole = self.base + int(current.get("total") or 0) + self.later
            self.progress({**current, "current": at, "total": max(whole, at)}, total, label)
            return
        at = self.base + int(current)
        self.shown = max(self.shown, at)
        self.progress(at, max(at, self.base + int(total or 0) + self.later), label)


def _touched(result: Any) -> tuple[set[tuple[str, str]], set[str]]:
    """Collect the entries a job's result names as switched, adopted or dropped.

    Returns:
        The entries as (install, core), and the cores of the mods an adoption added.
    """
    keys: set[tuple[str, str]] = set()
    for name in ("done", "adopted", "dropped"):
        for item in getattr(result, name, None) or []:
            if isinstance(item, dict) and isinstance(item.get("install"), str) and isinstance(item.get("core"), str):
                keys.add((item["install"], item["core"]))
    cores = {m.core for m in getattr(result, "added", None) or [] if getattr(m, "core", "")}
    return keys, cores


class JobsMixin:
    """The scan consent, the scan and the jobs of ``Services``."""

    # --- the scan consent and the scan ---

    def scan_allowed(self) -> bool:
        """Whether the user gave the scan consent; the library asks it at each use."""
        return self.state.scan_consent is True

    def set_scan_consent(self, granted: bool) -> None:
        """Save the scan consent: granted, request a scan; withdrawn, scans stop and the entries empty.

        Args:
            granted: Whether the game folders may be checked.
        """
        self.state.set_scan_consent(bool(granted))
        if granted:
            self.request_scan()
        else:
            self.scanner.clear()
            self.snapshot.clear_entries()
            # the scan the classic queue waits for is dropped with the other requests: the queue runs now
            self._release_queue()
        self.publish_state()

    def request_scan(self, dismissed: bool = False, *, cores: set[str] | None = None) -> int | None:
        """Ask the scanner for a scan, which needs the scan consent.

        Args:
            dismissed: Settings' Check, which lists dismissed entries again and starts a prune job first when no job
                runs.
            cores: Scan only these bundle cores; None scans everything.

        Returns:
            The request's number; None without consent.
        """
        if not self.scan_allowed():
            return None
        if dismissed and self.scan_allowed():
            with self._lock:
                if not self.jobs.busy():
                    self._start_prune(self.library)
        if dismissed:
            return self.scanner.request(True)
        return self.scanner.request(cores=cores) if cores is not None else self.scanner.request()

    def _scan(self, cancel: Callable[[], bool], dismissed: bool, cores: set[str] | None = None) -> Any:
        """Scan every known install, on the scanner's thread.

        The start scan waits for the prune job, and every scan for the writer jobs queued or running: a scan between
        a job's steps holds the library while the job waits (a 209-entry Enable Mods waited a minute for the scans
        its own progress requested), and reads files the job is replacing; the end of each writer job requests the
        scan that follows it.
        """
        if self._prune_job is not None:
            with self.timings.measure("scan.prune-wait"):
                self.jobs.wait(self._prune_job, PRUNE_WAIT)
        if self.jobs.busy():
            with self.timings.measure("scan.writer-wait"):
                while self.jobs.busy() and not cancel():
                    time.sleep(SCAN_WRITER_POLL)
        library = self.library
        start = time.perf_counter()
        with self.timings.measure("scan.files"):
            result = library.scan(library.installs(), cancel, include_dismissed=dismissed, cores=cores)
        if cores is not None and not result.stale:
            from dataclasses import replace

            entries = [e for e in self.snapshot.entries() if e.core not in cores] + list(result.entries)
            counts = {}
            for entry in entries:
                count = counts.setdefault(entry.install, {})
                name = "stuck" if entry.state == "pending" and entry.overwritten else entry.state
                count[name] = count.get(name, 0) + 1
                if entry.configured:
                    count["configured"] = count.get("configured", 0) + 1
            result = replace(result, entries=entries, counts=counts)
        logger.debug("Scanned %s cores in %.3f s", "all" if cores is None else len(cores), time.perf_counter() - start)
        return result

    def _scanned(self, result: Any, served: int) -> None:
        if result is not None:
            self.snapshot.set_entries(list(result.entries), _now())
            self.events.publish("library.scanned", {"counts": result.counts})
            self.publish_state()
        self._release_queue(served)

    def _release_queue(self, served: int | None = None) -> None:
        """Run the classic queue once the scan it waits for is done, or at once when consent was withdrawn.

        Only one caller takes the ticket.

        Args:
            served: The number of the last request a scan attempt served; None runs the queue at once.
        """
        with self._lock:
            ticket = self._queue_ticket
            if ticket is None or (served is not None and served < ticket):
                return
            self._queue_ticket = None
        self.run_queue()

    # --- jobs ---

    def submit(
        self,
        kind: str,
        fn: Callable[..., Any],
        *,
        writes: str | None = None,
        library: Any = None,
        rank: int = USER,
        resumable: bool = False,
        **params: Any,
    ) -> str:
        """Submit a job to the runner.

        A writer job ends on the worker with the library's judging of the unfinished list, a new ``mods.state``
        snapshot, ``library.changed {cores, kinds}`` and a scan (with scan consent).

        Args:
            kind: The job's kind, which names it in events.
            fn: The job's work, called as ``fn(log=..., progress=..., **params)``.
            writes: ``"game"`` or ``"library"`` for a writer job (what it writes); None for a read-only job.
            library: For a writer job, the library it works through, captured at submit; None takes the current one.
            rank: The job's class in the queue, ``jobs.USER`` unless it is maintenance.
            resumable: A start-up writer that hands over at its steps and stops for a quit (``JobRunner.submit``).
            **params: The keyword arguments of ``fn``; ``cancellable=True`` makes a read-only job cancellable
                (``JobRunner.submit``).

        Returns:
            The job's id.
        """
        if writes is None:
            return self.jobs.submit(kind, fn, rank=rank, resumable=resumable, **params)

        def run(log: Any, progress: Any, **p: Any) -> Any:
            result, failed = None, True
            try:
                result = fn(log=log, progress=progress, **p)
                failed = False
                return result
            finally:
                # a handover ends here too: what it switched so far is read again (failed)
                self._after_writer(library, kind, result, failed)

        return self.jobs.submit(kind, run, writes=writes, rank=rank, resumable=resumable, **params)

    def _after_writer(self, library: Any, kind: str, result: Any, failed: bool) -> None:
        started = time.perf_counter()
        library = library if library is not None else self._library
        startup = not self._startup_ready and kind in (
            "mods.prepareCatalogs",
            "mods.refreshCostumes",
            "mods.catalogReapply",
            DEFAULTS_KIND,
        )
        if library is not None and kind != "library.judge" and not startup:
            try:
                library.judge_unfinished()
            except ServiceError as error:
                logger.info("unfinished entries not judged: %s", error.code)
            except Exception:
                logger.exception("unfinished entries not judged")
        if not failed:
            keys, cores = _touched(result)
            self.snapshot.drop_entries(keys, cores)
        self.snapshot.set_progress(None)
        self.refresh_status(library)
        # a failed job may have switched some entries (a toggle stopped midway): everything is read again
        self.events.publish("library.changed", None if failed else _changed_of(result))
        replace_scan = self.scanner.running or self.scanner.invalidated
        pruned = library.take_pruned_cores() if library is not None else set()
        if (
            not startup
            and kind not in ("library.prune", "library.judge")
            and (kind != "mods.add" or result or getattr(result, "installed", None) or replace_scan or pruned)
        ):
            changed = _changed_of(result)
            cores = set(changed["cores"]) if not failed and kind in ("apply", "restore", DEFAULTS_KIND) else None
            alt = getattr(result, "alt", None)
            if cores is not None and not cores and alt:
                # nothing written (unchanged or deferred): only the configuration of the alt's cores changed
                try:
                    cores = library.alt_cores(alt)
                except Exception:
                    logger.exception("Alt cores not read")
                    cores = None
            if cores is not None:
                cores.update(pruned)
            if replace_scan:
                cores = None  # a preceding scan may become stale while this job writes
            # Without a complete snapshot a full scan still establishes the initial state.
            self.request_scan(cores=cores if cores and self.snapshot.scanned() else None)
        take = getattr(library, "take_prune_due", None)
        # before the first screen the due prune waits: the maintenance after app.ready starts it (_warm)
        if kind != "library.prune" and self._startup_ready and take is not None and take():
            # kept originals a start job no longer needs: released by maintenance, never under that job's line
            self._start_prune(library)
        elapsed = time.perf_counter() - started
        if kind == "mods.toggle":
            self.timings.record("mods.toggle.follow_up", elapsed, quiet=True)
        logger.info("Writer %s follow-up and scan request: %.3f s", kind, elapsed)

    def _job_finished(self, job: Any) -> None:
        # the end of a writer job: mods.state again, with the job no longer busy (a toggle's end)
        if job.writes:
            self.publish_state()

    def _progress(self, progress: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a toggle's progress callback so that it also feeds ``mods.state.progress`` ("Working 12/40").

        The job reports its item at hand as a dict (``mod_progress``): the items before it are done, and it is once
        its share is whole.
        """

        def report(current: int | dict[str, Any], total: int | None = None, label: str = "") -> None:
            progress(current, total, label)
            if isinstance(current, dict):
                total = int(current.get("total") or 0)
                ended = float(current.get("fraction") or 0) >= 1
                done = max(0, int(current.get("current") or 0) - (0 if ended else 1))
                if self.snapshot.progress() == {"done": done, "total": total}:
                    return
            else:
                done, total = int(current), int(total or 0)
            self.snapshot.set_progress({"done": done, "total": total})
            now = time.monotonic()
            if done >= total or now - self._progress_at >= PROGRESS_PUBLISH:
                self._progress_at = now
                with toggle_timing.stage("state_publish"):
                    self.publish_state()

        return report

    def _check_pin(self, library: Any, pin: Any) -> None:
        """``folder_changed`` when the current install is not the one a single-entry job was submitted with."""
        now = library.current_pin()
        if now is None or now.key != pin.key or tuple(now.dirs) != tuple(pin.dirs):
            raise ServiceError("folder_changed")

    def _current_pin(self, library: Any) -> Any:
        pin = library.current_pin()
        if pin is None:
            raise ServiceError("game_not_found")
        return pin

    def submit_toggle(self, enabled: bool, expect: bool) -> str:
        """Submit ``mods.toggle``: the Enable Mods switch over every known install, pinned at submit.

        Args:
            enabled: The wanted state of the switch.
            expect: The intent the caller saw; the job refuses when the stored one differs.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``bad_params`` for non-booleans; ``busy`` while another toggle is queued or running;
                ``classic_open`` while a classic window is open (checked again when the job starts, before the
                intent is saved).
        """
        if not isinstance(enabled, bool) or not isinstance(expect, bool):
            raise ServiceError("bad_params", key="enabled")
        library = self.library
        pins = library.installs()

        def run(log: Any, progress: Any) -> Any:
            self.timings.record("mods.toggle.queue_wait", time.perf_counter() - queued_at, quiet=True)
            self.check_classic()
            return library.toggle(enabled, expect, pins, log=log, progress=self._progress(progress))

        with self.classic.starting():
            if self.jobs.active("mods.toggle"):
                raise ServiceError("busy")
            self.check_classic()
            queued_at = time.perf_counter()
            job = self.submit("mods.toggle", run, writes="game", library=library)
        self.publish_state()
        return job

    def submit_troubleshoot(self, action: str) -> str:
        """Submit ``mods.applyOfficial`` or ``mods.restoreConfig`` (Troubleshoot Mods) over every known install.

        The installs are pinned at submit.

        Args:
            action: ``apply`` to apply the official files to all; anything else restores the saved configuration.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``busy`` while a toggle or another troubleshoot job is queued or running; ``classic_open``
                while a classic window is open.
        """
        from ..library import troubleshoot

        library = self.library
        pins = library.installs()
        work = troubleshoot.apply_official if action == "apply" else troubleshoot.restore

        def run(log: Any, progress: Any) -> Any:
            self.check_classic()
            return work(library, pins, log=log, progress=self._progress(progress))

        with self.classic.starting():
            if self.jobs.active("mods.toggle") or self.jobs.active("mods.troubleshoot"):
                raise ServiceError("busy")
            self.check_classic()
            job = self.submit("mods.troubleshoot", run, writes="game", library=library)
        self.publish_state()
        return job

    def submit_restore_drift(self, entries: list[dict]) -> str:
        """Submit ``mods.restoreDrift``: Apply Mod Configuration of the given entries, pinned at submit.

        Args:
            entries: The entries to apply, as the scan lists them.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``bad_params`` when ``entries`` is not a list of dicts; ``classic_open`` while a classic
                window is open.
        """
        if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
            raise ServiceError("bad_params", key="entries")
        library = self.library
        pins = library.installs()

        def run(log: Any, progress: Any) -> Any:
            self.check_classic()
            return library.restore_drift(entries, pins, log=log, progress=self._progress(progress))

        with self.classic.starting():
            self.check_classic()
            return self.submit("mods.restore", run, writes="game", library=library)

    def submit_prepare_catalogs(self) -> str:
        """Submit the class 3 catalog work the first screen depends on, behind the start cover.

        That is a journal's recovery, an updated official catalog accepted, the live catalog check and the one-off
        move to the catalog, over every known install; it is not interrupted. The rebuilds wait for ``app.ready``
        (``submit_start_jobs``).

        Returns:
            The job's id; its result is ``{notices}``, the official catalogs put back.
        """
        library = self.library

        def run(log: Any, progress: Any) -> Any:
            return {"notices": library.prepare_catalogs(log=log, progress=progress)}

        with self.classic.starting():
            return self.submit("mods.prepareCatalogs", run, writes="game", library=library, rank=START)

    def submit_refresh_costumes(self) -> str:
        """Submit the class 3 rebuilds after the first screen, shown in Tasks.

        Costume builds of an older rule, then outputs of another builder, of the current install; then each install's
        reapply after a checked game update (``submit_catalog_reapply``). Resumable: between entries it yields to the
        shown page's previews, hands over to a waiting class 2 job and stops for a quit; its records say what is left.

        Returns:
            The job's id; its result is ``{done, kept, left}`` of the costume builds.
        """
        library = self.library
        pin = library.current_pin()
        count = _Count()

        def run(log: Any, progress: Any, step_out: Callable[[], bool]) -> Any:
            steps = _Steps(step_out)
            result = {"done": [], "kept": [], "left": []}
            if pin is not None:
                self._check_pin(library, pin)
                # the second phase's entries counted from the start, so the job shows one total throughout
                later = 0 if self.classic_open() else library.stale_build_count(pin)
                result = library.refresh_costumes(
                    pin,
                    log=log,
                    progress=count.phase(progress, later),
                    write_game=not self.classic_open(),
                    cancel=steps.check,
                )
                steps.end()
                if not self.classic_open():
                    library.refresh_builds(pin, log=log, progress=count.phase(progress), cancel=steps.check)
                    steps.end()
            for known in library.installs():
                self.submit_catalog_reapply(library, known, library.resource_version(known))
            return result

        with self.classic.starting():
            return self.submit("mods.refreshCostumes", run, writes="game", library=library, rank=START, resumable=True)

    def submit_start_jobs(self) -> list[str]:
        """Queue the start-up writers once the first screen is up, before the maintenance (``ready``).

        The rebuilds (``submit_refresh_costumes``, which queues the reapplies), then the retry of failed writes
        when no game update check waits (after one, the page asks for it). Nothing is queued when nothing is due.

        Returns:
            The jobs' ids.
        """
        library = self.library
        if library.current_pin() is None:
            return []
        due = library.update_due(library.current_pin())
        jobs = []
        if due.get("rebuild"):
            jobs.append(self.submit_refresh_costumes())
        if due.get("retry") and not due.get("due"):
            try:
                jobs.append(self.submit_retry_failed())
            except ServiceError as error:
                logger.info("failed writes left for the next start: %s", error.code)
        return jobs

    def submit_update_impact(self, library: Any, pin: Any, force: bool) -> str:
        """Submit the impact reader at its usual rank, yielding between per-mod lock steps."""

        def run(log: Any, progress: Any) -> Any:
            result = library.update_impact(pin, force=force, progress=progress)
            self.submit_catalog_reapply(library, pin, result["version"])
            return result

        return self.submit("mods.impact", run)

    def submit_catalog_reapply(self, library: Any, pin: Any, version: str | None) -> str | None:
        """Submit one install's writer, yielding between entries and saving redirects in short lock steps."""
        due = getattr(library, "_catalog_reapply_due", None)
        if version is None or due is None or not due(pin, version):
            return None

        count = _Count()

        def run(log: Any, progress: Any, step_out: Callable[[], bool]) -> None:
            steps = _Steps(step_out)
            library._reapply_catalog_update(pin, version, count.phase(progress), cancel=steps.check)
            steps.end()
            if self._startup_ready:
                self._start_prune(library)

        with self.classic.starting():
            return self.submit("mods.catalogReapply", run, writes="game", library=library, rank=START, resumable=True)

    def submit_retry_failed(self) -> str:
        """Submit ``mods.retryFailed``: at the start, write again the entries whose last write failed.

        The entries are those of every known install, the current one first (``retry_failed``); each is tried once
        under this build. A
        class 3 writer after the first screen, resumable like the rebuilds.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``classic_open`` while a classic window is open.
        """
        library = self.library
        pin = self._current_pin(library)
        pins = [pin, *(known for known in library.installs() if known.key != pin.key)]
        count = _Count()

        def run(log: Any, progress: Any, step_out: Callable[[], bool]) -> Any:
            steps = _Steps(step_out)
            self._check_pin(library, pin)
            self.check_classic()
            result = None
            for known in pins:
                done = library.retry_failed(
                    known, log=log, progress=self._progress(count.phase(progress)), cancel=steps.check
                )
                result = result or done
                steps.end()
            return result

        with self.classic.starting():
            self.check_classic()
            return self.submit("mods.retryFailed", run, writes="game", library=library, rank=START, resumable=True)

    def submit_apply(self, alt: str, source: str, resource_type: str = "portrait") -> str:
        """Submit ``actions.apply``: one entry on every known install, the current one first, pinned at submit.

        Args:
            alt: The alt key.
            source: The source to switch to: ``official``, ``mod:<id>`` or ``alt:<key>``.
            resource_type: The resource type to switch.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``bad_params`` for an unknown resource type. ``classic_open`` when the apply would write
                a game file. An apply while mods are off only changes the configuration.
        """
        if resource_type not in ("portrait", "memorialLobby", "chibi", "other"):
            raise ServiceError("bad_params", kind=resource_type)
        library = self.library
        pin = self._current_pin(library)
        pins = library.installs()

        def run(log: Any, progress: Any) -> Any:
            self._check_pin(library, pin)
            return library.apply_all(alt, source, pin, pins, log=log, progress=progress, resource_type=resource_type)

        with self.classic.starting():
            if self.classic_open() and library.would_write_any(alt, source, resource_type, [pin, *pins], setting=True):
                raise ServiceError("classic_open")
            return self.submit("apply", run, writes="game", library=library)

    def submit_restore(self, alt: str, resource_type: str = "portrait") -> str:
        """Submit ``actions.restore``: one entry back to official on every known install, pinned at submit.

        A restore that writes nothing (the files are official already) is allowed while a classic window is open;
        if it turns out to write after all (the full judgement finds a file changed), the write itself is refused
        with ``classic_open``.

        Args:
            alt: The alt key.
            resource_type: The resource type to switch.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``bad_params`` for an unknown resource_type; ``classic_open`` when the restore would write.
        """
        if resource_type not in ("portrait", "memorialLobby", "chibi", "other"):
            raise ServiceError("bad_params", kind=resource_type)
        library = self.library
        pin = self._current_pin(library)
        pins = library.installs()

        def run(log: Any, progress: Any) -> Any:
            self._check_pin(library, pin)
            return library.restore_all(alt, pin, pins, log=log, resource_type=resource_type, progress=progress)

        with self.classic.starting():
            if self.classic_open() and library.would_write_any(alt, "official", resource_type, [pin, *pins]):
                raise ServiceError("classic_open")
            return self.submit("restore", run, writes="game", library=library)

    def submit_call(self, method: str, params: dict[str, Any]) -> str:
        """Submit one of the calls the classic queue holds, as its normal job.

        Args:
            method: The RPC method, one of ``classic.QUEUE_METHODS``.
            params: The call's parameters as the queue kept them.

        Returns:
            The job's id.

        Raises:
            ServiceError: ``bad_params`` for another method, or the submit's own refusal.
        """
        params = dict(params or {})
        if method == "mods.toggle":
            return self.submit_toggle(params.get("enabled"), params.get("expect"))
        if method == "mods.restoreDrift":
            return self.submit_restore_drift(params.get("entries"))
        if method == "actions.apply":
            return self.submit_apply(params.get("alt"), params.get("source"), params.get("resource_type", "portrait"))
        if method == "actions.restore":
            return self.submit_restore(params.get("alt"), params.get("resource_type", "portrait"))
        raise ServiceError("bad_params", method=method)

    def submit_judge(self) -> str | None:
        """Judge the unfinished list again as a library writer job, after another data directory changed the intent.

        Returns:
            The job's id; None while no library is built or such a job is queued already.
        """
        library = self._library
        if library is None or self.jobs.active("library.judge"):
            return None
        return self.submit(
            "library.judge",
            lambda log, progress: {"dropped": library.judge_unfinished()},
            writes="library",
            library=library,
            rank=MAINTENANCE,
        )
