"""Game asset units and read-only integration checks against a local install."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from bmpt.core.errors import ServiceError
from bmpt.gameassets import AssetCache, AssetNotFound, GameAssets
from bmpt.gameassets import service, unity
from bmpt.gameassets.discovery import (
    bundle_paths,
    group_bundles,
    is_pointer_texture,
    is_prefab,
    is_texture,
    resource_version,
)
from bmpt.gameassets.layouts import export_layout, subtree
from bmpt.gameassets.spine import atlas_pages, extract_spine
from ba_modding_toolkit.searching import get_search_dirs
from texture_helpers import fake_texture

logger = logging.getLogger(__name__)
# reference files extracted earlier, only when named (BAMT_TEST_PROTOTYPE); they may come from a modded install
PROTOTYPE = Path(os.environ.get("BAMT_TEST_PROTOTYPE") or "/nonexistent/bamt-prototype")
# the real-install tests run only on an official game folder named by BAMT_TEST_GAME_DIR
GAME_DIR = Path(os.environ.get("BAMT_TEST_GAME_DIR") or "/nonexistent/bamt-real-game")
real_install = pytest.mark.skipif(not GAME_DIR.is_dir(), reason="No local game install")


def test_cache_lru_and_byte_budget(tmp_path):
    cache = AssetCache(root=tmp_path / "cache", max_bytes=6)
    cache.put("a", b"aaa")
    cache.put("b", b"bbb")
    assert cache.get("a") == b"aaa"
    cache.put("c", b"ccc")
    assert cache.get("b") is None
    assert cache.get("a") == b"aaa"
    assert cache.get("c") == b"ccc"
    assert cache.memory_bytes == 6
    cache.put("c", b"c")
    assert cache.memory_bytes == 4
    cache.put("oversize", b"1234567")
    assert cache.get("oversize") is None
    assert cache.memory_bytes == 4
    assert not (tmp_path / "cache").exists()


def test_cache_consent_switch_and_clear(tmp_path):
    root = tmp_path / "cache"
    version = "a" * 40
    cache = AssetCache(version, root=root, max_bytes=0)
    cache.put("before-consent", b"private")
    assert not root.exists()
    cache.allowed = True
    cache.put("light", b"light")
    assert (root / version).is_dir()
    assert cache.get("light") == b"light"
    cache.allowed = False
    cache.put("new", b"new")
    assert cache.get("light") is None
    assert len(list(root.rglob("*.cache"))) == 1
    cache.allowed = True
    assert cache.get("light") == b"light"
    cache.put("heavy", b"heavy", disk=False)
    assert cache.get("heavy", disk=False) is None
    assert cache.get("light", disk=False) is None
    assert len(list(root.rglob("*.cache"))) == 1
    assert cache.get("light", version="b" * 40) is None
    cache.allowed = False
    cache.clear()
    assert not root.exists()


def test_asset_disk_fallback_promotes_the_matching_version_without_touching_legacy(tmp_path):
    legacy = AssetCache("resource-version", root=tmp_path / "legacy", allowed=True)
    legacy.put("light", b"old asset")
    entry = legacy._path(legacy.resource_version, "light")
    os.utime(entry.parent, ns=(1_000_000_000, 1_000_000_000))
    stamps = (entry.stat().st_mtime_ns, entry.parent.stat().st_mtime_ns)
    cache = AssetCache(legacy.resource_version, root=tmp_path / "current", fallback=legacy.root)
    assert cache.get("light") is None
    assert not cache.has_disk_entries(cache.resource_version)
    cache.allowed = True
    assert cache.has_disk_entries(cache.resource_version)
    assert cache.get("light", version="another") is None
    assert cache.get("light", disk=False) is None
    assert cache.get("light") == b"old asset"
    assert cache._path(cache.resource_version, "light").read_bytes() == entry.read_bytes() == b"old asset"
    assert (entry.stat().st_mtime_ns, entry.parent.stat().st_mtime_ns) == stamps
    cache.clear()
    assert cache.get("light") is None
    assert entry.read_bytes() == b"old asset"


def test_cache_accounts_decoded_images_and_versions(tmp_path):
    cache = AssetCache(root=tmp_path, max_bytes=16)
    image = Image.new("RGBA", (2, 2))
    cache.put("image", image, disk=False)
    assert cache.memory_bytes == 16
    cache.put("same-key", b"a", version="one")
    assert cache.get("image", disk=False) is None
    cache.put("same-key", b"b", version="two")
    assert cache.get("same-key", version="one") == b"a"
    assert cache.get("same-key", version="two") == b"b"


def test_disk_cache_presence_requires_consent_and_the_current_resource_version(tmp_path):
    cache = AssetCache(root=tmp_path / "cache", allowed=True)
    cache.put("light", b"ui", version="old")
    cache.put("heavy", b"portrait", version="current", disk=False)
    assert not cache.has_disk_entries("current")
    cache.put("light", b"ui", version="current")
    assert cache.has_disk_entries("current")
    cache.allowed = False
    assert not cache.has_disk_entries("current")
    cache.allowed = True
    cache.clear()
    assert not cache.has_disk_entries("current")


def _version_folder(root, name, age, entries=1):
    folder = root / hashlib.sha1(name.encode()).hexdigest()
    folder.mkdir(parents=True)
    for index in range(entries):
        (folder / f"{index}.cache").write_bytes(b"old")
    stamp = time.time_ns() - age * 1_000_000_000
    os.utime(folder, ns=(stamp, stamp))
    return folder


def test_a_new_version_keeps_the_three_most_recently_used_disk_folders(tmp_path):
    root = tmp_path / "cache"
    oldest, older, recent = (
        _version_folder(root, name, age) for name, age in (("oldest", 300), ("older", 200), ("recent", 100))
    )
    global_version = _version_folder(root, "global", 400)
    previews = root / "previews"
    previews.mkdir()
    (previews / "entry.preview").write_bytes(b"preview")
    (root / ("f" * 40 + ".txt")).write_bytes(b"not a folder")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.cache").write_bytes(b"outside")
    link = root / ("e" * 40)
    link.symlink_to(outside, target_is_directory=True)
    cache = AssetCache("new", root=root, allowed=True)
    # Global stays in use beside Japan: reading it marks its folder recent.
    assert cache.get("0", version="global") is None
    (global_version / (hashlib.sha256(b"light").hexdigest() + ".cache")).write_bytes(b"global ui")
    stamp = time.time_ns() - 400 * 1_000_000_000
    os.utime(global_version, ns=(stamp, stamp))
    assert cache.get("light", version="global") == b"global ui"
    cache.put("light", b"new ui")
    new = root / hashlib.sha1(b"new").hexdigest()
    assert (new / (hashlib.sha256(b"light").hexdigest() + ".cache")).read_bytes() == b"new ui"
    assert sorted(path.name for path in root.iterdir()) == sorted(
        [new.name, global_version.name, recent.name, "previews", "f" * 40 + ".txt", "e" * 40]
    )
    assert not oldest.exists() and not older.exists()
    assert (previews / "entry.preview").read_bytes() == b"preview"
    assert (outside / "keep.cache").read_bytes() == b"outside" and link.is_symlink()


def test_only_a_new_versions_first_write_retires_folders(tmp_path):
    root = tmp_path / "cache"
    cache = AssetCache("current", root=root, allowed=True)
    cache.put("a", b"a")
    stale = [_version_folder(root, name, age) for name, age in (("one", 300), ("two", 200), ("three", 100))]
    cache.put("b", b"b")
    assert all(folder.is_dir() for folder in stale)
    # A version folder that already holds entries is not new, even in a fresh instance.
    AssetCache("current", root=root, allowed=True).put("c", b"c")
    assert all(folder.is_dir() for folder in stale)
    AssetCache("current", root=root, allowed=False).put("d", b"d", version="next")
    assert all(folder.is_dir() for folder in stale)


def test_an_old_cache_folder_that_cannot_be_removed_is_logged_and_skipped(tmp_path, monkeypatch, caplog):
    from bmpt.gameassets import cache as cache_module

    root = tmp_path / "cache"
    held, removable = (_version_folder(root, name, age) for name, age in (("held", 500), ("removable", 400)))
    kept = [_version_folder(root, name, age) for name, age in (("a", 200), ("b", 100))]
    remove = cache_module.shutil.rmtree

    def refuse(path, *args, **kwargs):
        if Path(path) == held:
            raise PermissionError("in use")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(cache_module.shutil, "rmtree", refuse)
    cache = AssetCache("new", root=root, allowed=True)
    with caplog.at_level(logging.WARNING, logger=cache_module.__name__):
        cache.put("light", b"new ui")
    assert cache.get("light") == b"new ui"
    assert held.is_dir() and not removable.exists() and all(folder.is_dir() for folder in kept)
    assert "Cannot remove the old asset cache folder " + held.name in caplog.text


def test_resource_version_catalog_and_listing(tmp_path):
    resources = tmp_path / "Resource"
    dirs = [resources / "GameData/Windows", resources / "Preload/Windows"]
    for directory in dirs:
        directory.mkdir(parents=True)
    (dirs[0] / "a.bundle").write_bytes(b"abc")
    initial = resource_version(dirs)
    assert initial == resource_version(list(reversed(dirs)))
    (dirs[1] / "b.bundle").write_bytes(b"x")
    assert resource_version(dirs) != initial
    (dirs[1] / "b.bundle").unlink()
    (dirs[0] / "a.bundle").write_bytes(b"abcd")
    assert resource_version(dirs) != initial
    catalog = tmp_path / "Catalog/Windows/catalog_Windows.hash"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b"catalog version")
    assert resource_version(dirs) == hashlib.sha1(b"catalog version").hexdigest()
    (dirs[0] / "a.bundle").write_bytes(b"changed")
    assert resource_version(dirs) == hashlib.sha1(b"catalog version").hexdigest()
    catalog.write_bytes(b"updated catalog")
    assert resource_version(dirs) != hashlib.sha1(b"catalog version").hexdigest()


def test_bundle_discovery_grouping_and_family_filters(tmp_path):
    names = [
        "assets-_mx-spinecharacters-hoshino_spr-_mxdependency-2024-11-18_000_assets_all_12.bundle",
        "assets-_mx-spinecharacters-hoshino_spr-_mxdependency-2024-11-18_001_assets_all_34.bundle",
        "assets-_mx-spinelobbies-hoshino_home-textures-2024-11-18_assets_all_56.bundle",
        "assets-_mx-spinelobbies-hoshino_home-textassets-2024-11-18_assets_all_78.bundle",
    ]
    for name in names:
        (tmp_path / name).touch()
    (tmp_path / "ignored.backup").touch()
    (tmp_path / "directory.bundle").mkdir()
    paths = bundle_paths([tmp_path])
    assert len(paths) == 4
    assert len(group_bundles(paths, "spinecharacters")["hoshino_spr"]) == 2
    assert len(group_bundles(paths, "spinelobbies")["hoshino_home"]) == 2
    for prefix in (
        "uis-00_images-_mxload-",
        "uis-00_images-formation-_mxload-",
        "prologdepengroup-assets-_mx-addressableasset-uis-_mxprolog-",
        "prologgroup-assets-_mx-addressableasset-uis-00_images-imagefont-",
        "uis-01_common-09_popupimage-",
        "uis-01_common-13_campaignimage-",
    ):
        assert is_texture(Path(prefix + "2024-11-18.bundle"))
    assert not is_texture(Path(names[0]))
    assert not is_texture(Path("uis-01_common-14_charactercollect-_mxload-2024-11-18.bundle"))
    assert is_prefab(Path("prologdepengroup-assets-_mx-addressableasset-ui-_mxprolog-example.bundle"))
    assert not is_prefab(Path("uis-00_images-_mxload-example.bundle"))
    assert is_prefab(Path("ui-tooltip-_mxload-prefabs-2026-04-06_assets_all_1520611205.bundle"))


def test_lazy_construction_and_missing_game(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Construction must not build indexes or load bundles")

    monkeypatch.setattr(service, "bundle_paths", forbidden)
    monkeypatch.setattr(service, "resource_version", forbidden)
    monkeypatch.setattr(unity.Bundle, "load", forbidden)
    GameAssets([tmp_path], AssetCache(root=tmp_path / "cache"))
    for directories in ([], [tmp_path / "absent"]):
        with pytest.raises(ServiceError) as error:
            GameAssets(directories, AssetCache(root=tmp_path))
        assert error.value.code == "game_not_found"


def test_concurrent_index_computed_once(tmp_path, monkeypatch):
    (tmp_path / "uis-atlas-common.bundle").touch()
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache"))
    barrier = threading.Barrier(8)
    calls = []

    def scan(paths):
        calls.append(1)
        time.sleep(0.02)
        return {
            "sprites": {"Common": {"Back": {"x": 0, "y": 0, "width": 10, "height": 10}}},
            "images": {"Common": {"bundle": paths[0].name, "cab": "CAB", "pid": 1, "name": "Common"}},
            "names": {"CAB:2": "Common"},
        }

    monkeypatch.setattr(game, "_scan_atlases", scan)

    def request(_):
        barrier.wait()
        return game.atlases()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(request, range(8)))
    assert len(calls) == 1
    results[0]["Common"]["Back"]["width"] = 0
    assert game.atlases()["Common"]["Back"]["width"] == 10


def test_bundle_load_and_reads_serialized_by_path(tmp_path, monkeypatch):
    active = 0
    maximum = 0
    guard = threading.Lock()

    def load(path, log):
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
        return SimpleNamespace(env=object())

    monkeypatch.setattr(unity.Bundle, "load", load)

    def read(_):
        nonlocal active
        with unity.open_bundle(tmp_path / "same.bundle"):
            time.sleep(0.005)
            with guard:
                active -= 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(read, range(8)))
    assert maximum == 1


class _Object:
    def __init__(self, kind, pid, cab, name="", tree=None, data=None, externals=()):
        self.type = SimpleNamespace(name=kind)
        self.path_id = pid
        self.assets_file = SimpleNamespace(name=cab, externals=[SimpleNamespace(path=p) for p in externals])
        self._name, self._tree, self._data = name, tree, data
        self.reads = 0

    def peek_name(self):
        return self._name

    def read_typetree(self):
        return self._tree

    def read(self):
        self.reads += 1
        return self._data


def _fake_prefab(
    nodes: dict[int, tuple[str, int]], behaviours: list[tuple[int, int, str, dict]], inactive: tuple[int, ...] = ()
) -> SimpleNamespace:
    """A prefab environment: nodes by GameObject path id as (name, parent's path id or 0), each with its Transform
    at path id + 1000; behaviours as (path id, node, script class, serialized fields)."""
    objects, transforms = [], {}
    for gid, (name, parent) in nodes.items():
        objects.append(
            _Object("GameObject", gid, "CAB-ui", data=SimpleNamespace(m_Name=name, m_IsActive=gid not in inactive))
        )
        transforms[gid] = SimpleNamespace(
            m_GameObject=SimpleNamespace(path_id=gid),
            m_LocalRotation=SimpleNamespace(z=0.0, w=1.0),
            m_LocalPosition=SimpleNamespace(x=0.0, y=0.0),
            m_LocalScale=SimpleNamespace(x=1.0, y=1.0),
            m_Father=SimpleNamespace(path_id=parent and parent + 1000),
            m_Children=[],
        )
    for gid, (name, parent) in nodes.items():
        if parent:
            transforms[parent].m_Children.append(SimpleNamespace(read=lambda t=transforms[gid]: t))
        objects.append(_Object("Transform", gid + 1000, "CAB-ui", data=transforms[gid]))
    scripts = {}
    for pid, gid, cls, fields in behaviours:
        objects.append(
            _Object(
                "MonoBehaviour",
                pid,
                "CAB-ui",
                tree={
                    "m_GameObject": {"m_FileID": 0, "m_PathID": gid},
                    "m_Enabled": 1,
                    "m_Script": {"m_FileID": 0, "m_PathID": scripts.setdefault(cls, 2000 + len(scripts))},
                    "m_Name": "",
                    **fields,
                },
            )
        )
    objects += [
        _Object("MonoScript", pid, "CAB-ui", data=SimpleNamespace(m_ClassName=cls)) for cls, pid in scripts.items()
    ]
    return SimpleNamespace(objects=objects)


def _without_states(node: dict) -> dict:
    """A layout without the state controllers' "states", the export format before layout-v2."""
    result = dict(node, widgets=[{k: v for k, v in w.items() if k != "states"} for w in node["widgets"]])
    if "children" in node:
        result["children"] = [_without_states(child) for child in node["children"]]
    return result


def _pointer(pid: int, fid: int = 0) -> dict:
    return {"m_FileID": fid, "m_PathID": pid}


def test_layout_exports_state_controller_nodes():
    """The game's buttons have no NGUI button colours: a locked or disabled button is a node of its own that a
    controller shows instead of the normal one (the lobby's bottom menu: Able, and Disable with the icon tinted
    #797979). The export names each controller field's node by its path below the controller's node."""
    nodes = {
        1: ("Root", 0),
        2: ("Craft", 1),
        3: ("Label", 2),
        4: ("Able", 2),
        5: ("Disable", 2),
        6: ("Icon", 5),
        7: ("Lock", 5),
        8: ("BlockEntry", 2),
        9: ("Other", 1),
        10: ("Entry", 1),
        11: ("Locked", 10),
        12: ("Cover", 11),
    }
    grey = 121 / 255
    behaviours = [
        (
            100,
            2,
            "OpenConditionButtonController",
            {
                "contentType": 7,
                "prohibitionType": 0,
                "Enable": _pointer(4),
                "Disable": _pointer(5),
                "Prohibited": _pointer(8),
                "CallCheckInEnable": 0,
                "PrefsKeyPrefix": "",
            },
        ),
        (
            101,
            6,
            "UISprite",
            {
                "mSpriteName": "Common_Icon_Craft",
                "mAtlas": _pointer(0),
                "mType": 0,
                "mFlip": 0,
                "mWidth": 120,
                "mHeight": 120,
                "mColor": {"r": grey, "g": grey, "b": grey, "a": 1.0},
            },
        ),
        # a component pointer resolves to its node, also when the component is read after the controller; a node
        # outside the controller's, an external pointer and an unset one give None
        (
            102,
            10,
            "ButtonActivator",
            {
                "activeObject": _pointer(12),
                "inactiveObject": _pointer(9),
                "button": _pointer(103),
                "contentsLockObject": _pointer(0),
            },
        ),
        (103, 10, "MXButton", {"PlaySound": 1, "onClick": [], "label": _pointer(0)}),
        (104, 1, "UIButtonEnableSwitch", {"enableButton": _pointer(1004), "disableButton": _pointer(5, fid=1)}),
    ]
    tree = export_layout(_fake_prefab(nodes, behaviours, inactive=(5, 8)), "Root", {})
    assert json.loads(json.dumps(tree)) == tree
    craft = subtree(tree, "Craft")
    assert craft["widgets"] == [
        {
            "className": "OpenConditionButtonController",
            "states": {"Enable": "Able", "Disable": "Disable", "Prohibited": "BlockEntry"},
        }
    ]
    disabled = subtree(craft, craft["widgets"][0]["states"]["Disable"])
    assert not disabled["active"] and subtree(craft, "Able")["active"]
    icon = subtree(disabled, "Icon")["widgets"][0]
    assert (icon["spriteName"], icon["color"]) == ("Common_Icon_Craft", "#797979/1.00")
    activator, button = subtree(tree, "Entry")["widgets"]
    assert activator["states"] == {
        "activeObject": "Locked/Cover",
        "inactiveObject": None,
        "button": "",
        "contentsLockObject": None,
    }
    assert button == {"className": "MXButton"}
    assert tree["widgets"][0]["states"] == {"enableButton": "Craft/Able", "disableButton": None}
    assert _without_states(tree)["widgets"] == [{"className": "UIButtonEnableSwitch"}]


def test_layout_cache_key_carries_the_export_format(tmp_path, monkeypatch):
    """A layout cached in the format before the state controllers ("layout/") is exported again under its new key;
    the old entry and every other cached entry stay."""
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=True))
    version = game.cache_version
    stale = json.dumps({"name": "Root", "widgets": [{"className": "OpenConditionButtonController"}]}).encode()
    game.cache.put(service._SCHEMA + "layout/Root", stale, version=version)
    game.cache.put(service._SCHEMA + "atlases", b"{}", version=version)
    fresh = {
        "name": "Root",
        "active": True,
        "widgets": [
            {
                "className": "OpenConditionButtonController",
                "states": {"Enable": "Able", "Disable": "Disable", "Prohibited": None},
            }
        ],
    }
    exports = []

    @contextmanager
    def open_fake(path):
        yield SimpleNamespace(objects=[])

    def export(env, root, names):
        exports.append(root)
        return fresh

    monkeypatch.setattr(service, "open_bundle", open_fake)
    monkeypatch.setattr(service, "export_layout", export)
    monkeypatch.setattr(GameAssets, "_prefab_bundle", lambda self, root: tmp_path / "prefab.bundle")
    monkeypatch.setattr(GameAssets, "_index", lambda self, key, build, **kwargs: {})
    monkeypatch.setattr(GameAssets, "_atlas_index", lambda self: {"names": {}})
    monkeypatch.setattr(GameAssets, "_texture_index", lambda self: {"names": {}})
    assert game.layout("Root") == fresh and exports == ["Root"]
    # a new memory cache: what it finds is on disk
    warm = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=True))
    assert warm.layout("Root", "") == fresh and exports == ["Root"]
    assert warm.cache.get(service._SCHEMA + "layout/Root", version=version) == stale
    assert warm.cache.get(service._SCHEMA + "atlases", version=version) == b"{}"


def test_equal_resource_versions_do_not_share_install_indexes_or_late_results(tmp_path):
    cache = AssetCache(root=tmp_path / "cache", allowed=True)
    games = []
    for region in ("global", "japan"):
        folder = tmp_path / region
        folder.mkdir()
        (folder / "same.bundle").write_bytes(b"same size")
        games.append(GameAssets([folder], cache))
    global_game, japan_game = games
    assert global_game.resource_version == japan_game.resource_version
    assert global_game.cache_version != japan_game.cache_version
    for game, region in zip(games, ("global", "japan")):
        assert game._index("test-paths", lambda: [region]) == [region]
        assert game._preview_bytes("test-preview", lambda: region.encode()) == region.encode()
    # A retained old request can finish after the new install is selected.
    assert global_game._cached("late", lambda: b"global") == b"global"
    assert japan_game._cached("late", lambda: b"japan") == b"japan"
    for game, region in zip(games, ("global", "japan")):
        warm = GameAssets(game.resource_dirs, AssetCache(root=cache.root, allowed=True))
        assert warm._index("test-paths", lambda: pytest.fail("disk index was not reused")) == [region]
        assert warm._cached("late", lambda: pytest.fail("disk bytes were not reused")) == region.encode()


def test_external_atlas_crop_orientation_and_decode_once(tmp_path, monkeypatch):
    original, relocated = tmp_path / "original", tmp_path / "relocated"
    for directory in (original, relocated):
        directory.mkdir()
        (directory / "uis-atlas-first.bundle").touch()
        (directory / "uis-atlas-second.bundle").touch()
    first, second = original / "uis-atlas-first.bundle", original / "uis-atlas-second.bundle"
    atlas = _Object(
        "MonoBehaviour",
        1,
        "CAB-atlas",
        externals=["archive:/CAB-texture"],
        tree={
            "m_Name": "Test",
            "mSprites": [
                {"name": "top", "x": 1, "y": 0, "width": 1, "height": 1},
                {"name": "bottom", "x": 1, "y": 1, "width": 1, "height": 1},
                {"name": "left", "x": 0, "y": 0, "width": 1, "height": 1},
            ],
            "material": {"m_FileID": 1, "m_PathID": 2},
        },
    )
    material = _Object(
        "Material",
        2,
        "CAB-texture",
        tree={"m_SavedProperties": {"m_TexEnvs": [("_MainTex", {"m_Texture": {"m_FileID": 0, "m_PathID": 3}})]}},
    )
    image = Image.new("RGBA", (2, 2), "blue")
    image.putpixel((1, 0), (255, 0, 0, 255))
    texture = _Object("Texture2D", 3, "CAB-texture", name="Test", data=fake_texture(image))
    envs = {first: SimpleNamespace(objects=[atlas]), second: SimpleNamespace(objects=[material, texture])}
    envs.update({relocated / path.name: env for path, env in list(envs.items())})
    loads = []

    @contextmanager
    def open_fake(path):
        loads.append(path)
        yield envs[path]

    monkeypatch.setattr(service, "open_bundle", open_fake)
    game = GameAssets([original], AssetCache(root=tmp_path / "cache", allowed=True))
    assert Image.open(BytesIO(game.sprite_png("Test", "top"))).getpixel((0, 0)) == (255, 0, 0, 255)
    assert Image.open(BytesIO(game.sprite_png("Test", "bottom"))).getpixel((0, 0)) == (0, 0, 255, 255)
    assert texture.reads == 1
    assert game.atlases()["Test"]["top"]["paddingBottom"] == 0
    # Disk indexes locate bundles in the current install after relocation.
    moved = GameAssets([relocated], AssetCache(root=tmp_path / "cache", allowed=True))
    assert moved.resource_version == game.resource_version
    assert Image.open(BytesIO(moved.sprite_png("Test", "left"))).getpixel((0, 0)) == (0, 0, 255, 255)
    assert loads[-1] == relocated / second.name


@pytest.fixture(
    params=["", "GameData/Windows", "BlueArchive_Data/StreamingAssets/PUB/Resource/Preload/Windows"],
    ids=["flat", "resource", "install"],
)
def atlas_source(tmp_path, monkeypatch, request):
    game_root = tmp_path / "game"
    directory = game_root / request.param
    directory.mkdir(parents=True)
    catalog = game_root / "Catalog/Windows/catalog_Windows.hash"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b"unchanged catalog")
    atlas_path, image_path = [directory / f"uis-atlas-{name}.bundle" for name in ("atlas", "image")]
    atlas_path.write_bytes(b"atlas")
    image_path.write_bytes(b"blue")
    atlas = _Object(
        "MonoBehaviour",
        1,
        "CAB-atlas",
        externals=["CAB-image"],
        tree={
            "m_Name": "Common",
            "mSprites": [{"name": "Back", "width": 1, "height": 1}],
            "material": {"m_FileID": 1, "m_PathID": 2},
        },
    )
    material = _Object(
        "Material",
        2,
        "CAB-image",
        tree={"m_SavedProperties": {"m_TexEnvs": [("_MainTex", {"m_Texture": {"m_PathID": 3}})]}},
    )
    loads = []

    @contextmanager
    def open_fake(path):
        loads.append(path)
        if path == atlas_path:
            yield SimpleNamespace(objects=[atlas])
        else:
            image = Image.new("RGBA", (1, 1), path.read_text().strip())
            texture = _Object("Texture2D", 3, "CAB-image", name="Common", data=fake_texture(image))
            yield SimpleNamespace(objects=[material, texture])

    monkeypatch.setattr(service, "open_bundle", open_fake)
    root = tmp_path / "cache"

    def game():
        return GameAssets(get_search_dirs(game_root), AssetCache(root=root, allowed=True))

    return SimpleNamespace(
        game=game, directory=directory, atlas=atlas_path, image=image_path, loads=loads, root=root, atlas_object=atlas
    )


def test_atlas_cache_recovers_from_missing_bundles_and_legacy_empty_index(atlas_source, caplog):
    source = atlas_source
    game = source.game()
    version = game.resource_version
    game.cache.put(service._SCHEMA + "atlases", b'{"sprites":{},"images":{},"names":{}}', version=game.cache_version)
    source.atlas.unlink()
    source.image.unlink()
    with pytest.raises(AssetNotFound, match="No UI atlas bundles"):
        game.atlases()
    assert "Cannot build UI atlas index" in caplog.text
    # Add every UI bundle after an earlier small sandbox, without changing its catalog or service instance.
    source.atlas.write_bytes(b"atlas")
    source.image.write_bytes(b"blue")
    assert "Back" in game.atlases()["Common"]
    assert game.resource_version == version
    source.loads.clear()
    assert source.game().atlases() == game.atlases()
    assert not source.loads, "a complete index survives a fresh memory cache"


def test_partial_atlas_index_is_not_cached_and_retries_when_texture_arrives(atlas_source, caplog):
    source = atlas_source
    game = source.game()
    source.image.unlink()
    with pytest.raises(ValueError, match="no texture"):
        game.atlases()
    assert "no texture" in caplog.text
    assert not source.root.exists()
    source.image.write_bytes(b"blue")
    assert game.atlases()["Common"]["Back"]["width"] == 1


@pytest.mark.parametrize("pointer, cause", [(99, "Missing UI atlas replacement"), (1, "replacement cycle")])
def test_unresolved_atlas_replacements_are_not_cached(atlas_source, pointer, cause):
    source = atlas_source
    source.atlas_object._tree["mReplacement"] = {"m_PathID": pointer}
    with pytest.raises(AssetNotFound, match=cause):
        source.game().atlases()
    assert not source.root.exists()


def test_empty_atlas_scan_is_not_cached(atlas_source):
    source = atlas_source
    source.atlas_object._tree["mSprites"] = []
    with pytest.raises(ValueError, match="no sprites"):
        source.game().atlases()
    assert not source.root.exists()


def test_atlas_cache_tracks_bundle_replacement_and_removal(atlas_source):
    source = atlas_source
    game = source.game()
    version = game.resource_version
    assert Image.open(BytesIO(game.sprite_png("Common", "Back"))).getpixel((0, 0)) == (0, 0, 255, 255)
    stat = source.image.stat()
    replacement = source.directory / "new-image"
    replacement.write_bytes(b"red ")
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    replacement.replace(source.image)
    assert game.resource_version == version
    assert Image.open(BytesIO(game.sprite_png("Common", "Back"))).getpixel((0, 0)) == (255, 0, 0, 255)
    source.image.unlink()
    with pytest.raises(ValueError, match="no texture"):
        game.atlases()
    # A second instance sharing the disk cache must also check the current inventory.
    with pytest.raises(ValueError, match="no texture"):
        source.game().atlases()


def test_cached_sprites_reuse_inventory_across_concurrent_requests(atlas_source, monkeypatch):
    source = atlas_source
    game = source.game()
    scans = []
    discover = service.bundle_paths

    def count(directories):
        scans.append(1)
        return discover(directories)

    monkeypatch.setattr(service, "bundle_paths", count)
    expected = game.sprite_png("Common", "Back")
    source.loads.clear()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: game.sprite_png("Common", "Back"), range(12))) == [expected] * 12
    assert len(scans) == 1, "warm sprite validation must not enumerate all game bundles"
    assert not source.loads, "warm sprites must retain the original image decode"


def test_atlas_in_place_change_does_not_require_inventory_scan(atlas_source, monkeypatch):
    source = atlas_source
    game = source.game()
    assert Image.open(BytesIO(game.sprite_png("Common", "Back"))).getpixel((0, 0)) == (0, 0, 255, 255)
    before = source.directory.stat()
    stamp = source.image.stat()
    source.image.write_bytes(b"red ")
    os.utime(source.image, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert source.directory.stat().st_mtime_ns == before.st_mtime_ns

    def forbidden(*args):
        pytest.fail("an in-place edit must revalidate known atlases without enumerating unrelated bundles")

    monkeypatch.setattr(service, "bundle_paths", forbidden)
    assert Image.open(BytesIO(game.sprite_png("Common", "Back"))).getpixel((0, 0)) == (255, 0, 0, 255)


def test_atlas_inventory_does_not_publish_directory_changes_during_discovery(atlas_source, monkeypatch):
    source = atlas_source
    game = source.game()
    discover = service.bundle_paths
    scans = []

    def changed(directories):
        result = discover(directories)
        scans.append(1)
        (source.directory / f"download-{len(scans)}.partial").write_bytes(b"download")
        return result

    monkeypatch.setattr(service, "bundle_paths", changed)
    with pytest.raises(AssetNotFound, match="changed during discovery"):
        game.atlases()
    assert len(scans) == 2
    assert not source.root.exists()
    monkeypatch.setattr(service, "bundle_paths", discover)
    assert "Back" in game.atlases()["Common"]


@pytest.mark.parametrize("alias_name", ["Extra", "Common"])
def test_atlas_inventory_addition_invalidates_a_complete_index(atlas_source, monkeypatch, alias_name):
    source = atlas_source
    game = source.game()
    assert set(game.atlases()) == {"Common"}
    version = game.resource_version
    added = source.directory / "uis-atlas-extra.bundle"
    added.write_bytes(b"extra")
    alias = _Object(
        "MonoBehaviour",
        1,
        "CAB-extra",
        externals=["CAB-atlas"],
        tree={"m_Name": alias_name, "mSprites": [], "mReplacement": {"m_FileID": 1, "m_PathID": 1}},
    )
    original = service.open_bundle

    @contextmanager
    def open_fake(path):
        if path == added:
            yield SimpleNamespace(objects=[alias])
        else:
            with original(path) as env:
                yield env

    monkeypatch.setattr(service, "open_bundle", open_fake)
    assert game.resource_version == version
    assert game.atlases()[alias_name] == game.atlases()["Common"]
    assert set(source.game().atlases()) == {"Common", alias_name}


@pytest.mark.parametrize("failure", [OSError("unreadable bundle"), ServiceError("dev_path_outside", path="bundle")])
def test_atlas_scan_failures_are_logged_and_not_cached(atlas_source, monkeypatch, caplog, failure):
    source = atlas_source
    game = source.game()
    scan = game._scan_atlases

    def fail(paths):
        raise failure

    monkeypatch.setattr(game, "_scan_atlases", fail)
    with pytest.raises(type(failure)):
        game.atlases()
    assert "Cannot build UI atlas index" in caplog.text
    assert not source.root.exists()
    monkeypatch.setattr(game, "_scan_atlases", scan)
    assert game.atlases()["Common"]


def test_atlas_changes_during_scan_are_not_cached(atlas_source, monkeypatch):
    source = atlas_source
    game = source.game()
    scan = game._scan_atlases

    def change(paths):
        result = scan(paths)
        source.image.write_bytes(b"red ")
        return result

    monkeypatch.setattr(game, "_scan_atlases", change)
    with pytest.raises(AssetNotFound, match="changed during indexing"):
        game.atlases()
    assert not source.root.exists()
    monkeypatch.setattr(game, "_scan_atlases", scan)
    assert game.atlases()["Common"]


@pytest.mark.parametrize(
    "data",
    [
        b"{}",
        b'{"sprites":{},"images":{},"names":{}}',
        b"broken JSON",
        b'{"sprites":{"Common":{"Back":{}}},"images":{},"names":{"CAB:1":"Common"}}',
        b'{"sprites":{"Common":{"Back":{}}},"images":{},"names":{"CAB:1":"Missing"}}',
    ],
)
def test_invalid_atlas_cache_entries_are_rebuilt(atlas_source, caplog, data):
    source = atlas_source
    expected = source.game().atlases()
    (cached,) = source.root.rglob("*.cache")
    cached.write_bytes(data)
    source.loads.clear()
    assert source.game().atlases() == expected
    assert source.loads
    assert "Rebuilding invalid UI atlas index" in caplog.text


POINTER_BUNDLES = (
    "assets-_mx-uis-glpc_cursor-_mxdependency-textures-2026-10-13_assets_all_4004527728.bundle",
    "assets-_mx-uis-_mxcommon-_mxdependency-textures-2026-04-06_assets_all_3563113514.bundle",
    "assets-_mx-effectsfreezed-texture-_mxdependency-2024-11-18_001_assets_all_3681797415.bundle",
    "prologdepengroup-assets-_mx-effectsfreezed-texture-_mxprolog-2024-11-18_assets_all_1621163271.bundle",
)


def test_pointer_texture_families():
    for name in POINTER_BUNDLES:
        assert is_pointer_texture(Path(name))
        # an index of their own: the UI texture index (and its listing) stays as it was
        assert not is_texture(Path(name))
    for name in (
        "assets-_mx-characters-ch0305-_mxdependency-textures-2026-04-06_assets_all_4018753285.bundle",
        "uis-00_images-_mxload-2024-11-18.bundle",
        "assets-_mx-effectsfreezed-material-_mxdependency-1.bundle",
    ):
        assert not is_pointer_texture(Path(name))


def test_texture_route_falls_back_to_the_pointer_textures(tmp_path, monkeypatch):
    ui, cursor, fx = (tmp_path / name for name in ("uis-00_images-_mxload-2024-11-18.bundle", *POINTER_BUNDLES[::2]))
    for path in (ui, cursor, fx):
        path.touch()
    pointer = Image.new("RGBA", (4, 4), (0, 128, 255, 255))
    envs = {
        ui: SimpleNamespace(
            objects=[
                _Object(
                    "Texture2D",
                    1,
                    "CAB-ui",
                    name="UITex_BGBlueLight",
                    data=fake_texture(Image.new("RGBA", (2, 2), "white")),
                )
            ]
        ),
        cursor: SimpleNamespace(
            objects=[_Object("Texture2D", 1, "CAB-cursor", name="PCIcon_MousePoint", data=fake_texture(pointer))]
        ),
        fx: SimpleNamespace(
            objects=[
                _Object(
                    "Texture2D",
                    7,
                    "CAB-fx",
                    name="FX_TEX_Trail_03",
                    data=fake_texture(Image.new("RGBA", (8, 2), "red")),
                )
            ]
        ),
    }

    @contextmanager
    def open_fake(path):
        yield envs[path]

    monkeypatch.setattr(service, "open_bundle", open_fake)
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=True))
    assert game.textures() == ["UITex_BGBlueLight"]
    assert Image.open(BytesIO(game.texture_png("PCIcon_MousePoint"))).getpixel((1, 1)) == (0, 128, 255, 255)
    assert Image.open(BytesIO(game.texture_png("FX_TEX_Trail_03"))).size == (8, 2)
    assert Image.open(BytesIO(game.texture_png("UITex_BGBlueLight"))).size == (2, 2)
    with pytest.raises(AssetNotFound):
        game.texture_png("Cursor_404")
    # light assets: the pointer index and its PNGs may be kept on disk with consent
    fresh = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=True))
    envs.clear()
    assert Image.open(BytesIO(fresh.texture_png("PCIcon_MousePoint"))).size == (4, 4)


def test_collection_art_names():
    # backgrounds named after a scenario background (CostumeExcel's CollectionBGTexturePath, e.g. Junko (New Year))
    for name in (
        "BG_Abydos_Collection",
        "BG_NewYearFestival2",
        "BG_WaterFall",
        "BG_Hyakkiyako_Collection_kr",
        "Student_Portrait_CH0192_Collection",
    ):
        assert service.is_collection_art(name)
    for name in ("NPC_Portrait_Arona_Collection", "Student_Portrait_CH0192", "UITex_BGPoliLight_1"):
        assert not service.is_collection_art(name)


def test_collection_backgrounds_without_the_collection_suffix(tmp_path, monkeypatch):
    collect = tmp_path / "uis-01_common-14_charactercollect-_mxload-2024-11-18_000_assets_all_1238120891.bundle"
    scenario = tmp_path / "uis-03_scenario-01_background-_mxload-2024-11-18_assets_all_3187232994.bundle"
    for path in (collect, scenario):
        path.touch()

    def texture(pid, name, color):
        return _Object("Texture2D", pid, "CAB-collect", name=name, data=fake_texture(Image.new("RGB", (4, 3), color)))

    envs = {
        collect: SimpleNamespace(
            objects=[
                texture(1, "BG_Abydos_Collection", "white"),
                texture(2, "BG_NewYearFestival2", "red"),
                texture(3, "Student_Portrait_CH0192_Collection", "blue"),
                texture(4, "NPC_Portrait_Arona_Collection", "black"),
            ]
        ),
        scenario: SimpleNamespace(objects=[_Object("Texture2D", 1, "CAB-scenario", name="BG_ScenarioOnly")]),
    }

    @contextmanager
    def open_fake(path):
        yield envs[path]

    monkeypatch.setattr(service, "open_bundle", open_fake)
    cache = AssetCache(root=tmp_path / "cache", allowed=True)
    game = GameAssets([tmp_path], cache)
    assert game.collection_names() == {
        "background": ["BG_Abydos_Collection", "BG_NewYearFestival2"],
        "portrait": ["Student_Portrait_CH0192_Collection"],
    }
    data, mime = game.collection_bg("BG_NewYearFestival2")
    assert mime == "image/png"
    assert Image.open(BytesIO(data)).getpixel((0, 0))[:3] == (255, 0, 0)
    # the routes' prefix checks: only backgrounds as backgrounds, only portraits as portraits
    for call in (
        lambda: game.collection_bg("Student_Portrait_CH0192_Collection"),
        lambda: game.collection_portrait("BG_NewYearFestival2"),
        lambda: game.collection_bg("BG_ScenarioOnly"),
        lambda: game.collection_portrait("NPC_Portrait_Arona_Collection"),
    ):
        with pytest.raises(AssetNotFound):
            call()
    # heavy art: neither the index nor the image reaches the disk, even with consent
    assert not cache.root.exists()


def test_loading_screen_prefab_hints():
    # UILoading lives in Resources/UI, which the prefab scan has to reach after a game update renames the bundle
    assert is_prefab(Path("prologgroup-assets-_mx-resources-ui-_mxprolog-2026-04-13_assets_all_2006567787.bundle"))
    assert not is_prefab(Path("prologgroup-assets-_mx-resources-excel-_mxprolog-2026-04-13_assets_all_1.bundle"))
    assert service.PREFAB_HINTS["UILoading"].startswith("prologgroup-assets-_mx-resources-ui-")
    assert is_prefab(Path(service.PREFAB_HINTS["UILoading"]))
    assert is_prefab(Path(service.PREFAB_HINTS["UIRepeater"]))
    assert is_prefab(Path(service.PREFAB_HINTS["UIRatioNoticePopup"]))  # the loading ring of a still being made


def test_lobby_prefab_hint():
    # the lobby's bottom menu (the greyed navigation's look) is read without the scan of every prefab bundle
    assert is_prefab(Path(service.PREFAB_HINTS["UILobby"]))


@pytest.mark.parametrize("hint_state", ["valid", "missing", "renamed-root"])
def test_hall_slot_hint_avoids_scan_and_falls_back_after_game_updates(tmp_path, monkeypatch, hint_state):
    root = "UILobbyCharacterSelectPopup_Slot"
    hint = tmp_path / service.PREFAB_HINTS[root]
    fallback = tmp_path / "updated-prefabs.bundle"
    fallback.touch()
    if hint_state != "missing":
        hint.touch()
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache"))
    opened, scans = [], []

    @contextmanager
    def open_fake(path):
        opened.append(path.name)
        name = root if hint_state == "valid" else "AnotherRoot"
        yield SimpleNamespace(container={f"assets/ui/{name}.prefab": None})

    monkeypatch.setattr(service, "open_bundle", open_fake)
    monkeypatch.setattr(game, "_scan_prefabs", lambda: scans.append(True) or {root: fallback.name})
    assert game._prefab_bundle(root) == (hint if hint_state == "valid" else fallback)
    assert len(scans) == (0 if hint_state == "valid" else 1)
    assert opened == ([] if hint_state == "missing" else [hint.name])


def test_prefab_hints_carry_a_cab_and_a_crc():
    assert service.PREFAB_CABS.keys() == service.PREFAB_HINTS.keys()
    for name in service.PREFAB_HINTS.values():
        assert is_prefab(Path(name)) and service.less_crc(name) != name
    assert (
        service.less_crc("ui-_mxload-prefabs-2025-07-02_assets_all_1122735527.bundle")
        == "ui-_mxload-prefabs-2025-07-02_assets_all.bundle"
    )
    assert service.less_crc("no-crc.bundle") == "no-crc.bundle"


@pytest.mark.parametrize("state", ["rebuilt", "stale-and-rebuilt", "cab-gone", "unreadable"])
def test_prefab_hint_follows_a_rebuilt_bundle_by_cab(tmp_path, monkeypatch, state):
    """A game update rebuilds a prefab bundle under a new CRC: the hint finds it among the bundles of the same name
    less the CRC by its CAB (header reads), opening no other bundle and scanning nothing."""
    root = "UILobby"
    hint = service.PREFAB_HINTS[root]
    stem = hint.rsplit("_", 1)[0]
    rebuilt, sibling, other = (
        f"{stem}_11.bundle",
        f"{stem}_22.bundle",
        "ui-_mxload-prefabs-2026-09-21_assets_all_33.bundle",
    )
    for name in (rebuilt, sibling, other, "updated-prefabs.bundle"):
        (tmp_path / name).touch()
    if state == "stale-and-rebuilt":  # a leftover file of the hint's name that does not hold the root
        (tmp_path / hint).touch()
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache"))
    opened, scans = [], []
    # the other family's bundle holds the same CAB name: only the hinted family is searched
    cabs = {rebuilt: [service.PREFAB_CABS[root]], sibling: ["cab-0"], other: [service.PREFAB_CABS[root]]}
    if state == "cab-gone":
        cabs[rebuilt] = ["cab-1"]

    def cab_fake(path):
        if state == "unreadable":
            raise ValueError(path)
        return cabs.get(path.name, [])

    @contextmanager
    def open_fake(path):
        opened.append(path.name)
        yield SimpleNamespace(container={f"assets/ui/{root if path.name == rebuilt else 'Old'}.prefab": None})

    monkeypatch.setattr(service, "open_bundle", open_fake)
    monkeypatch.setattr(service, "cab_names", cab_fake)
    monkeypatch.setattr(game, "_scan_prefabs", lambda: scans.append(True) or {root: "updated-prefabs.bundle"})
    found = state in ("rebuilt", "stale-and-rebuilt")
    assert game._prefab_bundle(root).name == (rebuilt if found else "updated-prefabs.bundle")
    assert len(scans) == (0 if found else 1)
    assert opened == ([hint] if state == "stale-and-rebuilt" else []) + ([rebuilt] if found else [])


@real_install
@pytest.mark.parametrize("root", ["UILobby", "UICharacterDetail", "UILoading", "UICharacterCollectionPopulatorUnit"])
def test_real_stale_hint_finds_the_rebuilt_bundle_without_a_scan(tmp_path, monkeypatch, root):
    current = service.PREFAB_HINTS[root]
    monkeypatch.setitem(service.PREFAB_HINTS, root, current.rsplit("_", 1)[0] + "_1.bundle")
    game = GameAssets(get_search_dirs(GAME_DIR), AssetCache(root=tmp_path / "cache", allowed=True))
    monkeypatch.setattr(game, "_scan_prefabs", lambda: pytest.fail(f"{root} must be found by its CAB"))
    assert game._prefab_bundle(root).name == current


@real_install
@pytest.mark.parametrize(
    "root",
    [
        "UILoading",
        "UIRepeater",
        "UICharacterDetail",
        "UILobby",
        "UICharacterCollection",
        "UIPopup_Sort",
        "UIPopup_GachaCharList",
        "UIPopup_Option_PC",
        "UIPopup_FilterSort",
        "UIPopup_Formation_CharEdit",
        "UILobbyCharacterSelectPopup_Slot",
        "UICharacterCollectionPopulatorUnit",
    ],
)
def test_real_cold_first_screen_layouts_do_not_scan_prefabs(tmp_path, monkeypatch, root):
    game = GameAssets(get_search_dirs(GAME_DIR), AssetCache(root=tmp_path / "cache", allowed=True))
    monkeypatch.setattr(game, "_scan_prefabs", lambda: pytest.fail(f"{root} must use its verified hint"))
    assert game.layout(root)["name"] == root


def test_unknown_names_raise_asset_not_found(tmp_path):
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache"))
    for call in (
        lambda: game.sprite_png("missing", "missing"),
        lambda: game.texture_png("missing"),
        lambda: game.layout("missing"),
        lambda: game.collection_bg("missing"),
        lambda: game.collection_portrait("missing"),
        lambda: game.spine_files("portrait", "missing"),
        lambda: game.spine_cores("invalid"),
        lambda: game.spine_files_from([]),
    ):
        with pytest.raises(AssetNotFound):
            call()


def test_spine_atlas_pages_and_aliases(tmp_path, monkeypatch):
    atlas = b"\nPages/Hero.PNG\nsize: 1,1\nfilter: Linear,Linear\nregion.png\n  xy: 0,0\n\nsecond.png\nsize: 1,1\n"
    assert atlas_pages(atlas) == ["Pages/Hero.PNG", "second.png"]
    objects = [
        _Object("TextAsset", 1, "CAB", data=SimpleNamespace(m_Name="hero.atlas", m_Script=atlas.decode())),
        _Object("TextAsset", 2, "CAB", data=SimpleNamespace(m_Name="hero.skel", m_Script="\udcffbinary")),
        _Object("Texture2D", 3, "CAB", data=fake_texture(Image.new("RGBA", (1, 1)), m_Name="hero")),
        _Object("Texture2D", 4, "CAB", data=fake_texture(Image.new("RGBA", (1, 1)), m_Name="second.png")),
    ]

    @contextmanager
    def open_fake(path):
        yield SimpleNamespace(objects=objects)

    monkeypatch.setattr("bmpt.gameassets.spine.open_bundle", open_fake)
    files = extract_spine([tmp_path / "fake.bundle"])
    assert files["hero.skel"] == b"\xffbinary"
    assert files["Pages/Hero.PNG"] == files["hero.png"]
    assert files["second.png"].startswith(b"\x89PNG")
    assert "second.png.png" not in files


def test_mod_spine_cache_invalidates_without_disk_writes(tmp_path, monkeypatch):
    path = tmp_path / "mod.bundle"
    path.write_bytes(b"first")
    cache = AssetCache(root=tmp_path / "cache", allowed=True)
    game = GameAssets([tmp_path], cache)
    calls = []

    def extract(paths):
        calls.append(1)
        return {"test.skel": paths[0].read_bytes()}

    monkeypatch.setattr(service, "extract_spine", extract)
    result = game.spine_files_from([path])
    assert result == {"test.skel": b"first"}
    result["test.skel"] = b"caller mutation"
    assert game.spine_files_from([path]) == {"test.skel": b"first"}
    assert len(calls) == 1
    path.write_bytes(b"updated")
    assert game.spine_files_from([path]) == {"test.skel": b"updated"}
    assert len(calls) == 2
    assert not cache.root.exists()
    with pytest.raises(AssetNotFound):
        game.spine_files_from([tmp_path / "absent.bundle"])


def test_spine_cache_tracks_same_size_replacements_with_preserved_mtime(tmp_path, monkeypatch):
    from bmpt.gameassets.spine import spine_revision

    path = tmp_path / "mod.bundle"
    path.write_bytes(b"before")
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=False))
    monkeypatch.setattr(service, "extract_spine", lambda paths: {"test.skel": paths[0].read_bytes()})
    first = spine_revision([path])
    assert game.spine_files_from([path])["test.skel"] == b"before"
    stamp = path.stat()
    replacement = tmp_path / "replacement.bundle"
    replacement.write_bytes(b"after!")
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(path)
    assert spine_revision([path]) != first
    assert game.spine_files_from([path])["test.skel"] == b"after!"


def test_spine_change_during_extraction_is_never_cached(tmp_path, monkeypatch):
    path = tmp_path / "mod.bundle"
    path.write_bytes(b"before")
    game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=False))

    def extract(paths):
        data = paths[0].read_bytes()
        paths[0].write_bytes(b"after!")
        return {"test.skel": data}

    monkeypatch.setattr(service, "extract_spine", extract)
    with pytest.raises(AssetNotFound):
        game.spine_files_from([path])
    monkeypatch.setattr(service, "extract_spine", lambda paths: {"test.skel": paths[0].read_bytes()})
    assert game.spine_files_from([path])["test.skel"] == b"after!"


@pytest.mark.parametrize("library_dir,game_dir", [("a-library", "z-game"), ("z-library", "a-game")])
@pytest.mark.parametrize("texture_only", [False, True])
def test_spine_mod_overrides_win_independent_of_paths_and_cache_order(
    tmp_path, monkeypatch, library_dir, game_dir, texture_only
):
    official = tmp_path / game_dir / "preload.bundle"
    mod = tmp_path / library_dir / "mod.bundle"
    for path in (official, mod):
        path.parent.mkdir()
        path.touch()
    atlas = "Pages/Hero.PNG\nsize: 1,1\n"

    def objects(color, skeleton):
        return [
            _Object("TextAsset", 1, "CAB", data=SimpleNamespace(m_Name="hero.skel", m_Script=skeleton)),
            _Object("TextAsset", 2, "CAB", data=SimpleNamespace(m_Name="hero.atlas", m_Script=atlas)),
            _Object("Texture2D", 3, "CAB", data=fake_texture(Image.new("RGBA", (1, 1), color), m_Name="hero")),
        ]

    official_objects = objects("blue", "official")
    official_objects.append(
        _Object("TextAsset", 4, "CAB", data=SimpleNamespace(m_Name="extra.skel", m_Script="official extra"))
    )
    mod_objects = objects("red", "modded")
    if texture_only:
        mod_objects = mod_objects[-1:]
    loads = []

    @contextmanager
    def open_fake(path):
        loads.append(path)
        yield SimpleNamespace(objects=mod_objects if path == mod else official_objects)

    monkeypatch.setattr("bmpt.gameassets.spine.open_bundle", open_fake)
    cache = AssetCache(root=tmp_path / "cache", allowed=True)
    game = GameAssets([official.parent], cache)
    files = game.spine_files_from([official, mod])
    assert files["hero.skel"] == (b"official" if texture_only else b"modded")
    assert files["hero.atlas"] == atlas.encode()
    assert files["extra.skel"] == b"official extra"
    assert files["Pages/Hero.PNG"] == files["hero.png"]
    assert Image.open(BytesIO(files["hero.png"])).getpixel((0, 0)) == (255, 0, 0, 255)
    assert loads == [official, mod]
    assert game.spine_files_from([official, mod]) == files
    assert loads == [official, mod]
    # The same paths in another order are a different composition, not a cache hit.
    reversed_files = game.spine_files_from([mod, official])
    assert reversed_files["hero.skel"] == b"official"
    assert Image.open(BytesIO(reversed_files["hero.png"])).getpixel((0, 0)) == (0, 0, 255, 255)
    assert loads == [official, mod, mod, official]
    assert not cache.root.exists()


@pytest.fixture(scope="module")
def real_game(tmp_path_factory):
    if not GAME_DIR.is_dir():
        pytest.skip("No local game install")
    cache = AssetCache(root=tmp_path_factory.mktemp("gameassets") / "cache", allowed=True)
    return GameAssets(get_search_dirs(GAME_DIR), cache)


@real_install
def test_real_atlases_and_sprite_pixels(real_game):
    start = time.perf_counter()
    index = real_game.atlases()
    logger.info("Cold atlases: %.3f s", time.perf_counter() - start)
    assert "Common_Icon_Back" in index["Common"]
    for sprite in ("Common_Icon_Back", "Common_Btn_BG", "Common_Bg_Raius10px_Shadow"):
        rect = index["Common"][sprite]
        image = Image.open(BytesIO(real_game.sprite_png("Common", sprite))).convert("RGBA")
        assert image.size == (rect["width"], rect["height"])
        prototype = PROTOTYPE / "assets/game-ui/sprites/Common" / (sprite + ".png")
        if prototype.is_file():
            with Image.open(prototype) as expected:
                assert image.tobytes() == expected.convert("RGBA").tobytes()


@real_install
def test_real_pointer_and_touch_effect_textures(real_game):
    """The PC client's pointer (UIs/GLPC_Cursor) and FX_Touch's textures, as cursor.js asks for them."""
    sizes = {
        "PCIcon_MousePoint": (64, 64),
        "FX_TEX_Grad_Ring3": (256, 128),
        "FX_TEX_Circle_01": (512, 512),
        "FX_TEX_Triangle_02_1": (256, 128),
        "FX_TEX_Trail_03": (512, 512),
    }
    for name, size in sizes.items():
        image = Image.open(BytesIO(real_game.texture_png(name))).convert("RGBA")
        assert image.size == size, name
    pointer = Image.open(BytesIO(real_game.texture_png("PCIcon_MousePoint"))).convert("RGBA")
    assert pointer.getpixel((1, 1))[3] > 0  # the arrow's tip is the top left corner (hotspot 0, 0)
    assert pointer.getpixel((63, 63))[3] == 0
    assert "PCIcon_MousePoint" not in real_game.textures()


@real_install
def test_real_textures(real_game):
    names = real_game.textures()
    assert "UITex_BGBlueLight" in names
    prototype = PROTOTYPE / "assets/game-ui/sprites/textures.json"
    if prototype.is_file():
        assert set(json.loads(prototype.read_text())) <= set(names)
    image = Image.open(BytesIO(real_game.texture_png("UITex_BGBlueLight")))
    assert image.width > 0 and image.height > 0


@real_install
@pytest.mark.parametrize(
    "root,subpath,filename",
    [
        ("UICharacterDetail", "", "UICharacterDetail"),
        ("UICharacterCollection", "", "UICharacterCollection"),
        ("UICharacterCollectionPopulatorUnit", "", "UICharacterCollectionPopulatorUnit"),
        ("UIPopup_Sort", "", "UIPopup_Sort"),
        ("UIPopup_GachaCharList", "Center/Popup/Btn_Checkbox", "UIPopup_GachaCharList.Btn_Checkbox"),
    ],
)
def test_real_layouts_match_prototype(real_game, root, subpath, filename):
    start = time.perf_counter()
    layout = real_game.layout(root, subpath)
    logger.info("Layout %s: %.3f s", root, time.perf_counter() - start)
    assert layout["name"] == (subpath.rsplit("/", 1)[-1] if subpath else root)
    prototype = PROTOTYPE / "research-v4/layouts" / (filename + ".json")
    if prototype.is_file():
        # the saved layouts predate the state controllers' "states" (test_layout_exports_state_controller_nodes)
        assert _without_states(layout) == json.loads(prototype.read_text())
    assert json.loads(json.dumps(layout)) == layout
    with pytest.raises(AssetNotFound):
        real_game.layout(root, "does-not-exist")


@real_install
def test_real_disk_warm_without_unity_loads(real_game, monkeypatch):
    expected_atlases = real_game.atlases()
    expected_layout = real_game.layout("UICharacterDetail")
    # A new memory cache proves these are genuinely disk hits.
    cache = AssetCache(root=real_game.cache.root, allowed=True)
    warm = GameAssets(real_game.resource_dirs, cache)

    def forbidden(path):
        pytest.fail("A disk-warm request must not load Unity bundles")

    monkeypatch.setattr(service, "open_bundle", forbidden)
    start = time.perf_counter()
    assert warm.atlases() == expected_atlases
    assert warm.layout("UICharacterDetail") == expected_layout
    logger.info("Disk-warm atlases and detail layout: %.3f s", time.perf_counter() - start)


@real_install
def test_real_collection_art_stays_in_memory(real_game):
    before = {p: p.stat().st_mtime_ns for p in real_game.cache.root.rglob("*") if p.is_file()}
    names = real_game.collection_names()
    assert "Student_Portrait_Hoshino_Collection" in names["portrait"]
    assert "BG_Abydos_Collection" in names["background"]
    portrait = real_game.collection_portrait("Student_Portrait_Hoshino_Collection")
    background, mime = real_game.collection_bg("BG_Abydos_Collection")
    assert mime == "image/png"
    for data in (portrait, background):
        image = Image.open(BytesIO(data))
        assert image.width > 0 and image.height > 0
    after = {p: p.stat().st_mtime_ns for p in real_game.cache.root.rglob("*") if p.is_file()}
    assert before == after


@real_install
def test_real_catalog_backgrounds_resolve(real_game):
    """Every shipped background of a variant whose collection portrait is installed (so released on this server) is
    in the collection index, including the ones not named *_Collection (Junko (New Year): BG_NewYearFestival2)."""
    from bmpt.catalog import DEFAULT_DATA

    names = real_game.collection_names()
    portraits, backgrounds = set(names["portrait"]), set(names["background"])
    variants = json.loads(DEFAULT_DATA.read_text(encoding="utf-8"))["alts"]
    expected = {
        entry["background"]
        for entry in variants.values()
        if entry.get("background") and entry.get("official_thumbnail") in portraits
    }
    assert {"BG_NewYearFestival2", "BG_WaterFall"} <= expected
    assert sorted(expected - backgrounds) == []
    background, mime = real_game.collection_bg("BG_NewYearFestival2")
    assert mime == "image/png" and Image.open(BytesIO(background)).size == (1024, 768)


@real_install
@pytest.mark.parametrize("kind,core", [("portrait", "hoshino_spr"), ("memorialLobby", "hoshino_home")])
def test_real_spine_files_and_pages_stay_in_memory(real_game, kind, core):
    before = set(real_game.cache.root.rglob("*.cache"))
    groups = real_game.spine_cores(kind)
    assert len(groups[core]) > 1
    files = real_game.spine_files(kind, core)
    assert any(name.endswith(".skel") for name in files)
    atlases = [name for name in files if name.endswith(".atlas")]
    assert atlases
    for name in atlases:
        pages = atlas_pages(files[name])
        assert pages
        for page in pages:
            assert files[page].startswith(b"\x89PNG")
    assert set(real_game.cache.root.rglob("*.cache")) == before


@real_install
def test_real_detail_layout_places_the_portrait(real_game):
    # the detail screen frames portraits on this node (web/js/detail/portrait-view.js): its origin and a uniform scale
    detail = real_game.layout("UICharacterDetail")
    content = next(c for c in detail["children"] if c["name"] == "Inventory_ListControl")
    node = next(c for c in content["children"] if c["name"] == "CharacterPos")
    assert len(node["localPosition"]) == 2 and node["scale"][0] == node["scale"][1] > 0


@real_install
def test_real_lobby_menu_disabled_look(real_game):
    """The lobby's bottom menu, where the greyed navigation takes the game's disabled look from: each entry with an
    open condition swaps Able for Disable, the same icon tinted #797979 beside a lock; the label is outside both."""
    assert real_game._prefab_bundle("UILobby").name == service.PREFAB_HINTS["UILobby"]
    grid = real_game.layout("UILobby", "Front/Bottom/Menu/BG/Grid")
    for name in ("Cafe", "Craft", "Shop", "Gacha"):
        entry = subtree(grid, name)
        controller = next(w for w in entry["widgets"] if w["className"] == "OpenConditionButtonController")
        assert (controller["states"]["Enable"], controller["states"]["Disable"]) == ("Able", "Disable"), name
        able, disabled = subtree(entry, "Able"), subtree(entry, "Disable")
        assert able["active"] and not disabled["active"]
        normal = next(w for w in able["widgets"] if "spriteName" in w)
        icon = subtree(disabled, "Icon")["widgets"][0]
        assert (icon["spriteName"], icon["color"], normal["color"]) == (
            normal["spriteName"],
            "#797979/1.00",
            "#ffffff/1.00",
        )
        assert subtree(disabled, "Lock")["widgets"][0]["spriteName"] == "Common_Icon_Lock"
        assert "text" in subtree(entry, "Label")["widgets"][0]


def test_layout_exports_loading_label_effect_colour_and_distance():
    tree = export_layout(
        _fake_prefab(
            {1: ("Root", 0), 2: ("Tip", 1)},
            [
                (
                    100,
                    2,
                    "UILabel",
                    {
                        "mText": "Loading",
                        "mFontSize": 46,
                        "mEffectStyle": 2,
                        "mEffectColor": {"r": 0.1, "g": 0.2, "b": 0.3, "a": 0.9},
                        "mEffectDistance": {"x": 2, "y": -3},
                    },
                ),
            ],
        ),
        "Root",
        {},
    )
    label = subtree(tree, "Tip")["widgets"][0]
    assert label["effectStyle"] == 2
    assert label["effectColor"] == "#1a334c/0.90"
    assert label["effectDistance"] == [2, -3]


def test_a_tweener_exports_what_it_animates_and_how():
    """UIRatioNoticePopup's LoadingIcon turns by its TweenRotation; the layout carries the tween's values."""
    from bmpt.gameassets.layouts import _widget

    obj = SimpleNamespace(assets_file=SimpleNamespace(name="fixture", externals=[]))
    tree = {
        "m_Script": {"m_FileID": 0, "m_PathID": 7},
        "method": 0,
        "style": 1,
        "delay": 0.0,
        "duration": 3.0,
        "from": {"x": -0.0, "y": 0.0, "z": 180.0},
        "to": {"x": -0.0, "y": 0.0, "z": -180.0},
        "quaternionLerp": 0,
    }
    widget = _widget(obj, tree, {}, {7: "TweenRotation"})
    assert widget == {
        "className": "TweenRotation",
        "tween": {
            "from": [-0.0, 0.0, 180.0],
            "to": [-0.0, 0.0, -180.0],
            "duration": 3.0,
            "delay": 0.0,
            "style": 1,
            "method": 0,
        },
    }
    alpha = _widget(obj, {**tree, "from": 0.0, "to": 1.0}, {}, {7: "TweenAlpha"})
    assert alpha["tween"]["from"] == 0.0 and alpha["tween"]["to"] == 1.0


def test_prefab_pin_gradient_is_exported_without_changing_its_white_tint():
    from bmpt.gameassets.layouts import _widget

    obj = SimpleNamespace(assets_file=SimpleNamespace(name="fixture", externals=[]))
    tree = {
        "m_Script": {},
        "mAtlas": {},
        "mSpriteName": "Common_Icon_Pin_Detail",
        "mType": 1,
        "mFlip": 0,
        "mApplyGradient": 1,
        "mGradientTop": {"r": 1.0, "g": 0.5, "b": 0.0, "a": 1.0},
        "mGradientBottom": {"r": 0.8, "g": 0.3, "b": 0.0, "a": 1.0},
        "mColor": {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0},
        "mWidth": 38,
        "mHeight": 38,
    }
    widget = _widget(obj, tree, {}, {})
    assert widget["gradient"] == ["#ff8000/1.00", "#cc4c00/1.00"]
    assert widget["color"] == "#ffffff/1.00"


def test_prefab_label_exports_its_bold_flag_and_gradient_only_when_set():
    """A UILabel's IsBold and mApplyGradient reach the layout; labels without them carry neither key."""
    from bmpt.gameassets.layouts import _widget

    obj = SimpleNamespace(assets_file=SimpleNamespace(name="fixture", externals=[]))
    tree = {
        "m_Script": {},
        "mText": "Label",
        "mFontSize": 40,
        "mSpacingX": -2,
        "mEffectStyle": 0,
        "IsBold": 1,
        "mApplyGradient": 1,
        "mGradientTop": {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0},
        "mGradientBottom": {"r": 0.7, "g": 0.7, "b": 0.7, "a": 1.0},
        "mColor": {"r": 0.2, "g": 0.4, "b": 0.6, "a": 1.0},
        "mWidth": 200,
        "mHeight": 50,
    }
    widget = _widget(obj, tree, {}, {})
    assert widget["bold"] is True
    assert widget["gradient"] == ["#ffffff/1.00", "#b2b2b2/1.00"]
    assert widget["spacingX"] == -2
    assert widget["color"] == "#336699/1.00"
    plain = _widget(obj, {**tree, "IsBold": 0, "mApplyGradient": 0}, {}, {})
    assert "bold" not in plain and "gradient" not in plain
    floating = _widget(obj, {**tree, "mUseFloatSpacing": 1, "mFloatSpacingX": -2.5}, {}, {})
    assert floating["spacingX"] == -2.5
