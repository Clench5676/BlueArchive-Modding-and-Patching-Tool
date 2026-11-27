"""One choice on every added game folder: a Global and a Japan install made from official files."""

import os
import re
import shutil
from pathlib import Path

import pytest
import UnityPy

from bmpt.core.errors import ServiceError
from bmpt.engine import Bundle, CRCUtils
from bmpt.host.config import Settings
from bmpt.library import ModLibrary
from bmpt.library.rebuild import unity_releases

from test_library import FakeAlt, FakeCatalog

GAME_DIR = Path(os.environ.get("BAMT_TEST_GAME_DIR") or "/nonexistent/bamt-real-game")
GLOBAL = GAME_DIR / "BlueArchive_Data/StreamingAssets/PUB/Resource/GameData/Windows"
JAPAN = (
    Path.home() / "Library/Caches/BAMT-Dev/jp/1.75-r98-16/BlueArchive_JP/BlueArchive_Data/StreamingAssets/AssetBundles"
)
CASES = {
    "portrait": ("spinecharacters", "hoshino_spr", FakeAlt("hoshino", "hoshino_spr"), "portrait"),
    "memorialLobby": ("spinelobbies", "ch0100_home", FakeAlt("hoshino", None, "ch0100_home"), "memorialLobby"),
}

pytestmark = pytest.mark.skipif(
    not GLOBAL.is_dir() or not JAPAN.is_dir(), reason="official Global and Japan files unavailable"
)


def clone(source: Path, target: Path, category: str, core: str) -> list[Path]:
    target.mkdir(parents=True, exist_ok=True)
    out = []
    for path in sorted(source.glob(f"assets-_mx-{category}-{core}-_mxdependency-*.bundle")):
        shutil.copyfile(path, target / path.name)
        out.append(target / path.name)
    assert out, (source, core)
    return out


def edited(path: Path) -> bool | None:
    """Whether a bundle's atlas carries the test edit; None for a bundle without an atlas."""
    env = UnityPy.load(str(path))
    for obj in env.objects:
        if obj.type.name == "TextAsset" and obj.peek_name().endswith(".atlas"):
            return "Nearest" in obj.read().m_Script.split("scale")[0]
    return None


def make_mod(official: Path, out_dir: Path) -> Path:
    """A test mod: the official bundle with its atlas's first filter line changed (text only)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    env = UnityPy.load(str(official))
    for obj in env.objects:
        if obj.type.name == "TextAsset" and obj.peek_name().endswith(".atlas"):
            data = obj.read()
            text = re.sub(r"Linear, ?Linear", "Nearest,Nearest", data.m_Script, count=1)
            assert text != data.m_Script
            data.m_Script = text
            data.save()
            break
    path = out_dir / official.name
    path.write_bytes(next(iter(env.files.values())).save(packer="original"))
    return path


def library_for(tmp_path, alt, first: str, roots: dict) -> ModLibrary:
    settings = Settings(tmp_path / "config.toml")
    settings.set("game_resource_dir", str(roots["global"]))
    settings.set("game_resource_dir_japan", str(roots["japan"]))
    settings.set("file_source", f"windows_{first}")
    settings.set("enable_crc_correction", "true")
    settings.set("compression_method", "lz4")
    return ModLibrary(tmp_path / "library", FakeCatalog(alt), object(), settings)


@pytest.fixture(autouse=True)
def _idle_game(monkeypatch):
    from bmpt.library import safety

    monkeypatch.setattr(safety, "check_game_not_running", lambda: None)


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("first", ["global", "japan"])
def test_one_apply_reaches_both_installs_and_one_restore_both_back(tmp_path, first, case):
    category, core, alt, kind = CASES[case]
    roots = {"global": tmp_path / "global", "japan": tmp_path / "japan"}
    games = {
        "global": clone(GLOBAL, roots["global"], category, core),
        "japan": clone(JAPAN, roots["japan"], category, core),
    }
    official = {path: path.read_bytes() for files in games.values() for path in files}
    crc = {path: CRCUtils.compute_crc32(path) for path in official}
    part = next(path for path in games[first] if edited(path) is not None)
    library = library_for(tmp_path, alt, first, roots)
    (entry,) = library.add([make_mod(part, tmp_path / "upload")])
    shown = library.current_pin()
    pins = library.installs()
    assert {pin.server for pin in pins} == {"global", "japan"}

    result = library.apply_all("hoshino", f"mod:{entry.id}", shown, pins, resource_type=kind)

    assert result.elsewhere == []
    for server, files in games.items():
        (written,) = [path for path in files if edited(path)]
        assert unity_releases(Bundle.load(written)) == ({"2021.3"} if server == "global" else {"6000.3"})
        assert CRCUtils.compute_crc32(written) == crc[written]
        pin = next(pin for pin in pins if pin.server == server)
        assert library.configured("hoshino", pin)[kind] == f"mod:{entry.id}"

    restored = library.restore_all("hoshino", shown, pins, resource_type=kind)

    assert restored.elsewhere == []
    assert all(path.read_bytes() == data for path, data in official.items())


def test_an_install_without_the_student_is_skipped_and_one_that_fails_keeps_its_error(tmp_path):
    category, core, alt, kind = CASES["portrait"]
    roots = {"global": tmp_path / "global", "japan": tmp_path / "japan"}
    games = {"global": clone(GLOBAL, roots["global"], category, core)}
    clone(JAPAN, roots["japan"], category, "shiroko_spr")  # Japan without this student's portrait
    part = next(path for path in games["global"] if edited(path) is not None)
    library = library_for(tmp_path, alt, "global", roots)
    (entry,) = library.add([make_mod(part, tmp_path / "upload")])
    shown, pins = library.current_pin(), library.installs()

    result = library.apply_all("hoshino", f"mod:{entry.id}", shown, pins, resource_type=kind)

    assert [item.get("missing") for item in result.elsewhere] == [True]
    assert sum(bool(edited(path)) for path in games["global"]) == 1
    (other,) = library.elsewhere("hoshino", shown)
    assert other["server"] == "japan" and other["kinds"]["portrait"] == {"missing": True}

    # the Japan files of the student there, but the game running on that install: a refusal of the moment
    clone(JAPAN, roots["japan"], category, core)
    pins = library.installs()
    japan_pin = next(pin for pin in pins if pin.server == "japan")

    def running(pin):
        if pin.key == japan_pin.key:
            raise ServiceError("game_running")

    library._write_check = running

    result = library.apply_all("hoshino", f"mod:{entry.id}", shown, pins, resource_type=kind)

    (failure,) = result.elsewhere
    assert failure["server"] == "japan" and failure["error"]["code"]
    assert failure["error"]["code"] == "game_running"
    assert library.configured("hoshino", japan_pin)[kind] == f"mod:{entry.id}"
    (other,) = library.elsewhere("hoshino", shown)
    assert other["kinds"]["portrait"]["error"]["code"] == failure["error"]["code"]
    assert other["kinds"]["portrait"]["pending"] is True


@pytest.mark.parametrize("shown", ["global", "japan"])
def test_another_servers_mod_is_judged_against_its_own_install_and_imported_to_both(tmp_path, shown):
    from bmpt.webui.api import build_api
    from bmpt.webui.services import Services

    category, core, alt, kind = CASES["portrait"]
    own = "japan" if shown == "global" else "global"
    roots = {"global": tmp_path / "global", "japan": tmp_path / "japan"}
    games = {
        "global": clone(GLOBAL, roots["global"], category, core),
        "japan": clone(JAPAN, roots["japan"], category, core),
    }
    part = next(path for path in games[own] if edited(path) is not None)
    upload = make_mod(part, tmp_path / "upload")
    library = library_for(tmp_path, alt, shown, roots)
    library.settings.set("output_dir", str(tmp_path / "exports"))
    services = Services(
        library.settings, tmp_path / "app", cache=object(), game=object(), catalog=library.catalog, library=library
    )
    api = build_api(services)

    def call(name, **params):
        answer = api.call(name, params)
        assert "error" not in answer, answer
        return answer["result"]

    def finish(job):
        assert services.jobs.wait(job, 60)
        state = call("jobs.get", id=job)
        assert state["state"] == "done", state
        return state["result"]

    try:
        (row,) = finish(call("import.analyze", paths=[str(upload)], recursive=False))["entries"]
        # judged against the install of its own server: whole files there, no conversion
        assert row["state"] == "ready" and row["target"]["server"] == own, row
        options = {**call("import.options"), "outputFolder": None, "enableAfterImport": True}
        (item,) = finish(
            call("import.run", ids=[row["id"]], options=options, revision=services.batch_import._revision)
        )["results"]
        assert item["outcome"] == "imported" and item["applied"], item
        assert "elsewhere" not in item, item
        for files in games.values():
            assert sum(bool(edited(path)) for path in files) == 1
    finally:
        services.close()


def test_a_mod_of_the_other_server_is_judged_and_updated_on_its_own_install(tmp_path):
    from bmpt.library import fingerprint

    category, core, alt, kind = CASES["portrait"]
    roots = {"global": tmp_path / "global", "japan": tmp_path / "japan"}
    games = {
        "global": clone(GLOBAL, roots["global"], category, core),
        "japan": clone(JAPAN, roots["japan"], category, core),
    }
    library = library_for(tmp_path, alt, "global", roots)
    pins = {pin.server: pin for pin in library.installs()}
    part = next(path for path in games["japan"] if edited(path) is not None)
    (entry,) = library.add([make_mod(part, tmp_path / "upload")], pin=pins["japan"])

    assert library.own_install(entry.id).key == pins["japan"].key
    assert library.own_install(entry.id, pins["japan"]).key == pins["japan"].key
    # judged on its own install, the shown Global one changes nothing about it
    assert (
        library.impacts([entry.id], pins["global"])[0]["impact"]
        == library.impacts([entry.id], pins["japan"])[0]["impact"]
    )
    assert library.impacts([entry.id], pins["global"])[0]["impact"] != fingerprint.RIG_CHANGED

    library.update(entry.id, pin=library.own_install(entry.id))

    (stored,) = [path for path in library._paths(library._record(entry.id)) if edited(path)]
    assert unity_releases(Bundle.load(stored)) == {"6000.3"}


@pytest.mark.parametrize("own", ["global", "japan"])
def test_a_chibi_mesh_edit_reaches_both_installs(tmp_path, own):
    from types import SimpleNamespace

    from bmpt.engine import SaveOptions

    alt = SimpleNamespace(key="hoshino", portrait=None, memorial_lobby=None, chibi="hoshino_original", student="test")

    class ChibiCatalog(FakeCatalog):
        def alt_for_chibi_core(self, core):
            return alt if core == "hoshino_original" else None

    roots = {"global": tmp_path / "global", "japan": tmp_path / "japan"}
    games = {
        "global": clone(GLOBAL, roots["global"], "characters", "hoshino_original"),
        "japan": clone(JAPAN, roots["japan"], "characters", "hoshino_original"),
    }

    def mesh_of(path):
        bundle = Bundle.load(path)
        return next((obj for obj in bundle.env.objects if obj.type.name == "Mesh"), None), bundle

    part = next(path for path in games[own] if mesh_of(path)[0] is not None)
    obj, bundle = mesh_of(part)
    name = obj.peek_name()
    tree = obj.read_typetree()
    tree["m_CompressedMesh"]["m_Vertices"]["m_Data"][0] ^= 1
    obj.save_typetree(tree)
    (tmp_path / "upload").mkdir()
    ok, message = bundle.save(tmp_path / "upload" / part.name, SaveOptions(perform_crc=False, compression="lz4"))
    assert ok, message
    official = {
        server: next(
            o.read_typetree()["m_CompressedMesh"]["m_Vertices"]["m_Data"][0]
            for path in files
            for o in Bundle.load(path).env.objects
            if o.type.name == "Mesh" and o.peek_name() == name
        )
        for server, files in games.items()
    }
    settings = Settings(tmp_path / "config.toml")
    settings.set("game_resource_dir", str(roots["global"]))
    settings.set("game_resource_dir_japan", str(roots["japan"]))
    settings.set("file_source", f"windows_{own}")
    settings.set("enable_crc_correction", "true")
    settings.set("compression_method", "lz4")
    library = ModLibrary(tmp_path / "library", ChibiCatalog(alt), object(), settings)
    (entry,) = library.add([tmp_path / "upload" / part.name])
    shown, pins = library.current_pin(), library.installs()

    result = library.apply_all("hoshino", f"mod:{entry.id}", shown, pins, resource_type="chibi")

    assert result.elsewhere == [], result.elsewhere
    for server, files in games.items():
        values = [
            o.read_typetree()["m_CompressedMesh"]["m_Vertices"]["m_Data"][0]
            for path in files
            for o in Bundle.load(path).env.objects
            if o.type.name == "Mesh" and o.peek_name() == name
        ]
        assert values == [official[server] ^ 1], server
