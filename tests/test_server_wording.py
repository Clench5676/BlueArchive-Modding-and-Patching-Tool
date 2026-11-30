"""English text the App shows calls the Japanese server "JP server", never "Japan server" or "Japanese server".

Checked: the English locale files of the App and the engine (their values, the feature tours included) and the
release notes the App ships. Release notes of a version that has a release tag are published text and stay as
shipped; the notes of an unreleased version are checked like any other text.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("src/bmpt/locales/en-US.json", "src/ba_modding_toolkit/locales/en-US.json")
RELEASE_NOTES = ROOT / "src/bmpt/assets/release-notes"
RETIRED = re.compile(r"\bJapan(?:ese)?\s+servers?\b", re.IGNORECASE)


def _values(data, prefix=""):
    if isinstance(data, dict):
        for key, value in data.items():
            yield from _values(value, f"{prefix}{key}.")
    elif isinstance(data, str):
        yield prefix.rstrip("."), data


def _release_tags() -> set[str]:
    out = subprocess.run(["git", "tag", "--list"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return set(out.split())


def test_the_retired_wording_is_found():
    for text in ("the Japan server", "Japanese servers", "japan  Server"):
        assert RETIRED.search(text), text
    for text in ("the JP server", "Japanese voice", "Japan Game Folder"):
        assert not RETIRED.search(text), text


def test_locales_say_jp_server():
    hits = []
    for path in LOCALES:
        data = json.loads((ROOT / path).read_text(encoding="utf-8"))
        hits += [f"{path}: {key}" for key, value in _values(data) if RETIRED.search(value)]
    assert not hits, "say JP server:\n" + "\n".join(hits)


def test_unreleased_notes_say_jp_server():
    tags = _release_tags()
    hits = [
        path.name
        for path in sorted(RELEASE_NOTES.glob("*.md"))
        if path.stem not in tags and RETIRED.search(path.read_text(encoding="utf-8"))
    ]
    assert not hits, f"say JP server: {hits}"
