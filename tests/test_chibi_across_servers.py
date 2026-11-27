"""A chibi edit carried between the Global (Unity 2021.3) and Japan (Unity 6) releases of official bundles."""

import os
import shutil
from pathlib import Path

import pytest

from bmpt.engine import Bundle, SaveOptions
from bmpt.library.rebuild import rebuild, unity_releases

GAME_DIR = Path(os.environ.get("BAMT_TEST_GAME_DIR") or "/nonexistent/bamt-real-game")
DIRS = {
    "global": GAME_DIR / "BlueArchive_Data/StreamingAssets/PUB/Resource/GameData/Windows",
    "japan": Path.home()
    / "Library/Caches/BAMT-Dev/jp/1.75-r98-16/BlueArchive_JP/BlueArchive_Data/StreamingAssets/AssetBundles",
}
SAVE = SaveOptions(perform_crc=False, compression="lz4")
CORE = "hoshino_original"

pytestmark = pytest.mark.skipif(
    not all(path.is_dir() for path in DIRS.values()), reason="official Global and Japan files unavailable"
)


def holding(server: str, kind: str) -> list[Path]:
    paths = sorted(DIRS[server].glob(f"assets-_mx-characters-{CORE}-_mxdependency-*.bundle"))
    return [path for path in paths if any(obj.type.name == kind for obj in Bundle.load(path).env.objects)]


def edit(part: Path, out: Path, kind: str) -> tuple[Path, str]:
    bundle = Bundle.load(part)
    obj = next(obj for obj in bundle.env.objects if obj.type.name == kind)
    tree = obj.read_typetree()
    if kind == "Mesh":
        tree["m_CompressedMesh"]["m_Vertices"]["m_Data"][0] ^= 1
    else:
        tree["m_SampleRate"] += 1
    obj.save_typetree(tree)
    out.mkdir(parents=True)
    mod = out / part.name
    ok, message = bundle.save(mod, SAVE)
    assert ok, message
    return mod, obj.peek_name()


@pytest.mark.parametrize("kind", ["Mesh", "AnimationClip"])
@pytest.mark.parametrize("own, other", [("global", "japan"), ("japan", "global")])
def test_an_edit_reaches_the_other_release_and_the_rest_stays_its_own(tmp_path, kind, own, other):
    (part,) = holding(own, kind)[:1]
    mod, name = edit(part, tmp_path / "mod", kind)
    targets = holding(other, kind)
    staged = tmp_path / "targets"
    staged.mkdir()
    copies = [Path(shutil.copyfile(path, staged / path.name)) for path in targets]
    out = tmp_path / "out"
    out.mkdir()

    result = rebuild(
        [mod],
        copies,
        out,
        {"ALL"},
        SAVE,
        match_strategy="cont_name_type",
        skip_unchanged=True,
        read_back=True,
        baselines=[part],
    )

    assert result.success, result.message
    (pair,) = result.file_pairs
    written = Bundle.load(pair.output)
    assert unity_releases(written) == unity_releases(Bundle.load(pair[1]))
    obj = next(obj for obj in written.env.objects if obj.type.name == kind and obj.peek_name() == name)
    tree = obj.read_typetree()
    official = next(
        o for o in Bundle.load(pair[1]).env.objects if o.type.name == kind and o.peek_name() == name
    ).read_typetree()
    if kind == "Mesh":
        assert (
            tree["m_CompressedMesh"]["m_Vertices"]["m_Data"][0]
            != official["m_CompressedMesh"]["m_Vertices"]["m_Data"][0]
        )
    else:
        assert tree["m_SampleRate"] == official["m_SampleRate"] + 1
    # the objects the mod left alone are the target's own, byte for byte
    own_objects = {o.path_id: o.get_raw_data() for o in Bundle.load(pair[1]).env.objects}
    for o in written.env.objects:
        if o.path_id != obj.path_id and o.type.name != "AssetBundle":
            assert o.get_raw_data() == own_objects[o.path_id], (o.type.name, o.peek_name())
