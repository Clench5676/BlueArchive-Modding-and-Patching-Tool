"""Applying and restoring a choice, and the switch of an entry."""

from __future__ import annotations

from ..records import stored_target

import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Sequence

from bmpt.core import devmode
from bmpt.engine import (
    LogFunc,
    ProgressCallback,
    no_log,
    parse_filename,
    t,
)
from ...core.errors import ServiceError
from ...core.openfiles import temporary_directory
from .. import profiles as profiles_mod
from .. import mod_progress, toggle_timing
from ..catalog_switch import MODE_CATALOG
from ..install import Action, PlannedFile, PlannedGroup, install_staged
from ..rebuild import rebuild
from .. import targets as resolver
from ..judge import (
    core_of,
    resource_type_of_file,
)
from ..records import (
    ApplyResult,
    ResourceType,
    Pin,
)
from ..storage import atomic_copy
from .base import _ChoiceChange, _item_fraction, _reasons, _serialized


logger = logging.getLogger(__package__)


class SwitchingMixin:
    """Applying and restoring a choice, and the switch of an entry."""

    def _install_direct(
        self,
        record: dict[str, Any],
        targets: list[Path],
        work: Path,
        log: LogFunc,
        progress: ProgressCallback | None,
        pin: Pin,
        *,
        placed: bool = False,
    ) -> dict[Path, Path]:
        """Build one class 2 entry under the library lock, yielding at the caller's entry boundary."""
        sources = {path.name: path for path in self._paths(record)}
        by_name = {path.name: path for path in targets}
        stale = {}

        def needs_crc(source: Path, target: Path) -> bool:
            return not placed and self._needs_crc_fix(source, target, pin)

        if (
            len(sources) == len(record["files"])
            and len(by_name) == len(targets)
            and sources.keys() <= by_name.keys()
            and all(not needs_crc(path, by_name[name]) for name, path in sources.items())
        ):
            stale = self._stale_sources({by_name[name]: path for name, path in sources.items()}, pin, targets=targets)
            if not stale:
                # These parts have current names, references and the required CRC. The
                # transaction checks and copies their exact bytes once; staging an
                # official copy and replacing it with the same Mod adds no protection.
                if progress:
                    progress(0, 1, t("webui.progress.process", name=core_of(record["files"][0])))
                toggle_timing.prepared("direct")
                return {
                    target: sources[target.name] if target.name in sources else self._official_or_current(target, pin)
                    for target in targets
                }
        if record["resource_type"] == "other":
            resolution = self._resolve(sources, targets, pin, older=stale)
            more_stale = self._stale_sources(resolution.current, pin, targets=targets)
            if more_stale:
                stale.update(more_stale)
                resolution = self._resolve(sources, targets, pin, older=stale)
            current = resolution.current
            updates: dict[Path, list[Path]] = {}
            for target in targets:
                if target not in current:
                    for path in resolver.same_prefix(sources.values(), target):
                        if path not in current.values() and path not in stale:
                            updates.setdefault(path, []).append(target)
            stale.update(self._stale_updates(updates, current, pin, targets=targets))
            staged = self._stage_direct(
                targets, sources, work / "targets", pin, set(targets) - current.keys(), placed=placed
            )
            output = work / "output"
            output.mkdir(parents=True, exist_ok=True)
            sources = self._paths(record)
            for target, original in staged.items():
                exact = current.get(target)
                if exact:
                    if not needs_crc(exact, target):
                        atomic_copy(exact, original)
                        continue
                    # Same-name mods retain the whole uploaded bundle, including types outside the update filter.
                    parsed = parse_filename(exact.name)
                    group = PlannedGroup(
                        parsed.prefix,
                        parsed.category,
                        parsed.core,
                        [PlannedFile(exact, parsed, Action.DIRECT_REPLACE, existing_path=original, need_crc_fix=True)],
                    )
                    failures = install_staged(
                        [group],
                        output,
                        self.settings.asset_types(),
                        self.settings.save_options(self.settings.crc_needed(target)),
                        self.settings.spine_options(),
                        log=log,
                    )
                    if failures:
                        raise ServiceError("mod_apply_failed", id=record["id"], reason=_reasons(failures))
                    continue
                matching = resolver.same_prefix(sources, target)
                if not matching:
                    raise ServiceError("mod_target_mismatch", id=record["id"], alt=core_of(target.name))
                result = rebuild(
                    matching,
                    [original],
                    output,
                    self.settings.asset_types(),
                    self.settings.save_options(not placed and self.settings.crc_needed(target)),
                    self.settings.spine_options(),
                    match_strategy="cont_name_type",
                    skip_unchanged=True,
                    anim_check=self.settings.anim_check_options(),
                    log=log,
                    stale_pointers=stale,
                )
                if result.no_match:  # the part takes nothing from the mod: it stays the official copy
                    log(f"  ⏭️ {t('log.mod_update.target_unchanged', name=target.name, count=0)}")
                    continue
                if not result.success:
                    raise ServiceError("mod_apply_failed", id=record["id"], reason=result.message)
                for pair in result.file_pairs:
                    atomic_copy(pair.output, original)
            return staged
        started = time.perf_counter()
        groups = self._plan(record, log, pin, stale=stale)
        allowed = set(targets)
        planned = self._plan_targets(groups)
        if any(path not in allowed for path in planned):
            raise ServiceError("game_file_outside_resources", file=next(p for p in planned if p not in allowed))
        updating = {
            path
            for group in groups
            for path in group.target_paths
            if any(file.action == Action.UPDATE for file in group.files)
        }
        staged = self._stage_direct(targets, sources, work / "targets", pin, updating, placed=placed)
        logger.info("Mod apply plan and stage: %.3f s", time.perf_counter() - started)
        started = time.perf_counter()
        # Build only into temporary copies: a part is copied whole or rebuilt; all real game writes go through
        # _commit.
        staged_groups = [
            replace(
                group,
                files=[
                    replace(
                        file,
                        existing_path=staged.get(file.existing_path),
                        need_crc_fix=needs_crc(file.mod_path, file.existing_path) if file.existing_path else False,
                    )
                    for file in group.files
                ],
                target_paths=[staged[path] for path in group.target_paths],
            )
            for group in groups
        ]
        failures = install_staged(
            staged_groups,
            work / "output",
            self.settings.asset_types(),
            self.settings.save_options(not placed and self.settings.crc_needed(targets[0])),
            self.settings.spine_options(),
            anim_check=self.settings.anim_check_options(),
            baselines=self._own_baselines(record, pin),
            log=log,
            progress=(lambda current, total, name: progress(current, total, t("webui.progress.process", name=name)))
            if progress
            else None,
        )
        logger.info("Mod apply build and CRC: %.3f s", time.perf_counter() - started)
        if failures:
            raise ServiceError("mod_apply_failed", id=record["id"], reason=_reasons(failures))
        return staged

    def _own_baselines(self, record: dict[str, Any], pin: Pin) -> list[Path] | None:
        """The official parts of a mod's own install when that is another server's than ``pin`` (``own_install``).

        A rebuild for ``pin`` then leaves out the objects the mod did not change, so they stay that install's own
        (their bytes differ between Unity releases). None when the mod is ``pin``'s, or its parts there are not known.
        """
        own = self.own_install(record["id"], pin)
        if own is None or own.key == pin.key or own.server == pin.server:
            return None
        names = {path.name for path in self._paths(record)}
        parts = [path for path in self._index(own).get(core_of(next(iter(names))), []) if path.name in names]
        try:
            return [self._official_for(path, own) for path in parts] or None
        except ServiceError as error:
            logger.info("No official parts of the mod's own install to compare with: %s", error.code)
            return None

    def _needs_crc_fix(self, source: Path, target: Path, pin: Pin | None = None) -> bool:
        if not self.settings.crc_needed(target):
            return False
        expected = self._target_crc(target, pin)
        fingerprint = self._hashes.get(source)
        # Already fixed mods can be copied without loading and recompressing their textures with UnityPy.
        return fingerprint.trailing is None or expected is None or fingerprint.crc != expected

    @_serialized
    def apply(
        self,
        alt_id: str,
        source: str,
        log: LogFunc = no_log,
        progress: ProgressCallback | None = None,
        resource_type: ResourceType | None = "portrait",
        pin: Pin | None = None,
        *,
        create_backup: bool = False,
        fraction: Callable[[float], None] | None = None,
        elsewhere: Sequence[Pin] = (),
    ) -> ApplyResult:
        """Install and configure a source choice, deferring writes while mods are off.

        A mod replaces its whole kind; another alt's mod from the same student can be adapted to
        official targets. The validated choice is saved before installation. A memorial lobby camera
        (``memorial_lobby_camera``) is a memorial lobby choice: its source's art and its own prefab; any other
        memorial lobby choice puts the
        alt's prefab back to its base.

        Args:
            alt_id: Destination alt key, or generic other:/other-set: target for kind other.
            source: official, mod:<id>, or alt:<key>; a chibi alt source fits its costume.
            log: Receives user-facing operation messages.
            progress: Receives apply progress; None disables reporting.
            resource_type: Slot kind; None selects all kinds for official, a mod's own kind, or both Spine kinds
                for alt adaptation.
            pin: Game install and server the operation is fixed to; None uses the current install.
            create_backup: Whether game writes also create classic adjacent backups.
            fraction: Costume-build fraction callback overriding progress for the build;
                None derives one from progress.
            elsewhere: The other installs ``apply_all`` applies the choice on next: an untested build's confirmation
                covers their writes too, asked once.

        Returns:
            Applied files and unchanged, deferred, kept-current, and incomplete status.

        Raises:
            ServiceError: A source or target is unsupported, a required original is missing,
                confirmation is required, or protected game writes are refused.
        """
        from .. import memorial_lobby_camera

        camera = memorial_lobby_camera.camera_of(self, source) if resource_type == "memorialLobby" else None
        if source != "official":
            self._untested_apply(alt_id, source, resource_type, self._current(pin), camera, elsewhere)
        if camera is not None:
            return memorial_lobby_camera.apply(self, alt_id, camera, log, progress, self._current(pin), create_backup)
        result = self._apply_choice(
            alt_id, source, log, progress, resource_type, pin, create_backup=create_backup, fraction=fraction
        )
        if resource_type in ("memorialLobby", None) and memorial_lobby_camera.cameras(self, alt_id):
            memorial_lobby_camera.release(self, alt_id, self._current(pin), log, progress)
        return result

    def _apply_choice(
        self,
        alt_id: str,
        source: str,
        log: LogFunc = no_log,
        progress: ProgressCallback | None = None,
        resource_type: ResourceType | None = "portrait",
        pin: Pin | None = None,
        *,
        create_backup: bool = False,
        fraction: Callable[[float], None] | None = None,
    ) -> ApplyResult:
        """Install and configure one kind from a mod, alt, or originals.

        None selects all kinds for originals, and both Spine kinds for alt adaptation.

        A mod replaces all parts of its own kind as a unit. Another alt's mod must belong to the same student and
        is adapted to official targets. While mods are off nothing is written: the source is configured and applied
        when mods are on (``deferred``). Save the validated choice before attempting installation.

        Class 2 holds the library lock for preparation and placement, releasing it for catalog generation and swaps.
        """
        if source == "official":
            pin = self._current(pin)
            if not profiles_mod.enabled(self.profiles.read()):
                targets = self._game_files(alt_id, resource_type, pin)
                resource_types = {
                    (core_of(path.name) if resource_type == "other" else resource_type_of_file(path.name)): core_of(
                        path.name
                    )
                    for path in targets
                }
                return self._defer(pin, alt_id, resource_types, None)
            return self._restore(alt_id, log, resource_type, pin=pin)
        if resource_type == "other":
            return self._apply_other(alt_id, source, log, progress, self._current(pin), create_backup)
        alt = self._alt(alt_id)
        pin = self._current(pin)
        on = profiles_mod.enabled(self.profiles.read())
        started = time.perf_counter()
        resource_types = {}
        kept_current: list[str] = []
        incomplete = False
        change = _ChoiceChange(self, pin, alt_id, source)
        try:
            if on:
                self._check_stopping(pin)
            with temporary_directory(prefix=devmode.LIBRARY_STAGING_PREFIX) as temporary:
                work = Path(temporary)
                build_keys: dict[Path, str] = {}
                if source.startswith("mod:"):
                    record = self._record(source[4:])
                    target_alt = self._target_of(record)
                    if (resource_type is not None and record["resource_type"] != resource_type) or (
                        self._alt(target_alt).student != alt.student
                    ):
                        raise ServiceError("mod_target_mismatch", id=record["id"], alt=alt_id)
                    targets = self._game_files(alt_id, record["resource_type"], pin)
                    if not targets:
                        raise ServiceError("game_file_not_found", alt=alt_id)
                    cores = [
                        getattr(alt, "chibi").lower()
                        if record["resource_type"] == "chibi"
                        else core_of(targets[0].name)
                    ]
                    own_chibi = record["resource_type"] == "chibi" and all(
                        core_of(name) in self._core_map(pin).slot_cores(cores[0]) for name in record["files"]
                    )
                    if (record["resource_type"] == "chibi" and not own_chibi) or (
                        record["resource_type"] == "memorialLobby" and core_of(record["files"][0]) != cores[0]
                    ):
                        raise ServiceError("mod_target_mismatch", id=record["id"], alt=alt_id)
                    if not on:
                        return self._defer(pin, alt_id, {record["resource_type"]: cores[0]}, source)
                    resource_types = {record["resource_type"]: cores[0]}
                    incomplete = self._incomplete(record, pin)
                    change.configure(resource_types)
                    placed = {"placed": True} if self._catalog_parts(pin, targets) == set(targets) else {}
                    if own_chibi or core_of(record["files"][0]) == cores[0]:
                        view = self._view([pin], "full")
                        entry = view.entry(pin, cores[0])
                        identity = self._identity({path.name: path for path in self._paths(record)})
                        if entry.carried == source and self._matches_installed(identity, entry):
                            self._note_judged(view, entry)
                            change.configure({record["resource_type"]: cores[0]})
                            self._selection_error(pin, resource_types.values(), None)
                            return ApplyResult(alt_id, source, [], unchanged=True, incomplete=incomplete)
                        replacements = self._cached_build(
                            self._paths(record),
                            targets,
                            pin,
                            lambda: self._install_direct(record, targets, work, log, progress, pin, **placed),
                            build_keys,
                            **placed,
                        )
                    elif target_alt != alt_id:
                        sources = self._preview(record, pin)
                        replacements = self._cached_build(
                            sources,
                            targets,
                            pin,
                            lambda: self._stage_adapted(
                                sources, targets, work / record["resource_type"], log, pin, **placed
                            ),
                            build_keys,
                            **placed,
                        )
                    else:  # a memorial lobby mod of another core of this alt: not offered, never written there
                        raise ServiceError("game_file_outside_resources", file=targets[0])
                    resource_types = {record["resource_type"]: cores[0]}
                elif source.startswith("alt:") and resource_type == "chibi":
                    # another alt's costume put on this alt's chibi slot (gameassets.chibi_adapt)
                    other = source[4:]
                    if other == alt_id:
                        raise ServiceError("source_unsupported", source=source)
                    own = getattr(alt, "chibi", None)
                    targets = self._game_files(alt_id, "chibi", pin)
                    if not own or not targets:
                        raise ServiceError("game_file_not_found", alt=alt_id)
                    verdict = self._verdicts().get(self._costume_signature(alt_id, other, pin)[0])
                    if not self._costume_allowed(verdict):  # refused: never saved or written
                        raise ServiceError("source_unsupported", source=verdict.get("reason") or source)
                    resource_types = {"chibi": own.lower()}
                    change.configure(resource_types)
                    if not on:
                        return self._defer(pin, alt_id, resource_types, source)
                    placed = {"placed": True} if self._catalog_parts(pin, targets) == set(targets) else {}
                    _, inputs = self._costume_source(other, pin)
                    replacements = self._cached_build(
                        inputs,
                        targets,
                        pin,
                        lambda: self._stage_costume(
                            other,
                            targets,
                            work / "chibi",
                            log,
                            pin,
                            fraction=fraction or _item_fraction(progress),
                            **placed,
                        ),
                        build_keys,
                        builder=self._costume_builder(),
                        **placed,
                    )
                elif source.startswith("alt:"):
                    other = source[4:]
                    self._alt(other)
                    if resource_type == "chibi":
                        raise ServiceError("source_unsupported", source=source)
                    replacements: dict[Path, Path] = {}
                    resource_types = {}
                    for current in ("portrait", "memorialLobby") if resource_type is None else (resource_type,):
                        targets = self._game_files(alt_id, current, pin)
                        sources = self._game_files(other, current, pin)
                        if not targets or not sources:
                            continue
                        resource_types[current] = core_of(targets[0].name)
                    if not resource_types:
                        raise ServiceError("game_file_not_found", alt=alt_id)
                    change.configure(resource_types)
                    if on:
                        for current in resource_types:
                            targets = self._game_files(alt_id, current, pin)
                            sources = self._game_files(other, current, pin)
                            official = [self._official_for(path, pin) for path in sources]
                            placed = {"placed": True} if self._catalog_parts(pin, targets) == set(targets) else {}
                            replacements.update(
                                self._cached_build(
                                    official,
                                    targets,
                                    pin,
                                    lambda: self._stage_adapted(official, targets, work / current, log, pin, **placed),
                                    build_keys,
                                    **placed,
                                )
                            )
                    if not resource_types:
                        raise ServiceError("game_file_not_found", alt=alt_id)
                    if not on:
                        return self._defer(pin, alt_id, resource_types, source)
                else:
                    raise ServiceError("source_unsupported", source=source)
                prepared = time.perf_counter()
                mod_progress.entered(fraction, "write")
                files = self._apply_prepared(
                    replacements,
                    source,
                    log,
                    progress,
                    pin,
                    build_keys=build_keys,
                    create_backup=create_backup,
                    kept_current=kept_current,
                )
                change.configure(resource_types)
                self._selection_error(pin, resource_types.values(), None)
                for core in resource_types.values():
                    self._clear_marker(pin, core)
                logger.info("Mod apply copy and record: %.3f s", time.perf_counter() - prepared)
                return ApplyResult(
                    alt_id,
                    source,
                    files,
                    unchanged=not files,
                    kept_current=bool(kept_current),
                    incomplete=incomplete,
                )
        except Exception as error:
            if not change.refused(error) and resource_types:
                self._selection_error(
                    pin,
                    resource_types.values(),
                    error.to_json()
                    if isinstance(error, ServiceError)
                    else {
                        "code": "library_io_error" if isinstance(error, OSError) else "library_operation_failed",
                        "params": {"operation": "apply"},
                    },
                )
            raise
        finally:
            change.close()
            pruning = time.perf_counter()
            self._prune_quietly()
            logger.info(
                "Mod apply prune: %.3f s; total: %.3f s", time.perf_counter() - pruning, time.perf_counter() - started
            )

    def _untested_apply(
        self,
        alt_id: str,
        source: str,
        resource_type: ResourceType | None,
        pin: Pin,
        camera: dict[str, Any] | None,
        elsewhere: Sequence[Pin] = (),
    ) -> None:
        """Give an apply's confirmation on an untested build (``_check_untested``).

        It is made before anything is built or configured, on the targets of each kind the apply writes, a camera's art
        and prefab together, on ``pin`` and each install of ``elsewhere``. Nothing to confirm while mods are off, when
        an apply only configures.
        """
        if not profiles_mod.enabled(self.profiles.read()):
            return
        pins = [current for current in (pin, *elsewhere) if self.untested_version(current) is not None]
        if pins:
            self._check_untested(
                [
                    write
                    for current in pins
                    for write in self._untested_writes(alt_id, source, resource_type, current, camera)
                ]
            )

    def _untested_writes(
        self, alt_id: str, source: str, resource_type: ResourceType | None, pin: Pin, camera: dict[str, Any] | None
    ) -> list[tuple[Pin, dict[str, Any], list[Path]]]:
        """The writes of one install that ``_check_untested`` judges for an apply."""
        if camera is not None:  # one entry, the memorial lobby, for the art and the prefab it holds
            groups = [
                (
                    alt_id,
                    "memorialLobby",
                    [
                        *self._game_files(alt_id, "memorialLobby", pin),
                        *self._game_files(stored_target(camera), "other", pin),
                    ],
                )
            ]
        elif resource_type == "other":
            groups = [(alt_id, "other", self._game_files(alt_id, "other", pin))]
        else:
            record = self._records.get(source[4:]) if source.startswith("mod:") else None
            resource_types = (
                (resource_type,)
                if resource_type
                else ((record["resource_type"],) if record else ("portrait", "memorialLobby"))
            )
            groups = [(alt_id, current, self._game_files(alt_id, current, pin)) for current in resource_types]
        return [
            (pin, self._untested_entry(pin, core_of(targets[0].name), targets, alt, current), targets)
            for alt, current, targets in groups
            if targets
        ]

    def _defer(self, pin: Pin, alt_id: str, resource_types: dict[str, str], source: str | None) -> ApplyResult:
        """While mods are off: configure the source without writing, applied when mods are on."""
        self._configure(pin, alt_id, resource_types, source)
        if source is None:
            self._prune_quietly()
        return ApplyResult(alt_id, source or "official", [], unchanged=True, deferred=True)

    def _apply_other(
        self,
        target: str,
        source: str,
        log: LogFunc,
        progress: ProgressCallback | None,
        pin: Pin,
        create_backup: bool,
        *,
        untested: bool = True,
    ) -> ApplyResult:
        """Apply a generic choice in class 2, releasing the library lock for catalog generation and swaps."""
        if not source.startswith("mod:"):
            raise ServiceError("source_unsupported", source=source)
        record = self._record(source[4:])
        if record["resource_type"] != "other" or stored_target(record) != target:
            raise ServiceError("mod_target_mismatch", id=record["id"], alt=target)
        targets = self._game_files(target, "other", pin)
        resource_types = {core_of(path.name): core_of(path.name) for path in targets}
        if not profiles_mod.enabled(self.profiles.read()):
            return self._defer(pin, target, resource_types, source)
        kept_current: list[str] = []
        change = _ChoiceChange(self, pin, target, source)
        try:
            self._check_stopping(pin)
            change.configure(resource_types)
            with temporary_directory(prefix=devmode.LIBRARY_STAGING_PREFIX) as temporary:
                build_keys = {}
                placed = {"placed": True} if targets and self._catalog_parts(pin, targets) == set(targets) else {}
                replacements = self._cached_build(
                    self._paths(record),
                    targets,
                    pin,
                    lambda: self._install_direct(record, targets, Path(temporary), log, progress, pin, **placed),
                    build_keys,
                    **placed,
                )
                files = self._apply_prepared(
                    replacements,
                    source,
                    log,
                    progress,
                    pin,
                    build_keys=build_keys,
                    create_backup=create_backup,
                    kept_current=kept_current,
                    untested=untested,
                )
            self._configure(pin, target, resource_types, source)
            self._selection_error(pin, resource_types, None)
            for slot in resource_types:
                self._clear_marker(pin, slot)
            return ApplyResult(target, source, files, unchanged=not files, kept_current=bool(kept_current))
        except Exception as error:
            if not change.refused(error):
                self._selection_error(
                    pin,
                    resource_types,
                    error.to_json()
                    if isinstance(error, ServiceError)
                    else {
                        "code": "library_io_error" if isinstance(error, OSError) else "library_operation_failed",
                        "params": {"operation": "apply"},
                    },
                )
            raise
        finally:
            change.close()
            self._prune_quietly()

    def _catalog_parts(self, pin: Pin, targets: list[Path]) -> set[Path]:
        record = self._catalog_record(pin)
        if record["mode"] != MODE_CATALOG:
            return set()
        mapped = self._core_map(pin)
        groups: dict[str, list[Path]] = {}
        for path in targets:
            groups.setdefault(mapped.slot(core_of(path.name)), []).append(path)
        return {
            path
            for core, parts in groups.items()
            if set(parts) == set(self._spine_parts(core, pin)) and self._catalog_targets(pin, parts, record)
            for path in parts
        }

    def _apply_prepared(
        self,
        replacements: dict[Path, Path],
        source: str,
        log: LogFunc,
        progress: ProgressCallback | None,
        pin: Pin,
        *,
        build_keys: dict[Path, str],
        create_backup: bool,
        kept_current: list[str],
        untested: bool = True,
    ) -> list[Path]:
        """Commit a class 2 apply, holding the library lock for file writes and placement.

        Catalog generation and swaps release the library lock for foreground reads.
        """
        placed = self._catalog_parts(pin, list(replacements))
        files = {path: value for path, value in replacements.items() if path not in placed}
        written = []
        if files or not placed:
            written = self._commit(
                files,
                source,
                log,
                progress,
                pin,
                prune=False,
                build_keys=build_keys,
                create_backup=create_backup,
                kept_current=kept_current,
                untested=untested,
            )
        if placed:
            with self._catalog_transaction():
                redirects = self._place_entry(
                    pin, {path: value for path, value in replacements.items() if path in placed}, source, build_keys
                )
                if self._regenerate(pin, redirects):
                    written.extend(self._placed_path(pin, item) for item in redirects.values())
        return written

    @_serialized
    def restore(
        self,
        alt_id: str,
        log: LogFunc = no_log,
        resource_type: ResourceType | None = "portrait",
        pin: Pin | None = None,
        progress: ProgressCallback | None = None,
    ) -> ApplyResult:
        """Restore official bytes and drop the selected slots' configuration.

        Already-official files are only recorded. A memorial lobby's restore puts its prefab back too, when one of
        its cameras holds it (``memorial_lobby_camera.release``).

        Args:
            alt_id: alt key, or generic other:/other-set: target whose files are restored.
            log: Receives user-facing operation messages.
            resource_type: Slot kind to restore; None restores all kinds.
            pin: Game install and server the operation is fixed to; None uses the current install.
            progress: Receives restore progress; None disables reporting.
        """
        from .. import memorial_lobby_camera

        result = self._restore(alt_id, log, resource_type, pin, progress)
        if (
            resource_type in ("memorialLobby", None)
            and not alt_id.startswith(("other:", "other-set:"))
            and (memorial_lobby_camera.cameras(self, alt_id))
        ):
            memorial_lobby_camera.release(self, alt_id, self._current(pin), log, progress)
        return result

    def _restore(
        self,
        alt_id: str,
        log: LogFunc = no_log,
        resource_type: ResourceType | None = "portrait",
        pin: Pin | None = None,
        progress: ProgressCallback | None = None,
    ) -> ApplyResult:
        """Restore in class 2, holding the library lock for file writes and yielding during catalog publication."""
        pin = self._current(pin)
        config = self.profiles.read()
        targets = self._game_files(alt_id, resource_type, pin)
        if not targets:
            raise ServiceError("game_file_not_found", alt=alt_id)
        try:
            placed = self._catalog_parts(pin, targets)
            replacements = {path: self._official_for(path, pin) for path in targets if path not in placed}
            files = (
                self._commit(replacements, "official", log, progress=progress, pin=pin, prune=False)
                if replacements
                else []
            )
            if placed and profiles_mod.enabled(config):
                with self._catalog_transaction():
                    record = self._catalog_record(pin)
                    removed = [path for path in placed if path.name in record["redirects"]]
                    if removed:
                        mapped = self._core_map(pin)
                        self._regenerate(pin, {}, drop={mapped.slot(core_of(path.name)) for path in removed})
                        files.extend(removed)
            resource_types = {
                (core_of(path.name) if resource_type == "other" else resource_type_of_file(path.name)): core_of(
                    path.name
                )
                for path in targets
            }
            self._configure(pin, alt_id, resource_types, None)
        finally:
            self._prune_quietly()
        return ApplyResult(alt_id, "official", files, unchanged=not files)

    @_serialized
    def would_write(
        self,
        alt_id: str,
        source: str,
        resource_type: ResourceType | None = "portrait",
        pin: Pin | None = None,
        *,
        setting: bool = False,
    ) -> bool:
        """Estimate whether a source setting or explicit restore would write game files.

        Deferred settings and already-official restores only change configuration,
        allowing those calls while the classic UI is open.

        Args:
            alt_id: alt key or generic target identifying the destination files.
            source: Requested source; official checks file headers, while other sources follow switch intent.
            resource_type: Slot kind to inspect; None considers every applicable kind.
            pin: Game install and server the operation is fixed to; None uses the current install.
            setting: Whether this is a source setting deferred while mods are off, rather than an explicit restore.
        """
        pin = self._current(pin)
        on = profiles_mod.enabled(self.profiles.read())
        if setting and not on:
            return False
        if source != "official":
            return on
        view = self._view([pin], "student")
        targets = self._game_files(alt_id, resource_type, pin)
        placed = self._catalog_parts(pin, targets)
        if on and placed and any(path.name in self._catalog_record(pin)["redirects"] for path in placed):
            return True
        for path in targets:
            if path in placed:
                continue
            part = view.part(path, pin, resource_type_of_file(path.name) or "portrait")
            if not part.official:
                return True
        return False

    def _switch(
        self,
        pin: Pin,
        core: str,
        source: str,
        log: LogFunc = no_log,
        progress: ProgressCallback | None = None,
        use_built: bool = True,
        fraction: Callable[[float], None] | None = None,
        *,
        redirect_batch: dict[str, dict] | None = None,
        files_only: bool = False,
    ) -> list[Path]:
        """Write an entry internally: its core's parts in its own install switched to a source, and nothing else.

        The configuration stays. The write is from a built copy when one still fits; a mod made for the core is
        installed directly, another alt's mod adapted, another alt's files (in that same install) adapted.
        ``fraction``: told how far a costume build is and when the write starts (``mod_progress.Part``).

        A class 2 entry holds the library lock through its build and write or placement. Generation and swaps
        release it. A toggle collects placements for publication and yields between entries.
        """
        core = self._core_map(pin).slot(core)
        targets = self._spine_parts(core, pin)
        if not targets:
            raise ServiceError("game_file_not_found", alt=core)
        resource_type = self._resource_type(core, pin) or "portrait"
        redirect = not files_only and self._catalog_targets(pin, targets)
        if redirect:
            with self._catalog_transaction():
                if source == "official":
                    if redirect_batch is None:
                        self._regenerate(pin, {}, drop={core})
                        self._clear_marker(pin, core)
                    return []
                writes = [(pin, self._untested_entry(pin, core, targets), targets)]
                self._check_untested(writes)
                redirects = (
                    self._reusable_redirects(pin, core, targets, source, resource_type)
                    if use_built and redirect_batch is not None
                    else None
                )
                if redirects is None:
                    redirects = self._prepare_switch(
                        pin, core, source, log, progress, use_built, fraction, targets, resource_type, placed=True
                    )
                if redirect_batch is not None:
                    names = {item["placed"] for item in redirects.values()}
                    prior = {item["placed"] for name, item in redirect_batch.items() if name not in redirects}
                    if len(names) != len(redirects) or names & prior:
                        raise ServiceError("catalog_invalid", guard="ambiguous")
                    redirect_batch.update(redirects)
                else:
                    self._regenerate(pin, redirects)
                    self._clear_marker(pin, core)
                return [self._placed_path(pin, item) for item in redirects.values()]
        files = self._prepare_switch(pin, core, source, log, progress, use_built, fraction, targets, resource_type)
        self._clear_marker(pin, core)
        return files

    def _prepare_switch(
        self,
        pin: Pin,
        core: str,
        source: str,
        log: LogFunc,
        progress: ProgressCallback | None,
        use_built: bool,
        fraction: Callable[[float], None] | None,
        targets: list[Path],
        resource_type: str,
        *,
        placed: bool = False,
    ) -> list[Path] | dict[str, dict]:
        """Build and write or place one class 2 entry with the library lock held until the caller's next step."""
        options = {"placed": True} if placed else {}
        with temporary_directory(prefix=devmode.LIBRARY_STAGING_PREFIX) as temporary:
            work = Path(temporary)
            build_keys: dict[Path, str] = {}
            replacements = None
            if source == "official":
                replacements = {path: self._official_for(path, pin) for path in targets}
            elif use_built:
                replacements = self._built_replacements(pin, core, source, targets, build_keys, **options)
            if replacements is None:
                if source.startswith("mod:"):
                    record = self._record(source[4:])
                    if record["resource_type"] == "chibi" and any(
                        core_of(name) not in self._core_map(pin).slot_cores(core) for name in record["files"]
                    ):
                        raise ServiceError("mod_target_mismatch", id=record["id"], alt=core)
                    if record["resource_type"] in ("other", "chibi") or core_of(record["files"][0]) == core:
                        replacements = self._cached_build(
                            self._paths(record),
                            targets,
                            pin,
                            lambda: self._install_direct(record, targets, work, log, progress, pin, **options),
                            build_keys,
                            **options,
                        )
                    else:
                        sources = self._preview(record, pin)
                        replacements = self._cached_build(
                            sources,
                            targets,
                            pin,
                            lambda: self._stage_adapted(sources, targets, work / resource_type, log, pin, **options),
                            build_keys,
                            **options,
                        )
                elif source.startswith("alt:") and resource_type == "chibi":
                    inputs = self._switch_alt_sources(pin, source[4:], resource_type)
                    replacements = self._cached_build(
                        inputs,
                        targets,
                        pin,
                        lambda: self._stage_costume(
                            source[4:],
                            targets,
                            work / resource_type,
                            log,
                            pin,
                            fraction=fraction or _item_fraction(progress),
                            **options,
                        ),
                        build_keys,
                        builder=self._costume_builder(),
                        **options,
                    )
                elif source.startswith("alt:"):
                    official = self._switch_alt_sources(pin, source[4:], resource_type)
                    replacements = self._cached_build(
                        official,
                        targets,
                        pin,
                        lambda: self._stage_adapted(official, targets, work / resource_type, log, pin, **options),
                        build_keys,
                        **options,
                    )
                else:
                    raise ServiceError("source_unsupported", source=source)
            mod_progress.entered(fraction, "restore" if source == "official" else "write")
            if placed:
                return self._place_entry(pin, replacements, source, build_keys)
            return self._commit(replacements, source, log, progress, pin, prune=False, build_keys=build_keys)

    def _switch_alt_sources(self, pin: Pin, alt: str, resource_type: str) -> list[Path]:
        """Resolve the input files shared by a switch's alt build and its reuse check."""
        if resource_type == "chibi":
            return self._costume_source(alt, pin)[1]
        core = self._core_map(pin).core(alt, resource_type)
        sources = self._index(pin).get(core.lower(), []) if core else []
        if not sources:
            raise ServiceError("game_file_not_found", alt=alt)
        return [self._official_for(path, pin) for path in sources]
