"""The App's mod install plan and its build into staged copies of the game's parts.

The library plans which mod file goes to which part (``ModLibrary._plan``), stages copies of those parts, builds the
mod into the copies here, and writes the game itself only through its journaled commit. Upstream's
``core.mod_install`` stays as upstream ships it, for the classic UI and the CLI.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from bmpt.engine import (
    AnimCheckOptions,
    Bundle,
    CRCUtils,
    LogFunc,
    ParsedFilename,
    ProgressCallback,
    ReplaceAssetType,
    SaveOptions,
    SkelConvertOptions,
    no_log,
    t,
)
from ..core import devmode
from ..core.openfiles import temporary_directory
from .pointers import Pointer
from . import toggle_timing
from .bundle_crc import name_hash, target_crc, target_save_options
from .rebuild import rebuild
from .storage import trailing_bytes


class Action(StrEnum):
    """What the build does with one mod file (the values of upstream's ``InstallAction``)."""

    DIRECT_REPLACE = "direct_replace"  # the part's current release: written whole, re-saved for the CRC if needed
    UPDATE = "update"  # an older release or another build: its assets move into the parts
    NOT_FOUND = "not_found"  # no part takes it


@dataclass
class PlannedFile:
    """One mod file of a group. ``existing_path``: the part a direct replacement writes."""

    mod_path: Path
    parsed: ParsedFilename
    action: Action
    existing_path: Path | None = None
    need_crc_fix: bool = False
    stale_pointers: set[Pointer] = field(default_factory=set)


@dataclass
class PlannedGroup:
    """Mod files that build together, per name prefix and core. ``target_paths``: the parts an update writes."""

    prefix: str
    category: str | None
    core: str
    files: list[PlannedFile]
    target_paths: list[Path] = field(default_factory=list)


def backup_file(dst: Path, create_backup: bool, log: LogFunc = no_log) -> None:
    """Keep the classic adjacent backup before a library transaction writes.

    Args:
        dst: Existing game file copied to the adjacent .backup path.
        create_backup: Whether to make the copy; False leaves the filesystem untouched.
        log: Receives user-facing operation messages.
    """
    if create_backup:
        backup_path = dst.with_suffix(dst.suffix + ".backup")
        devmode.check_write(backup_path)
        shutil.copy2(dst, backup_path)
        log(t("log.file.backed_up", path=backup_path))


def _replace(source: Path, target: Path, log: LogFunc) -> bool:
    try:
        devmode.check_write(target)
        log(t("log.file.overwritten", path=target))
        shutil.copy2(source, target)
        return True
    except Exception as error:
        log(f"❌ {t('log.mod_install.replace_failed', path=target, error=error)}")
        return False


def matches_target_crc(source: Path, target: Path, *, official: Path | None = None) -> bool:
    """Check whether a file's bytes have the CRC required by the target.

    The library also writes a mod file whole
    over a part whose name differs from the mod file's (its CRC changed in a game update, or it matched by CAB), so
    the mod file's own name proves nothing about the part's.

    Args:
        source: File whose complete contents are hashed with CRC32.
        target: Bundle with a decimal CRC or catalog hash in its filename.
        official: Verified copy of a hash-named target. Without one, a target with
            a readable header and no trailing bytes supplies its CRC.
    """
    if official is None and name_hash(target.name) is not None and target.is_file() and trailing_bytes(target) == 0:
        official = target
    crc = target_crc(target.name, official)
    return crc is not None and CRCUtils.compute_crc32(source) == crc


def _direct(file: PlannedFile, save_options: SaveOptions, log: LogFunc) -> bool:
    """Copy the mod file over its part, or re-save it under the part's CRC first when the bytes do not match."""
    if not file.need_crc_fix or matches_target_crc(file.mod_path, file.existing_path):
        return _replace(file.mod_path, file.existing_path, log)
    with temporary_directory(prefix=devmode.LIBRARY_STAGING_PREFIX) as temporary:
        resaved = Path(temporary) / file.existing_path.name
        bundle = Bundle.load(file.mod_path, log)
        if bundle is None:
            log(f"❌ {t('message.load_failed')}: {file.mod_path.name}")
            return False
        options = target_save_options(replace(save_options, perform_crc=True), resaved.name, file.existing_path)
        ok, message = bundle.save(resaved, options)
        if not ok:
            log(f"❌ {t('log.file.save_failed', path=resaved, error=message)}")
            return False
        return _replace(resaved, file.existing_path, log)


def _build_group(
    group: PlannedGroup,
    output_dir: Path,
    asset_types: set[ReplaceAssetType],
    save_options: SaveOptions,
    spine_options: SkelConvertOptions | None,
    anim_check: AnimCheckOptions | None,
    log: LogFunc,
    baselines: list[Path] | None = None,
) -> list[tuple[str, str]]:
    direct = [file for file in group.files if file.action == Action.DIRECT_REPLACE]
    update = [file for file in group.files if file.action == Action.UPDATE]
    if not direct and not update:
        return []
    failures = []
    log("\n" + "-" * 50)
    log(t("log.mod_install.execute_group", core=group.core))
    for file in direct:
        if file.need_crc_fix:
            log(t("log.mod_install.crc_resave", filename=file.mod_path.name))
        if not _direct(file, save_options, log):
            failures.append((group.core, file.mod_path.name))
    if update:
        result = rebuild(
            [file.mod_path for file in update],
            group.target_paths,
            output_dir,
            asset_types,
            save_options,
            spine_options,
            skip_unchanged=True,
            match_strategy="cont_name_type",
            anim_check=anim_check,
            log=log,
            stale_pointers={file.mod_path: file.stale_pointers for file in update if file.stale_pointers},
            baselines=baselines,
        )
        if result.no_match:
            # A target taking no mod assets must retain its staged official bytes.
            for target in group.target_paths:
                log(f"  ⏭️ {t('log.mod_update.target_unchanged', name=target.name, count=0)}")
        elif not result.success:
            failures.append((group.core, result.message))
        elif result.all_unchanged:
            log(t("log.mod_install.already_installed", core=group.core))
        else:
            for pair in result.file_pairs:  # output: the built file; source: the staged part
                if not _replace(pair.output, pair.source, log):
                    failures.append((group.core, pair.source.name))
    return failures


@toggle_timing.stage("build_crc")
def install_staged(
    groups: list[PlannedGroup],
    output_dir: Path,
    asset_types: set[ReplaceAssetType],
    save_options: SaveOptions,
    spine_options: SkelConvertOptions | None = None,
    *,
    anim_check: AnimCheckOptions | None = None,
    log: LogFunc = no_log,
    progress: ProgressCallback | None = None,
    baselines: list[Path] | None = None,
) -> list[tuple[str, str]]:
    """Build groups sequentially into their staged target parts in place.

    Args:
        groups: Install plans referring to staged copies, never live game targets.
        output_dir: Scratch directory for update builds before copying them over staged parts.
        asset_types: Asset classes eligible for replacement during an update build.
        save_options: Bundle compression and CRC settings for saved output.
        spine_options: Skeleton conversion settings, or None for the rebuild defaults.
        anim_check: Animation safety checks, or None to disable them.
        log: Receives user-facing operation messages.
        progress: Receives (one-based group number, group count, core) before each group;
            None disables reporting.
        baselines: The official parts the mod was made from when that is another release (``rebuild``).

    Returns:
        Failures as (core, reason), including groups that raise during the build.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    failures: list[tuple[str, str]] = []
    for i, group in enumerate(groups, 1):
        if progress:
            progress(i, len(groups), group.core)
        try:
            failures.extend(
                _build_group(group, output_dir, asset_types, save_options, spine_options, anim_check, log, baselines)
            )
        except Exception as error:
            log(f"❌ {t('log.process_failed', error=error)}")
            failures.append((group.core, str(error)))
    return failures
