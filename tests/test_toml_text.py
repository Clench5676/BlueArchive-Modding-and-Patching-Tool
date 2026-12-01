"""TOML text: written by a spec-compliant encoder, read back exactly, older damaged files repaired."""

import logging
import tomllib
from pathlib import Path, PureWindowsPath

import pytest

from bmpt.core import toml_text
from bmpt.host.config import Settings

STRINGS = [
    "",
    r"D:\xunlei xiazai\Blue Archive module",
    r"D:\xa\ub\nc\td\ae\Uf\b\f\r",
    r"C:\Users\name\AppData\Local\x\u0041\n",
    r"\\server\share\x\y",
    "trailing backslash\\",
    "line one\nline two\r\nend",
    "tab\there, bell\x07, nul\x00, escape\x1b, del\x7f",
    'double "quotes" and \\"escaped\\"',
    "single 'quotes' and '''triple'''",
    'triple """ double',
    "中文路径\\测试\\x",
    "日本語のパス\\ブルアカ",
    "# not a comment",
]


@pytest.mark.parametrize("value", STRINGS)
def test_strings_round_trip(value):
    text = toml_text.dumps({"Group": {"value": value}, "top": value})
    assert tomllib.loads(text) == {"top": value, "Group": {"value": value}}
    assert toml_text.loads(text) == {"top": value, "Group": {"value": value}}


def test_nested_tables_arrays_and_dropped_none():
    data = {
        "a": 1,
        "b": None,
        "items": (1, 2, None, 3),
        "Outer": {"inner": {"path": r"D:\x\y", "gone": None}, "flag": True, "empty": {}},
        "rows": [{"name": r"C:\a", "skip": None}, {"name": "b", "n": 2.5}],
    }
    assert toml_text.loads(toml_text.dumps(data)) == {
        "a": 1,
        "items": [1, 2, 3],
        "Outer": {"inner": {"path": r"D:\x\y"}, "flag": True, "empty": {}},
        "rows": [{"name": r"C:\a"}, {"name": "b", "n": 2.5}],
    }


def test_paths_and_other_values_are_written_as_text():
    data = {"Directories": {"game": Path("/tmp/game"), "win": PureWindowsPath(r"D:\xunlei\game"), 4: "key"}}
    assert toml_text.loads(toml_text.dumps(data)) == {
        "Directories": {"game": "/tmp/game", "win": r"D:\xunlei\game", "4": "key"}
    }


def test_damaged_text_is_repaired(caplog):
    damaged = 'p = "D:\\xunlei xiazai\\\\Blue Archive module"\n'
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(damaged)
    with caplog.at_level(logging.WARNING, logger="bmpt.core.toml_text"):
        assert toml_text.loads(damaged) == {"p": r"D:\xunlei xiazai\Blue Archive module"}
    assert "unescaped backslashes" in caplog.text


def test_repair_leaves_literal_strings_comments_and_valid_escapes():
    damaged = (
        "# C:\\x in a comment\n"
        "[Directories]\n"
        "literal = 'D:\\xa\\yb'\n"
        'game = "D:\\xunlei\\\\game\\n\\u0041\\"q\\""  # trailing \\x\n'
    )
    assert toml_text.loads(damaged) == {"Directories": {"literal": r"D:\xa\yb", "game": 'D:\\xunlei\\game\nA"q"'}}


def test_unreadable_text_raises_the_tomllib_error():
    with pytest.raises(ValueError) as caught:
        toml_text.loads('p = "unterminated\n')
    assert isinstance(caught.value, tomllib.TOMLDecodeError)


def test_settings_keep_a_windows_path_through_save_and_load(tmp_path):
    path = tmp_path / "config.toml"
    settings = Settings(path)
    settings.set("output_dir", r"D:\xunlei xiazai\Blue Archive module\game")
    settings.save()
    assert tomllib.loads(path.read_text(encoding="utf-8"))["AppSettings"]["output_dir"] == (
        r"D:\xunlei xiazai\Blue Archive module\game"
    )
    again = Settings(path)
    assert again.get("output_dir") == r"D:\xunlei xiazai\Blue Archive module\game"
