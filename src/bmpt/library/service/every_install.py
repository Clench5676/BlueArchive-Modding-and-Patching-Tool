"""One choice on every added game folder: apply and restore over all installs, and what each other install holds."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Callable, Sequence

from bmpt.engine import LogFunc, ProgressCallback, no_log
from ...core.errors import ServiceError
from ...core.logging_utils import log_failure
from ...unity.unityfs import read_cab_names
from .. import profiles as profiles_mod
from ..judge import core_of
from ..records import ApplyResult, Pin, ResourceType
from .base import STOPPING

logger = logging.getLogger(__package__)

SPINE_KINDS = ("portrait", "memorialLobby")
ALL_KINDS = ("portrait", "memorialLobby", "chibi")


class EveryInstallMixin:
    """Apply and restore one choice on every install, the shown one first; each other install fails on its own."""

    def apply_all(
        self,
        alt_id: str,
        source: str,
        first: Pin,
        pins: Sequence[Pin],
        log: LogFunc = no_log,
        progress: ProgressCallback | None = None,
        resource_type: ResourceType | None = "portrait",
        *,
        create_backup: bool = False,
        fraction: Callable[[float], None] | None = None,
    ) -> ApplyResult:
        """Apply a source choice on every install, as ``apply`` does on each.

        ``first`` is the install the App shows: its refusal or failure is raised as ``apply``'s and no other install
        is tried. Each other install then gets the same choice; a mod made for another server is rebuilt against that
        install's own official files (``apply``'s update path). A failure there is kept on that install's entry (its
        error, and the entry left for the switch's retry), returned in ``elsewhere``, and the next install proceeds.
        An install without this alt's files of the kind is skipped (``missing``).

        Args:
            alt_id: Destination alt key, or a generic other:/other-set: target.
            source: official, mod:<id>, or alt:<key>.
            first: The shown install.
            pins: Every known install, pinned at submit (``installs``); ``first`` among them or not.
            log: Receives user-facing operation messages.
            progress: Receives apply progress; None disables reporting.
            resource_type: Slot kind, as ``apply`` takes it.
            create_backup: Whether game writes also create classic adjacent backups.
            fraction: Costume-build fraction callback, as ``apply`` takes it.

        Returns:
            ``apply``'s result on ``first``, with ``elsewhere``: one item per other install that did not take the
            choice, ``{install, server, error}`` or ``{install, server, missing: True}``.

        Raises:
            ServiceError: ``apply``'s refusals and failures on ``first``; ``folder_changed`` when the installs differ
                from ``pins``.
        """
        others = self._other_installs(first, pins)
        result = self.apply(
            alt_id,
            source,
            log,
            progress,
            resource_type,
            first,
            create_backup=create_backup,
            fraction=fraction,
            elsewhere=others,
        )
        elsewhere = []
        for pin in others:
            item = self._apply_elsewhere(
                pin,
                pins,
                alt_id,
                source,
                resource_type,
                lambda pin=pin: self.apply(
                    alt_id,
                    source,
                    log,
                    progress,
                    resource_type,
                    pin,
                    create_backup=create_backup,
                    fraction=fraction,
                ),
            )
            if item is not None:
                elsewhere.append(item)
        return replace(result, elsewhere=elsewhere)

    def restore_all(
        self,
        alt_id: str,
        first: Pin,
        pins: Sequence[Pin],
        log: LogFunc = no_log,
        resource_type: ResourceType | None = "portrait",
        progress: ProgressCallback | None = None,
    ) -> ApplyResult:
        """Restore an entry's official files on every install, the others after ``first`` as in ``apply_all``.

        Args:
            alt_id: alt key, or a generic other:/other-set: target.
            first: The shown install.
            pins: Every known install, pinned at submit.
            log: Receives user-facing operation messages.
            resource_type: Slot kind to restore; None restores all kinds.
            progress: Receives restore progress; None disables reporting.

        Returns:
            ``restore``'s result on ``first``, with ``elsewhere`` as ``apply_all`` gives it.
        """
        others = self._other_installs(first, pins)
        result = self.restore(alt_id, log=log, resource_type=resource_type, pin=first, progress=progress)
        elsewhere = []
        for pin in others:
            item = self._apply_elsewhere(
                pin,
                pins,
                alt_id,
                "official",
                resource_type,
                lambda pin=pin: self.restore(alt_id, log=log, resource_type=resource_type, pin=pin, progress=progress),
            )
            if item is not None:
                elsewhere.append(item)
        return replace(result, elsewhere=elsewhere)

    def would_write_any(
        self,
        alt_id: str,
        source: str,
        resource_type: ResourceType | None,
        pins: Sequence[Pin],
        *,
        setting: bool = False,
    ) -> bool:
        """Whether ``would_write`` holds on any of the installs that have this alt's files."""
        for pin in pins:
            try:
                if self.would_write(alt_id, source, resource_type, pin=pin, setting=setting):
                    return True
            except ServiceError as error:
                if error.code != "game_file_not_found":
                    raise
        return False

    def elsewhere(self, alt_id: str, first: Pin | None = None) -> list[dict[str, Any]]:
        """Read what each install other than the shown one holds for an alt, from the saved choices only.

        Args:
            alt_id: alt key.
            first: The shown install; None uses the current install.

        Returns:
            One item per other install: ``{install, server, name, kinds}`` (``name``, the folder's, only when another
            known install is of the same server), ``kinds`` mapping each kind to
            ``{missing: True}`` when that install has no such file of the alt, else to ``{source, error, pending}``
            of its saved choice (``source`` None when nothing is configured there).
        """
        first = first or self.current_pin()
        if first is None:
            return []
        self._alt(alt_id)
        shown = self._core_map(first)
        config = self.profiles.read() or {}
        unfinished = {(item["install"], item["core"]) for item in config.get("unfinished", [])}
        out = []
        known = self.installs()
        for pin in self._other_installs(first, known):
            folder = ((config.get("folders") or {}).get(pin.key) or {}).get("configured") or {}
            kinds: dict[str, dict[str, Any]] = {}
            mapped = self._core_map(pin)
            for kind in ALL_KINDS:
                if not shown.core(alt_id, kind):
                    continue
                core = mapped.core(alt_id, kind)
                if not core:
                    kinds[kind] = {"missing": True}
                    continue
                key = self._choice_key(pin, kind, core)
                choice = folder.get(key) or {}
                kinds[kind] = {
                    "source": choice.get("source"),
                    "error": choice.get("error"),
                    "pending": (pin.key, key) in unfinished,
                }
            out.append({**self._folder_of(pin, known), "kinds": kinds})
        return out

    def own_install(self, mod_id: str, fallback: Pin | None = None) -> Pin | None:
        """Return the install a library mod is made for, among the known ones; ``fallback`` when none tells.

        The mod's own install is the one whose files of its core the mod's files are: the same CAB names (read from
        the bundle headers only), else the same file names. Only installs of different servers are told apart; with
        one server added, or when the evidence names none or several, ``fallback`` (the shown install) is the answer.
        Its update, impact and checks are judged against this install, and its apply on the others rebuilds it.

        Args:
            mod_id: The library mod.
            fallback: The install to answer otherwise; None uses the current install.
        """
        fallback = fallback or self.current_pin()
        record = self._records.get(mod_id)
        if record is None or record.get("resource_type") == "other":
            return fallback
        pins = self.installs()
        if len({pin.server for pin in pins}) < 2:
            return fallback
        return self._own_install(record, pins) or fallback

    def _own_install(self, record: dict[str, Any], pins: Sequence[Pin]) -> Pin | None:
        key = (record["id"], tuple(sorted(self._mod_hashes(record).items())), tuple(pin.key for pin in pins))
        cache = self._own_installs
        if key in cache:
            return cache[key]
        paths = self._paths(record)
        names = {path.name for path in paths}
        cabs: set[str] = set()
        for path in paths:
            try:
                cabs.update(name.lower() for name in read_cab_names(path) or ())
            except (OSError, ValueError):
                continue
        by_cab, by_name = [], []
        for pin in pins:
            official = [path for name in names for path in self._index(pin).get(core_of(name), [])]
            if names & {path.name for path in official}:
                by_name.append(pin)
            found: set[str] = set()
            for path in dict.fromkeys(official):
                try:
                    found.update(name.lower() for name in read_cab_names(path) or ())
                except (OSError, ValueError):
                    continue
            if cabs & found:
                by_cab.append(pin)
        servers = lambda found: {pin.server for pin in found}  # noqa: E731
        own = next(
            (found[0] for found in (by_cab, by_name) if found and len(servers(found)) == 1),
            None,
        )
        if len(cache) > 1024:
            cache.clear()
        cache[key] = own
        return own

    @staticmethod
    def _folder_of(pin: Pin, pins: Sequence[Pin]) -> dict[str, Any]:
        """How the page names an install: its server, and its folder's name when another install shares the server."""
        twice = sum(other.server == pin.server for other in pins) > 1
        return {"install": pin.key, "server": pin.server, "name": pin.root.name if twice else None}

    def _other_installs(self, first: Pin, pins: Sequence[Pin]) -> list[Pin]:
        with self._lock:
            self._check_pins(list(pins))
        return [pin for pin in pins if pin.key != first.key]

    def _choice_key(self, pin: Pin, kind: str, core: str) -> str:
        """The key of a kind's saved choice in an install's configuration (``_configure``)."""
        return (self._core_map(pin).slot(core) if kind == "chibi" else core).lower()

    def _kinds_of(self, source: str, resource_type: ResourceType | None) -> tuple[str, ...]:
        if resource_type is not None:
            return (resource_type,)
        if source.startswith("mod:"):
            record = self._records.get(source[4:])
            return (record["resource_type"],) if record else ()
        return SPINE_KINDS if source.startswith("alt:") else ALL_KINDS

    def _apply_elsewhere(
        self,
        pin: Pin,
        pins: Sequence[Pin],
        alt_id: str,
        source: str,
        resource_type: ResourceType | None,
        call: Callable[[], ApplyResult],
    ) -> dict[str, Any] | None:
        """Run one other install's apply or restore; keep and return its failure, None when it took the choice."""
        kinds = self._kinds_of(source, resource_type)
        if alt_id.startswith(("other:", "other-set:")):
            cores = {}
        else:
            mapped = self._core_map(pin)
            cores = {kind: core for kind in kinds if kind != "other" and (core := mapped.core(alt_id, kind))}
            if kinds and "other" not in kinds and not cores:
                logger.info("Not on %s: %s has no %s files there", pin.key, alt_id, "/".join(kinds))
                return {**self._folder_of(pin, pins), "missing": True}
        try:
            call()
        except ServiceError as error:
            if error.code == "game_file_not_found":
                return {**self._folder_of(pin, pins), "missing": True}
            failure = error.to_json()
        except Exception as error:
            log_failure(logger, logging.WARNING, f"Apply on {pin.key} failed", error)
            failure = {
                "code": "library_io_error" if isinstance(error, OSError) else "library_operation_failed",
                "params": {"operation": "apply"},
            }
        else:
            if cores:
                self._save_outcomes(
                    {(pin.key, self._choice_key(pin, kind, core)): None for kind, core in cores.items()}
                )
            return None
        logger.info("Apply on %s failed: %s", pin.key, failure["code"])
        if cores:
            self._keep_elsewhere(pin, alt_id, source, cores, failure)
        return {**self._folder_of(pin, pins), "error": failure}

    def _keep_elsewhere(self, pin: Pin, alt_id: str, source: str, cores: dict[str, str], failure: dict) -> None:
        """Keep a failed choice on its install: configured, with its error, and left for the switch's retry.

        A refusal of the moment (the game running there) puts the choice back inside ``apply``; here it is saved again,
        so that install still gets it: the next retry of the Enable Mods switch, or the start's retry, writes it.
        """
        try:
            if source == "official":
                self._configure(pin, alt_id, cores, None)
            else:
                self._configure(pin, alt_id, cores, source)
            keys = [self._choice_key(pin, kind, core) for kind, core in cores.items()]
            if source != "official":
                self._selection_error(pin, keys, failure)
            if profiles_mod.enabled(self.profiles.read()) or failure["code"] in STOPPING:
                self._save_outcomes({(pin.key, key): "pending" for key in keys})
        except Exception as error:  # the failure is still reported; only its keeping failed
            log_failure(logger, logging.WARNING, f"Could not keep the failed choice on {pin.key}", error)
