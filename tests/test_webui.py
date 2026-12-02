"""Tests for the web UI server, RPC layer, jobs and events, driven through the WSGI app without a window."""

import base64
import binascii
import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from bmpt.host.config import Settings
from bmpt.core.errors import ServiceError
from ba_modding_toolkit.i18n import I18n, offered_languages
from bmpt.webui.api import build_api, ui_strings
from bmpt.webui.events import EventBus
from bmpt.webui.jobs import JobRunner
from bmpt.webui.server import WebApp
from bmpt.webui.services import Services
from bmpt.webui.state import ALIAS_LENGTH, ALIAS_MAX, UiState, student_list_view
from bmpt.webui.timing import Timings


@dataclass
class FakeAlt:
    key: str
    student: str
    file_id: str = ""
    names: dict = field(default_factory=dict)
    playable: bool = True
    order: int = 0
    portrait: str | None = None
    memorial_lobby: str | None = None
    background: str | None = "BG_Test_Collection"
    official_thumbnail: str | None = None
    date: str | None = None
    released_on_server: bool = True
    chibi: str | None = None
    aliases: list = field(default_factory=list)


@dataclass
class FakeStudent:
    key: str
    names: dict
    school: str | None
    alts: list
    aliases: list = field(default_factory=list)


class FakeGame:
    resource_version = "rv1"

    def atlases(self):
        return {"Common": {"Common_Icon_Back": {"x": 0, "y": 0, "width": 8, "height": 8}}}

    def sprite_png(self, atlas, sprite):
        if (atlas, sprite) != ("Common", "Common_Icon_Back"):
            raise KeyError(sprite)
        return b"\x89PNG sprite"

    def textures(self):
        return ["UITex_A"]

    def texture_png(self, name):
        return b"\x89PNG texture"

    def layout(self, root, subpath=""):
        return {"name": subpath.split("/")[-1] if subpath else root, "children": []}

    def collection_bg(self, name):
        return b"jpg", "image/jpeg"

    def collection_portrait(self, name):
        return b"\x89PNG portrait"

    def spine_files(self, resource_type, core):
        return {f"{core}.skel": b"skel", f"{core}.atlas": b"atlas", f"{core}.png": b"png"}


class FakeCatalog:
    def __init__(self):
        self.v = FakeAlt(
            "hoshino", "hoshino", "hoshino", {"zh-CN": {"full": "星野", "short": "原皮"}}, portrait="hoshino_spr"
        )
        self.f = FakeStudent("hoshino", {"zh-CN": "星野"}, "Abydos", [self.v])

    def students(self):
        return [self.f]

    def student(self, key):
        if key != "hoshino":
            raise ServiceError("student_not_found", key=key)
        return self.f

    def alt(self, key):
        for alt in self.f.alts:
            if alt.key == key:
                return alt
        raise ServiceError("catalog_alt_not_found", key=key)


@dataclass
class FakeMod:
    id: str
    target: str
    fresh: bool = True
    added: str = "2026-10-01T08:00:00+00:00"
    resource_type: str = "portrait"
    user_added: bool = True

    def to_json(self):
        return {"id": self.id, "target": self.target, "fresh": self.fresh}


class FakeLibrary:
    def assigned_targets(self):
        return set()

    """The library calls of the web UI's handlers, with plain answers; ``pins`` are its known installs, the first
    one current."""

    def __init__(self, pins=()):
        self.favs = set()
        self.applied = []
        self.pins = list(pins)
        self.enabled = True
        self.writes = True  # what would_write answers
        self.toggled = []
        self.live = {}  # core -> the game files in the order live_bundles answers; others are not known

    def mods(self):
        return [FakeMod("m1", "hoshino")]

    def modified(self):
        return {"hoshino": "alt:hoshino_swimsuit"}

    def favorites(self):
        return set(self.favs)

    def set_favorite(self, key, on):
        (self.favs.add if on else self.favs.discard)(key)

    def state(self, key, pin=None):
        return {"applied": "official", "crc": "ok"}

    def elsewhere(self, key, first=None):
        return []

    def selection(self, key, pin=None):
        return {}

    def configured(self, key, pin=None):
        return {"portrait": None, "memorialLobby": None}

    def student_list_snapshot(self, keys):
        pin = self.current_pin()
        return {
            "install": pin.key if pin else None,
            "mods": self.mods(),
            "favorites": self.favorites(),
            "modified": self.modified(),
            "configured": {key: self.configured(key) for key in keys},
        }

    def apply(self, alt_id, source, log, progress, resource_type="portrait", pin=None):
        log("applying")
        progress(1, 1, alt_id)
        self.applied.append((alt_id, source))
        return {"applied": source}

    def restore(self, alt_id, log, resource_type="portrait", pin=None, progress=None):
        self.applied.append((alt_id, "official"))
        return {"applied": "official"}

    def would_write(self, alt_id, source, resource_type="portrait", pin=None, *, setting=False):
        return self.writes

    def live_bundles(self, core, pin=None):
        if core not in self.live:
            raise ServiceError("game_file_not_found", alt=core)
        return self.live[core]

    def installs(self):
        return list(self.pins)

    def current_pin(self):
        return self.pins[0] if self.pins else None

    def intent(self):
        return {"enabled": self.enabled, "toggled": None, "unfinished": {"pending": 0, "left": 0, "stuck": 0}}

    def status(self):
        current = self.current_pin()
        return {
            "installs": [
                {"id": p.id, "key": p.key, "server": p.server, "folder": str(p.root), "named": True, "distinct": None}
                for p in self.pins
            ],
            "current": current.key if current else None,
            "reason": None,
            "configured": 0,
            **self.intent(),
        }

    def toggle(self, enabled, expect, pins=None, log=None, progress=None, cancel=None):
        self.toggled.append((enabled, expect, pins))
        self.enabled = enabled
        return {"enabled": enabled}

    def judge_unfinished(self):
        return 0

    def prune(self):
        return []

    def take_pruned_cores(self):
        return set()


@pytest.fixture
def services(tmp_path: Path):
    s = Services(
        Settings(tmp_path / "config.toml"),
        tmp_path,
        state=UiState(tmp_path / "webui.json"),
        cache=object(),
        game=FakeGame(),
        catalog=FakeCatalog(),
        library=FakeLibrary(),
    )
    yield s
    s.close()


@pytest.fixture
def app(services):
    return WebApp(
        build_api(services), services.events, assets=services.asset, token="tok", consent=lambda: services.state.consent
    )


def call(app, path, method="GET", body=None, token="tok", host=None, cookie=None):
    data = json.dumps(body).encode() if body is not None else b""
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path.split("?")[0],
        "QUERY_STRING": path.split("?", 1)[1] if "?" in path else "",
        "CONTENT_LENGTH": str(len(data)),
        "wsgi.input": io.BytesIO(data),
    }
    if token:
        environ["HTTP_X_BAMT_TOKEN"] = token
    if host:
        environ["HTTP_HOST"] = host
    if cookie:
        environ["HTTP_COOKIE"] = cookie
    seen = {}

    def start_response(status, headers):
        seen["status"], seen["headers"] = status, dict(headers)

    chunks = app(environ, start_response)
    return seen["status"], seen["headers"], b"".join(chunks)


def rpc(app, method, **params):
    status, _, body = call(app, "/api/rpc", "POST", {"method": method, "params": params})
    assert status == "200 OK"
    return json.loads(body)


def test_spine_notice_confirm_uses_the_existing_consent_rpc_without_a_version(app, services, monkeypatch):
    assert rpc(app, "app.spineConsent")["result"] is None
    assert rpc(app, "app.info")["result"]["spineConsent"] is None
    writes = []
    write = services.state._write

    def record(data, **kwargs):
        writes.append(json.loads(json.dumps(data)))
        return write(data, **kwargs)

    monkeypatch.setattr(services.state, "_write", record)
    assert rpc(app, "app.spineConsent", granted=True)["result"] is True
    assert len(writes) == 1
    assert writes[0]["prefs"]["spine_consent"] is True
    assert "spine_notice" not in writes[0]["prefs"]
    assert rpc(app, "app.spineConsent")["result"] is True
    for method in ("app.info", "settings.get"):
        result = rpc(app, method)["result"]
        assert result["spineConsent"] is True
        assert "spineNotice" not in result
    assert UiState(services.state.path).spine_consent is True
    assert "error" in rpc(app, "app.spineNotice"), "there is no versioned notice API"
    assert services.state.consent is None
    assert services.state.scan_consent is None
    assert services.library.applied == []


@pytest.mark.parametrize("previous", [True, False])
def test_previous_spine_answers_reach_the_first_screen_unchanged(app, services, previous):
    # a stored No stays No, so the start shows the licence notice again
    services.state.set("spine_consent", previous)
    services.state = UiState(services.state.path)
    assert rpc(app, "app.info")["result"]["spineConsent"] is previous
    assert rpc(app, "app.spineConsent")["result"] is previous
    assert rpc(app, "settings.get")["result"]["spineConsent"] is previous
    assert services.state.get("spine_notice") is None


@pytest.mark.parametrize("granted", [None, 0, 1, "yes", [], {}])
def test_spine_consent_rpc_rejects_non_boolean_choices(app, services, granted):
    services.set_spine_consent(False)
    assert rpc(app, "app.spineConsent", granted=granted)["error"] == {
        "code": "bad_params",
        "ref": "E1001",
        "params": {"key": "granted"},
    }
    assert services.state.spine_consent is False


def test_token_required(app):
    assert call(app, "/api/rpc", "POST", {"method": "app.info"}, token=None)[0] == "403 Forbidden"
    assert call(app, "/", token="wrong")[0] == "403 Forbidden"


def test_first_load_sets_cookie_and_cookie_authorises(app):
    status, headers, _ = call(app, "/?t=tok", token=None)
    assert status == "303 See Other" and headers["Location"] == "/"
    cookie = headers["Set-Cookie"].split(";")[0]
    assert "HttpOnly" in headers["Set-Cookie"]
    assert rpc_with_cookie(app, cookie)["result"]["gameFound"] is True


def rpc_with_cookie(app, cookie):
    _, _, body = call(app, "/api/rpc", "POST", {"method": "app.info"}, token=None, cookie=cookie)
    return json.loads(body)


def test_host_header_checked_when_serving(app):
    app.port = 4321
    assert call(app, "/api/rpc", "POST", {"method": "app.info"}, host="evil.example:4321")[0] == "403 Forbidden"
    assert call(app, "/api/rpc", "POST", {"method": "app.info"}, host="127.0.0.1:4321")[0] == "200 OK"


def test_rpc_errors_are_codes(app):
    assert rpc(app, "nope")["error"]["code"] == "unknown_method"
    assert rpc(app, "student.get")["error"]["code"] == "bad_params"
    assert rpc(app, "student.get", key="x")["error"] == {"code": "student_not_found", "params": {"key": "x"}}


def test_student_list_and_student(app, services):
    student_list = rpc(app, "students.list")["result"]
    v = student_list["students"][0]["alts"][0]
    assert v["key"] == "hoshino" and v["mods"] == 1 and v["fresh"] is False
    assert v["added"] == "2026-10-01T08:00:00+00:00"  # the newest own mod, for the "recently added" sort
    assert v["replaced"] == "alt:hoshino_swimsuit"
    assert v["background"] == "/asset/art/background/BG_Test_Collection"
    assert v["playable"] is True and v["releasedOnServer"] is True
    rpc(app, "favorites.set", alt="hoshino", on=True)
    services.catalog.v.released_on_server = False  # playable on another server only
    fam = rpc(app, "student.get", key="hoshino")["result"]
    assert fam["alts"][0]["playable"] is True and fam["alts"][0]["releasedOnServer"] is False
    assert fam["alts"][0]["favorite"] is True
    assert fam["alts"][0]["state"] == {"applied": "official", "crc": "ok"}
    assert fam["alts"][0]["modList"] == [{"id": "m1", "target": "hoshino", "fresh": False}]
    assert fam["version"] == "rv1"  # the install the parts come from


def test_mod_search_keeps_alias_core_and_file_names_in_student_list_and_student(app, services, monkeypatch):
    mod = FakeMod("p1", "hoshino")
    mod.alias = mod.name = "Painted <summer>"
    mod.core = "hoshino_swimsuit_spr"
    mod.file = Path("mods/p1/2026-10-01_hoshino_swimsuit_spr.bundle")
    monkeypatch.setattr(services.library, "mods", lambda: [mod])
    for alias in ("Painted <summer>", "Evening", ""):
        mod.alias = alias
        mod.name = alias or mod.core
        for result in (
            rpc(app, "students.list")["result"]["students"][0],
            rpc(app, "student.get", key="hoshino")["result"],
        ):
            assert result["alts"][0]["modNames"] == list(
                dict.fromkeys(name for name in (alias, mod.core, mod.file.name) if name)
            )


def test_library_counts_and_configured_sources_reach_student_list_and_student(app, services, monkeypatch):
    mods = [FakeMod(f"p{i}", "hoshino") for i in range(3)] + [FakeMod("l1", "hoshino", resource_type="memorialLobby")]
    monkeypatch.setattr(services.library, "mods", lambda: mods)
    configured = {"portrait": "mod:p1", "memorialLobby": "mod:l1"}
    monkeypatch.setattr(services.library, "configured", lambda key: configured)
    for enabled in (True, False):
        services.library.enabled = enabled
        selection = {"portrait": {"source": "mod:p1", "installed": enabled, "error": None}}
        monkeypatch.setattr(services.library, "selection", lambda key: selection)
        student_list = rpc(app, "students.list")["result"]["students"][0]
        student = rpc(app, "student.get", key="hoshino")["result"]
        for data in (student_list, student):
            v = data["alts"][0]
            assert v["mods"] == 4
            assert v["modCounts"] == {"portrait": 3, "memorialLobby": 1}
            assert v["configured"] == {"portrait": "mod:p1", "memorialLobby": "mod:l1"}
        assert "selection" not in student_list["alts"][0]
        assert student["alts"][0]["selection"] == {
            "portrait": {"source": "mod:p1", "installed": enabled, "error": None}
        }
    monkeypatch.setattr(services.library, "mods", lambda: [])
    v = rpc(app, "students.list")["result"]["students"][0]["alts"][0]
    assert v["mods"] == 0 and v["modCounts"] == {"portrait": 0, "memorialLobby": 0}


def test_student_list_uses_one_snapshot_and_validates_saved_previews_without_library_reads(app, services, monkeypatch):
    alts = [
        FakeAlt(f"v{i}", "hoshino", portrait=f"v{i}_spr", memorial_lobby=f"v{i}_home", chibi=f"ch{i:04}")
        for i in range(100)
    ]
    services.catalog.f.alts = alts
    mods = [FakeMod(f"m{i}", v.key) for i, v in enumerate(alts)]
    mods += [
        FakeMod("lobby", "v0", resource_type="memorialLobby"),
        FakeMod("model", "v0", resource_type="chibi"),
    ]
    choices = {v.key: {"portrait": "mod:m0", "memorialLobby": None, "chibi": None} for v in alts}
    calls = []

    def snapshot(keys):
        calls.append(keys)
        return {
            "install": "current",
            "mods": mods,
            "favorites": {"v1"},
            "configured": choices,
            "modified": {"v2": "mod:m2"},
        }

    def forbidden(*args, **kwargs):
        pytest.fail("The roster must use its snapshot instead of per-variant library or UI-state reads")

    monkeypatch.setattr(services.library, "student_list_snapshot", snapshot)
    for name in ("current_pin", "mods", "configured", "selection", "modified", "favorites"):
        monkeypatch.setattr(services.library, name, forbidden)
    monkeypatch.setattr(services.state, "preview_sources", forbidden)
    services.state.set_preview_source("another-install", "v0", "portrait", "official")
    for i, v in enumerate(alts):
        services.state.set_preview_source("current", v.key, "portrait", f"mod:m{i}")
    services.state.set_preview_source("current", "v0", "memorialLobby", "mod:lobby")
    services.state.set_preview_source("current", "v0", "chibi", "mod:model")
    services.state.set_preview_source("current", "v1", "memorialLobby", "mod:lobby")
    services.state.set_preview_source("current", "v1", "chibi", "mod:m1")
    services.state.set_preview_source("current", "v2", "portrait", "alt:v3")
    services.state.set_preview_source("current", "v3", "portrait", "mod:deleted")
    services.state.set_preview_source("current", "v4", "portrait", "official")
    services.state.set_preview_source("current", "removed-variant", "portrait", "official")
    reads = []
    preview_snapshot = services.state.preview_snapshot

    def previews(install):
        reads.append(install)
        return preview_snapshot(install)

    monkeypatch.setattr(services.state, "preview_snapshot", previews)
    result = rpc(app, "students.list")["result"]["students"][0]["alts"]
    assert calls == [[v.key for v in alts]] and reads == ["current"]
    resource_types = {"portrait": "portrait", "memorialLobby": "memorialLobby", "chibi": "chibi"}
    for alt in result:
        assert alt["configured"] == {
            resource_types[resource_type]: source for resource_type, source in choices[alt["key"]].items()
        }
        assert "selection" not in alt
    assert result[0]["previewSources"] == {"portrait": "mod:m0", "memorialLobby": "mod:lobby", "chibi": "mod:model"}
    assert result[1]["previewSources"] == {"portrait": "mod:m1"} and result[1]["favorite"]
    assert result[2]["previewSources"] == {"portrait": "alt:v3"} and result[2]["replaced"] == "mod:m2"
    assert result[3]["previewSources"] == {} and result[4]["previewSources"] == {"portrait": "official"}
    assert result[99]["previewSources"] == {"portrait": "mod:m99"}


def test_preview_snapshot_filters_malformed_choices_and_does_not_share_state(tmp_path):
    path = tmp_path / "webui.json"
    path.write_text(
        json.dumps(
            {
                "asset_previews": {
                    "current": {
                        "valid": {
                            "portrait": "official",
                            "memorialLobby": "mod:one",
                            "chibi": "mod:two",
                            "future": "ignored",
                        },
                        "bad-sources": {"portrait": None, "memorialLobby": False, "chibi": 1},
                        "bad-variant": [],
                    },
                    "bad-folder": [],
                }
            }
        )
    )
    state = UiState(path)
    snapshot = state.preview_snapshot("current")
    assert snapshot == {
        "valid": {"portrait": "official", "memorialLobby": "mod:one", "chibi": "mod:two"},
        "bad-sources": {},
    }
    snapshot["valid"]["portrait"] = "mod:changed"
    assert state.preview_sources("current", "valid")["portrait"] == "official"
    assert state.preview_snapshot("missing") == state.preview_snapshot("bad-folder") == {}
    UiState(path).set_preview_source("current", "valid", "portrait", "mod:external")
    assert state.preview_snapshot("current")["valid"]["portrait"] == "mod:external"


def mod_marks(app):
    student_list = rpc(app, "students.list")["result"]["students"][0]["alts"][0]
    alt = rpc(app, "student.get", key="hoshino")["result"]["alts"][0]
    assert student_list["fresh"] == alt["fresh"]
    return student_list["fresh"], {m["id"]: m["fresh"] for m in alt["modList"]}


@pytest.mark.parametrize("first", ["students.list", "student.get"])
@pytest.mark.parametrize("state", ["missing", "older"])
def test_mod_marks_first_run_baselines_the_whole_library(app, services, monkeypatch, first, state):
    mods = [
        FakeMod("portrait", "hoshino"),
        FakeMod("memorialLobby", "hoshino", resource_type="memorialLobby"),
        *[FakeMod(f"other-{i}", f"student-{i}", user_added=i % 2 == 0) for i in range(80)],
    ]
    monkeypatch.setattr(services._library, "mods", lambda: mods)
    if state == "older":
        services.state.set("voice_volume", 20)  # an older UI state, without seen_mods
    else:
        services.state.path.unlink(missing_ok=True)
    params = {"key": "hoshino"} if first == "student.get" else {}
    assert "result" in rpc(app, first, **params)
    assert mod_marks(app) == (False, {"portrait": False, "memorialLobby": False})
    assert UiState(services.state.path).seen_mods() == {m.id for m in mods}
    if state == "older":
        assert services.state.get("voice_volume") == 20
    assert all(m.fresh for m in mods), "the baseline must not change the shared library's flags"


def test_mod_marks_only_explicit_adds_after_the_baseline(app, services, monkeypatch):
    services.state.mark_mods_seen(["baseline"])
    mods = [
        FakeMod("baseline", "hoshino"),
        FakeMod("upload", "hoshino", fresh=False),
        *[FakeMod(origin, "hoshino", user_added=False) for origin in ("legacy", "adopted", "kept", "remapped")],
    ]
    monkeypatch.setattr(services._library, "mods", lambda: mods)
    expected = {m.id: m.id == "upload" for m in mods}
    assert mod_marks(app) == (True, expected)
    assert rpc(app, "mods.seen", id="upload") == {"result": None}
    services.state = UiState(services.state.path)
    assert mod_marks(app) == (False, dict.fromkeys(expected, False))


@pytest.mark.parametrize("reset", ["file", "key"])
def test_mod_marks_reset_baselines_again_then_only_new_additions_get_dots(app, services, monkeypatch, reset):
    services.state.mark_mods_seen([])
    mods = [FakeMod("old", "hoshino")]
    monkeypatch.setattr(services._library, "mods", lambda: mods)
    assert mod_marks(app) == (True, {"old": True})
    if reset == "file":
        services.state.path.unlink()
    else:
        services.state.path.write_text('{"prefs": {"voice_volume": 20}}', encoding="utf-8")
    assert mod_marks(app) == (False, {"old": False})
    assert UiState(services.state.path).seen_mods() == {"old"}
    mods.append(FakeMod("new", "hoshino"))
    assert mod_marks(app) == (True, {"old": False, "new": True})


@pytest.mark.parametrize("seen", [[], ["m1"]])
def test_mod_marks_update_preserves_existing_seen_state_and_pending_dots(app, services, monkeypatch, seen):
    services.state.mark_mods_seen(seen)
    mods = [FakeMod("m1", "hoshino"), FakeMod("pending", "hoshino", resource_type="memorialLobby")]
    monkeypatch.setattr(services._library, "mods", lambda: mods)
    expected = (True, {"m1": "m1" not in seen, "pending": True})
    assert mod_marks(app) == expected
    before = services.state.path.read_bytes()
    updated = Services(
        services.settings,
        services.data_dir,
        state=UiState(services.state.path),
        cache=object(),
        game=FakeGame(),
        catalog=services.catalog,
        library=services._library,
    )
    updated._game.resource_version = "rv2"
    try:
        updated_app = WebApp(build_api(updated), updated.events, token="tok")
        assert mod_marks(updated_app) == expected
        assert updated.state.seen_mods() == set(seen)
        assert services.state.path.read_bytes() == before
        mods.append(FakeMod("new", "hoshino"))
        assert mod_marks(updated_app) == (True, {**expected[1], "new": True})
    finally:
        updated.close()


@pytest.mark.parametrize("failure", ["json", "field", "read"])
def test_mod_marks_unreadable_state_shows_no_dots(app, services, monkeypatch, failure):
    library = services.library  # baseline m1 before adding a new mod
    mods = [*library.mods(), FakeMod("new", "hoshino")]
    monkeypatch.setattr(library, "mods", lambda: mods)
    assert mod_marks(app) == (True, {"m1": False, "new": True})
    path = services.state.path
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        if failure == "read":
            real_read = Path.read_text

            def read(self, *args, **kwargs):
                if self == path:
                    raise PermissionError("State cannot be read")
                return real_read(self, *args, **kwargs)

            patch.setattr(Path, "read_text", read)
        else:
            path.write_text("{not json" if failure == "json" else '{"seen_mods": {}}', encoding="utf-8")
        unreadable = path.read_bytes()
        assert mod_marks(app) == (False, {"m1": False, "new": False})
        assert path.read_bytes() == unreadable
    path.write_bytes(before)
    assert mod_marks(app) == (True, {"m1": False, "new": True})


def test_mod_marks_follow_ui_state_per_mod_and_survive_restart(app, services, monkeypatch):
    services.state.mark_mods_seen([])  # an existing baseline, before these two mods were added
    mods = [
        FakeMod("portrait", "hoshino", fresh=False),
        FakeMod("memorialLobby", "hoshino", resource_type="memorialLobby"),
    ]
    monkeypatch.setattr(services.library, "mods", lambda: mods)
    assert mod_marks(app) == (True, {"portrait": True, "memorialLobby": True})
    rpc(app, "ui.visit", alt="hoshino")
    assert mod_marks(app) == (True, {"portrait": True, "memorialLobby": True})
    assert rpc(app, "mods.seen", id="portrait") == {"result": None}
    assert mod_marks(app) == (True, {"portrait": False, "memorialLobby": True})
    assert rpc(app, "mods.seen", ids=["memorialLobby", "portrait", "memorialLobby"]) == {"result": None}
    services.state = UiState(services.state.path)
    assert mod_marks(app) == (False, {"portrait": False, "memorialLobby": False})
    assert services.state.seen_mods() == {"portrait", "memorialLobby"}
    assert [m.fresh for m in mods] == [False, True], "the UI never changes the library's flags"
    mods.append(FakeMod("new", "hoshino"))
    assert mod_marks(app) == (True, {"portrait": False, "memorialLobby": False, "new": True})
    mods.pop()
    assert mod_marks(app)[0] is False


@pytest.mark.parametrize(
    "params", [{}, {"id": ""}, {"id": 1}, {"ids": "mod"}, {"ids": [1]}, {"ids": [""]}, {"id": "mod", "ids": ["mod"]}]
)
def test_mods_seen_rejects_invalid_ids(app, services, params):
    assert rpc(app, "mods.seen", **params)["error"]["code"] == "bad_params"
    assert services.state.seen_mods() is None


def test_student_list_and_student_carry_the_aliases_the_search_matches(app, services):
    services.catalog.f.aliases = ["\u5c0f\u661f"]
    services.catalog.v.aliases = ["\u5c0f\u661f\uff08x\uff09"]
    for result in (
        rpc(app, "students.list")["result"]["students"][0],
        rpc(app, "student.get", key="hoshino")["result"],
    ):
        assert result["aliases"] == ["\u5c0f\u661f"]
        assert result["alts"][0]["aliases"] == ["\u5c0f\u661f\uff08x\uff09"]


def test_own_aliases_are_kept_and_listed(app, services, tmp_path):
    assert rpc(app, "students.list")["result"]["students"][0]["alts"][0]["customAliases"] == []
    kept = rpc(app, "aliases.set", student="hoshino", aliases=[" Oji  san ", "oji san", "", "<i>x</i>"])["result"]
    assert kept == ["Oji san", "<i>x</i>"]
    assert rpc(app, "students.list")["result"]["students"][0]["alts"][0]["customAliases"] == kept
    assert rpc(app, "student.get", key="hoshino")["result"]["alts"][0]["customAliases"] == kept
    # kept across launches, in the user's data folder
    assert UiState(tmp_path / "webui.json").aliases() == {"hoshino": kept}
    # past the limits nothing changes
    too_long = rpc(app, "aliases.set", student="hoshino", aliases=["x" * (ALIAS_LENGTH + 1)])["error"]
    assert too_long == {"code": "alias_too_long", "ref": "E6001", "params": {"max": ALIAS_LENGTH}}
    too_many = rpc(app, "aliases.set", student="hoshino", aliases=[f"a{i}" for i in range(ALIAS_MAX + 1)])["error"]
    assert too_many == {"code": "alias_too_many", "ref": "E6002", "params": {"max": ALIAS_MAX}}
    # repeats count once
    assert rpc(app, "aliases.set", student="hoshino", aliases=["a"] * (ALIAS_MAX + 1))["result"] == ["a"]
    assert rpc(app, "aliases.set", student="hoshino", aliases=kept)["result"] == kept
    for bad in ("x", [1], None):
        assert rpc(app, "aliases.set", student="hoshino", aliases=bad)["error"]["code"] == "bad_params"
    assert rpc(app, "aliases.set", student="nobody", aliases=["x"])["error"]["code"] == "student_not_found"
    assert rpc(app, "student.get", key="hoshino")["result"]["alts"][0]["customAliases"] == kept
    # none: the student's entry goes
    assert rpc(app, "aliases.set", student="hoshino", aliases=[])["result"] == []
    assert UiState(tmp_path / "webui.json").aliases() == {}


def test_legacy_student_aliases_migrate_to_original_only_and_skins_save_independently(app, services, tmp_path):
    path = tmp_path / "webui.json"
    legacy = {"aliases": {"hoshino": ["Original nickname"]}, "prefs": {"voice_volume": 40}, "seen_mods": []}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    before = path.read_bytes()
    skin = replace(services.catalog.v, key="hoshino_swimsuit", file_id="hoshino_swimsuit")
    services.catalog.f.alts.append(skin)

    def names(method):
        result = rpc(app, method, **({"key": "hoshino"} if method == "student.get" else {}))["result"]
        student = result["students"][0] if method == "students.list" else result
        assert "custom" not in student
        return {v["key"]: v["customAliases"] for v in student["alts"]}

    for method in ("students.list", "student.get"):
        assert names(method) == {"hoshino": ["Original nickname"], skin.key: []}
    assert path.read_bytes() == before  # Reinterpreting the stable base key needs no disk rewrite.
    assert rpc(app, "aliases.set", alt=skin.key, aliases=["Skin nickname"])["result"] == ["Skin nickname"]
    for method in ("students.list", "student.get"):
        assert names(method) == {"hoshino": ["Original nickname"], skin.key: ["Skin nickname"]}
    assert rpc(app, "aliases.set", alt="hoshino", aliases=[])["result"] == []
    assert UiState(path).aliases() == {skin.key: ["Skin nickname"]}
    services.catalog.f.alts = [skin]  # A missing original must not transfer its alias to an installed skin.
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert names("students.list") == {skin.key: []}
    assert rpc(app, "aliases.set", alt="missing", aliases=["x"])["error"]["code"] == "catalog_alt_not_found"
    assert json.loads(path.read_text())["prefs"] == legacy["prefs"]


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("student_key", ["special", "arona"])
def test_special_only_student_alias_migrates_once_to_one_scene(
    app, services, tmp_path, monkeypatch, explicit, student_key
):
    path = tmp_path / "webui.json"
    scene = replace(
        services.catalog.v, key="special:alpha", student=student_key, portrait=None, memorial_lobby="alpha", order=0
    )
    sibling = replace(scene, key="special:beta", memorial_lobby="beta", order=1)
    services.catalog.f = FakeStudent(student_key, {"en": "Special"}, None, [sibling, scene])
    monkeypatch.setattr(services.catalog, "student", lambda key: services.catalog.f)
    aliases = {student_key: ["Legacy scene name"]}
    if explicit:
        aliases[scene.key] = ["Explicit scene name"]
    legacy = {"aliases": aliases, "prefs": {"voice_volume": 40}, "seen_mods": []}
    path.write_text(json.dumps(legacy), encoding="utf-8")

    def names(method):
        result = rpc(app, method, **({"key": student_key} if method == "student.get" else {}))["result"]
        student = result["students"][0] if method == "students.list" else result
        return {v["key"]: v["customAliases"] for v in student["alts"]}

    kept = aliases.get(scene.key, aliases[student_key])
    for method in ("students.list", "student.get"):
        assert names(method) == {scene.key: kept, sibling.key: []}
    assert UiState(path).aliases() == {scene.key: kept}
    assert json.loads(path.read_text())["prefs"] == legacy["prefs"]
    # A new earlier scene or a different install's ordering cannot move a migrated name.
    earlier = replace(scene, key="special:aardvark", order=-1)
    services.catalog.f.alts.insert(0, earlier)
    assert names("students.list") == {earlier.key: [], scene.key: kept, sibling.key: []}
    assert rpc(app, "aliases.set", alt=scene.key, aliases=[])["result"] == []
    assert names("student.get") == {earlier.key: [], scene.key: [], sibling.key: []}
    # Older callers using the family argument also write a usable variant key.
    assert rpc(app, "aliases.set", student=student_key, aliases=["New name"])["result"] == ["New name"]
    assert UiState(path).aliases() == {earlier.key: ["New name"]}


def _bundle(folder: Path, stem: str, trailing: bytes = b"") -> Path:
    """A minimal UnityFS file named with the CRC of its whole content, as the game names its bundles."""
    head = b"UnityFS\x00" + (6).to_bytes(4, "big") + b"5.x.x\x002021.3\x00"
    data = head + (len(head) + 8 + 16).to_bytes(8, "big") + bytes(16)
    crc = binascii.crc32(data + trailing) & 0xFFFFFFFF
    path = folder / f"{stem}_{crc}.bundle"
    path.write_bytes(data + trailing)
    return path


def test_student_lists_the_model_prefab_bundles(app, services, monkeypatch, tmp_path):
    old = _bundle(tmp_path, "character-hoshino_original-_mxload-2024-11-18_000_assets_all")
    new = _bundle(tmp_path, "character-hoshino_original-_mxload-2025-07-25_assets_all", trailing=b"\x01\x02\x03\x04")
    broken = tmp_path / "character-hoshino_original-_mxload-2025-08-01_assets_all_12345.bundle"
    broken.write_bytes(old.read_bytes())
    monkeypatch.setattr(
        FakeGame, "_chibi_index", lambda self: {"hoshino_original": [str(old), str(new), str(broken)]}, raising=False
    )
    services.catalog.v.chibi = "hoshino_original"
    files = rpc(app, "student.get", key="hoshino")["result"]["alts"][0]["chibiFiles"]
    # newest first, each with the date and CRC state the info panel shows, judged from the header only:
    # no switch writes model bundles, so a name whose CRC does not match without trailing bytes shows ok
    assert [(Path(f["file"]), f["date"], f["crc"], f["resourceType"]) for f in files] == [
        (broken, "2025-08-01", "ok", "chibi"),
        (new, "2025-07-25", "fixed", "chibi"),
        (old, "2024-11-18", "ok", "chibi"),
    ]
    assert files[2]["size"] == old.stat().st_size
    services.catalog.v.chibi = None
    assert rpc(app, "student.get", key="hoshino")["result"]["alts"][0]["chibiFiles"] == []


def test_catalog_follows_the_selected_server(tmp_path: Path):
    settings = Settings(tmp_path / "config.toml")
    settings.set("file_source", "windows_japan")
    s = Services(
        settings,
        tmp_path,
        state=UiState(tmp_path / "webui.json"),
        cache=object(),
        game=FakeGame(),
        library=FakeLibrary(),
    )
    try:
        assert s.catalog.server == "japan"
        settings.set("file_source", "windows_global")
        s.reload_game()
        assert s.catalog.server == "global"
    finally:
        s.close()


def test_consent_controls_cache_headers(app, services):
    _, headers, body = call(app, "/asset/ui/sprite/Common/Common_Icon_Back.png")
    assert body == b"\x89PNG sprite" and headers["Cache-Control"] == "no-store"
    services.state.set_consent(True)
    assert call(app, "/asset/ui/sprite/Common/Common_Icon_Back.png")[1]["Cache-Control"].startswith("private")
    # heavy assets are never cacheable
    assert call(app, "/asset/art/officialThumbnail/X.png")[1]["Cache-Control"] == "no-store"


def test_asset_routes(app):
    assert call(app, "/asset/ui/sprite/Common/Missing.png")[0] == "404 Not Found"
    assert json.loads(call(app, "/asset/ui/textures.json")[2]) == {"UITex_A": "/asset/ui/texture/UITex_A.png"}
    assert json.loads(call(app, "/asset/ui/layout/UIRoot.json?path=A/B")[2])["name"] == "B"
    assert call(app, "/asset/spine/portrait/hoshino_spr/hoshino_spr.atlas")[2] == b"atlas"
    assert call(app, "/asset/spine/portrait/hoshino_spr/skeleton.skel")[2] == b"skel"
    assert call(app, "/asset/spine/portrait/hoshino_spr/other.png")[0] == "404 Not Found"


def test_preview_failures_are_logged_in_release_sessions(app, services, caplog):
    services.debug = False
    result = rpc(
        app,
        "preview.failed",
        url="/asset/spine/memorialLobby/shun_home/revision/home.skel",
        step="draw",
        error="Unsupported lobby Spine version: 3.8.75\n" + "x" * 9000,
    )
    assert result == {"result": None}
    assert "shun_home/revision/home.skel" in caplog.text
    assert '"step": "draw"' in caplog.text
    assert "Unsupported lobby Spine version: 3.8.75\\n" in caplog.text
    assert len(caplog.records[-1].message) < 8500


def test_another_installs_skeleton_is_read_from_its_own_files(app, services, monkeypatch, tmp_path):
    from bmpt.library.records import Pin

    current = Pin("/games/global", tmp_path / "global", (tmp_path / "global",), "global")
    other = Pin("/games/japan", tmp_path / "japan", (tmp_path / "japan",), "japan")
    services.library.pins = [current, other]
    made = []

    class OtherGame(FakeGame):
        def __init__(self, dirs, private=False):
            # never the shared cache: it is keyed by the resource version, which two installs may share
            assert private
            made.append(dirs)

        def spine_files(self, resource_type, core):
            return {f"{core}.skel": b"japan skel"}

    monkeypatch.setattr(services, "_make_game", OtherGame)
    # the core in another install: that install's own files, its GameAssets made once
    assert json.loads(call(app, f"/asset/spine/portrait/hoshino_spr@{other.id}/files.json")[2]) == ["hoshino_spr.skel"]
    assert call(app, f"/asset/spine/portrait/hoshino_spr@{other.id}/skeleton.skel")[2] == b"japan skel"
    assert made == [[tmp_path / "japan"]]
    # the same path without the id, or with the current install's: the current install's files
    assert call(app, "/asset/spine/portrait/hoshino_spr/skeleton.skel")[2] == b"skel"
    assert call(app, f"/asset/spine/portrait/hoshino_spr@{current.id}/skeleton.skel")[2] == b"skel"
    assert call(app, "/asset/spine/portrait/hoshino_spr@000000000000/files.json")[0] == "404 Not Found"


def test_mod_skeleton_is_the_one_named_by_the_mods_core(app, services, monkeypatch):
    # a memorial lobby mod holds the character's skeleton and its background's
    bundle = Path("assets-_mx-spinelobbies-hoshino_home-_mxdependency-2026-01-01_assets_all_1.bundle")
    monkeypatch.setattr(services.library, "preview_bundles", lambda mod_id: [bundle], raising=False)
    monkeypatch.setattr(
        services.game,
        "spine_files_from",
        lambda bundles: {
            "Hoshino_home.skel": b"main",
            "Hoshino_home.atlas": b"main atlas",
            "Hoshino_home_bg.skel": b"bg",
            "Hoshino_home_bg.atlas": b"bg atlas",
        },
        raising=False,
    )
    assert call(app, "/asset/spine/mod/m1/skeleton.skel")[2] == b"main"
    assert call(app, "/asset/spine/mod/m1/skeleton.atlas")[2] == b"main atlas"


def test_official_skeleton_route_reads_the_librarys_official_parts(app, services, monkeypatch, tmp_path):
    bundle = _bundle(tmp_path, "official.bundle")
    requested = []

    def official_bundles(core_name, pin=None):
        requested.append(core_name)
        return [bundle]

    def spine_files_from(bundles):
        assert bundles == [bundle]
        return {
            "hoshino_spr.skel": b"official skel",
            "hoshino_spr.atlas": b"official atlas",
            "hoshino_spr.png": b"official png",
        }

    monkeypatch.setattr(services.library, "official_bundles", official_bundles, raising=False)
    monkeypatch.setattr(services.game, "spine_files_from", spine_files_from, raising=False)
    for name, expected in [
        ("skeleton.skel", b"official skel"),
        ("skeleton.atlas", b"official atlas"),
        ("hoshino_spr.png", b"official png"),
    ]:
        status, headers, body = call(app, f"/asset/spine/official-portrait/hoshino_spr/{name}")
        assert status == "200 OK" and body == expected
        assert headers["Cache-Control"] == "no-store"
    assert requested and set(requested) == {"hoshino_spr"}
    assert json.loads(call(app, "/asset/spine/official-portrait/hoshino_spr/files.json")[2]) == [
        "hoshino_spr.atlas",
        "hoshino_spr.png",
        "hoshino_spr.skel",
    ]
    assert call(app, "/asset/spine/portrait/hoshino_spr/skeleton.skel")[2] == b"skel"
    assert call(app, "/asset/spine/official/hoshino_spr/skeleton.skel")[0] == "404 Not Found"


@pytest.mark.parametrize(
    "resource_type", ["portrait", "memorialLobby", "mod", "official-portrait", "official-memorialLobby"]
)
def test_spine_revision_routes_reject_switched_files(app, services, monkeypatch, tmp_path, resource_type, caplog):
    bundle = _bundle(tmp_path, "assets-_mx-spinecharacters-hoshino_spr-_mxdependency-2026-01-01_assets_all")
    monkeypatch.setattr(services.game, "spine_cores", lambda resource_type: {"hoshino_spr": [bundle]}, raising=False)
    monkeypatch.setattr(
        services.game,
        "spine_files_from",
        lambda paths: {
            "hoshino_spr.skel": paths[0].read_bytes(),
            "hoshino_spr.atlas": paths[0].read_bytes(),
            "Pages/portrait.png": paths[0].read_bytes(),
        },
        raising=False,
    )
    monkeypatch.setattr(
        services.game, "memorial_lobby_info", lambda core: {"content": bundle.read_bytes().hex()}, raising=False
    )
    monkeypatch.setattr(services.library, "preview_bundles", lambda mod: [bundle], raising=False)
    monkeypatch.setattr(services.library, "official_bundles", lambda core, pin=None: [bundle], raising=False)
    prefix = f"/asset/spine/{resource_type}/hoshino_spr"
    before = json.loads(call(app, prefix + "/manifest.json")[2])["revision"]
    expected = bundle.read_bytes()
    assert call(app, f"{prefix}/{before}/skeleton.skel")[2] == expected
    bundle.write_bytes(expected + b"changed")
    for name in ("skeleton.skel", "skeleton.atlas", "Pages/portrait.png", "files.json", "memorial-lobby.json"):
        assert call(app, f"{prefix}/{before}/{name}")[0] == "404 Not Found"
    after = json.loads(call(app, prefix + "/manifest.json")[2])["revision"]
    assert after != before
    assert "Spine revision changed" in caplog.text and before in caplog.text and after in caplog.text
    for name in ("skeleton.skel", "skeleton.atlas", "Pages/portrait.png"):
        status, headers, body = call(app, f"{prefix}/{after}/{name}")
        assert status == "200 OK" and body == bundle.read_bytes()
        assert headers["Cache-Control"] == "no-store"
    if resource_type == "memorialLobby":
        assert json.loads(call(app, f"{prefix}/{after}/memorial-lobby.json")[2])["content"] == bundle.read_bytes().hex()


def test_a_texture_only_mod_previews_on_the_rig_its_textures_were_drawn_for(app, services, monkeypatch, tmp_path):
    from bmpt.library import fingerprint

    old = "page.png\nsize: 16,16\nfilter: Linear,Linear\npart\n  bounds: 1,1,4,4\n"
    new = "Page.png\nsize: 16,16\nfilter: Linear,Linear\npart\n  bounds: 8,8,4,4\n"
    bundle = _bundle(tmp_path, "assets-_mx-spinecharacters-hoshino_spr-_mxdependency-2026-01-01_assets_all")
    monkeypatch.setattr(
        services.game,
        "spine_files_from",
        lambda paths: {"Hoshino_spr.atlas": new.encode(), "Hoshino_spr.skel": b"new skeleton", "Page.png": b"page"},
        raising=False,
    )
    monkeypatch.setattr(services.library, "preview_bundles", lambda mod: [bundle], raising=False)
    prefix = "/asset/spine/mod/m1"
    plain = json.loads(call(app, prefix + "/manifest.json")[2])["revision"]
    assert call(app, f"{prefix}/{plain}/skeleton.skel")[2] == b"new skeleton"
    entry = {**fingerprint.atlas(old.encode()), "skeleton": base64.b64encode(b"old skeleton").decode()}
    monkeypatch.setattr(
        services.library, "recorded_rig", lambda mod, atlases=None: {"hoshino_spr.atlas": entry}, raising=False
    )
    drawn = json.loads(call(app, prefix + "/manifest.json")[2])["revision"]
    assert drawn != plain  # a preview drawn on the official rig before is drawn again
    assert call(app, f"{prefix}/{drawn}/skeleton.skel")[2] == b"old skeleton"
    assert call(app, f"{prefix}/{drawn}/skeleton.atlas")[2] == old.encode()
    assert call(app, f"{prefix}/{drawn}/page.png")[2] == b"page"  # the page as the recorded atlas names it
    # a rig kept in the archive (several layouts of the core): the preview is drawn again when the archive changes
    monkeypatch.setattr(services.library, "rig_stamp", lambda mod: "kept 1", raising=False)
    kept = json.loads(call(app, prefix + "/manifest.json")[2])["revision"]
    monkeypatch.setattr(services.library, "rig_stamp", lambda mod: "kept 2", raising=False)
    assert len({drawn, kept, json.loads(call(app, prefix + "/manifest.json")[2])["revision"]}) == 3
    monkeypatch.setattr(services.library, "rig_stamp", lambda mod: "", raising=False)
    # the official atlas as the textures follow it: drawn as the files have it
    monkeypatch.setattr(
        services.game,
        "spine_files_from",
        lambda paths: {"Hoshino_spr.atlas": old.encode(), "Hoshino_spr.skel": b"new skeleton", "Page.png": b"page"},
        raising=False,
    )
    assert call(app, f"{prefix}/{drawn}/skeleton.skel")[2] == b"new skeleton"


@pytest.mark.parametrize("resource_type", ["portrait", "memorialLobby"])
def test_live_spine_files_are_read_in_the_librarys_order(app, services, monkeypatch, tmp_path, resource_type):
    name = "hoshino_spr" if resource_type == "portrait" else "hoshino_home"
    official = _bundle(tmp_path, "assets-_mx-spinelobbies-b-_mxdependency-2026-01-01_assets_all")
    mod = _bundle(tmp_path, "assets-_mx-spinelobbies-a-_mxdependency-2026-01-01_assets_all", b"x")
    monkeypatch.setattr(services.game, "spine_cores", lambda k: {name: [mod, official]}, raising=False)
    seen = []
    monkeypatch.setattr(
        services.game,
        "spine_files_from",
        lambda paths: seen.append(list(paths)) or {f"{name}.skel": b"skeleton"},
        raising=False,
    )
    # a library that knows nothing of the core: the game's own order
    first = json.loads(call(app, f"/asset/spine/{resource_type}/{name}/manifest.json")[2])["revision"]
    assert call(app, f"/asset/spine/{resource_type}/{name}/{first}/skeleton.skel")[0] == "200 OK"
    assert seen[-1] == [mod, official]
    # the library puts the part that carries a mod last: the revision and the files follow that order
    services.library.live[name] = [official, mod]
    second = json.loads(call(app, f"/asset/spine/{resource_type}/{name}/manifest.json")[2])["revision"]
    assert second != first
    assert call(app, f"/asset/spine/{resource_type}/{name}/{second}/skeleton.skel")[0] == "200 OK"
    assert seen[-1] == [official, mod]
    assert call(app, f"/asset/spine/{resource_type}/{name}/skeleton.skel")[0] == "200 OK"
    assert seen[-1] == [official, mod], "legacy routes use the same composition as the manifest"


def test_live_portrait_survives_cache_clear(app, services, monkeypatch, tmp_path):
    from bmpt.gameassets import AssetCache, GameAssets

    game_dir = tmp_path / "game"
    game_dir.mkdir()
    official = _bundle(game_dir, "assets-_mx-spinecharacters-ibuki_spr-_mxdependency-2026-01-01_001_assets_all")
    mod = _bundle(game_dir, "assets-_mx-spinecharacters-ibuki_spr-_mxdependency-2026-01-01_000_assets_all", b"magenta")
    cache = AssetCache(root=tmp_path / "cache", allowed=True)
    services._cache = cache
    services._game = GameAssets([game_dir], cache)
    services.library.live["ibuki_spr"] = [official, mod]
    reads = []

    def extract(paths):
        reads.append(list(paths))
        return {
            "Ibuki_spr.skel": b"skeleton",
            "Ibuki_spr.atlas": b"page.png\nsize: 1,1\n",
            "page.png": paths[-1].read_bytes(),
        }

    monkeypatch.setattr("bmpt.gameassets.service.extract_spine", extract)

    def no_preview(*args, **kwargs):
        pytest.fail("A current portrait must not need a mod preview or kept originals")

    monkeypatch.setattr(services.library, "preview_bundles", no_preview, raising=False)
    monkeypatch.setattr(services.library, "official_bundles", no_preview, raising=False)
    prefix = "/asset/spine/portrait/ibuki_spr"
    revision = json.loads(call(app, prefix + "/manifest.json")[2])["revision"]
    for clear in (False, True):
        if clear:
            cleared = rpc(app, "settings.clearCache")["result"]
            assert cleared["previewCache"] is True
        assert json.loads(call(app, prefix + "/manifest.json")[2])["revision"] == revision
        for name, expected in (
            ("skeleton.skel", b"skeleton"),
            ("skeleton.atlas", b"page.png\nsize: 1,1\n"),
            ("page.png", mod.read_bytes()),
        ):
            status, headers, body = call(app, f"{prefix}/{revision}/{name}")
            assert (status, body) == ("200 OK", expected)
            assert headers["Cache-Control"] == "no-store"
    assert reads == [[official, mod], [official, mod]], "cold extraction keeps the manifest's merge order"


@pytest.mark.parametrize(
    "failure, status",
    [
        (ServiceError("dev_path_outside", path="refused bundle"), "404 Not Found"),
        (OSError("unreadable live bundle"), "500 Internal Server Error"),
    ],
)
def test_asset_failures_log_the_request_and_cause(app, services, monkeypatch, caplog, failure, status):
    def refused(core, pin=None):
        raise failure

    monkeypatch.setattr(services.library, "live_bundles", refused)
    assert call(app, "/asset/spine/portrait/ibuki_spr/manifest.json")[0] == status
    assert str(failure) in caplog.text and "ibuki_spr/manifest.json" in caplog.text
    if isinstance(failure, ServiceError):
        assert failure.params["path"] in caplog.text


def test_atlas_route_revalidates_and_reports_failure(app, services, monkeypatch, tmp_path, caplog):
    from bmpt.gameassets import AssetCache, GameAssets

    services.state.set_consent(True)
    assert call(app, "/asset/ui/atlases.json")[1]["Cache-Control"] == "no-store"
    services._game = GameAssets([tmp_path], AssetCache(root=tmp_path / "cache", allowed=True))
    assert call(app, "/asset/ui/atlases.json")[0] == "404 Not Found"
    assert "No UI atlas bundles" in caplog.text
    assert not (tmp_path / "cache").exists()


def test_missing_official_spine_returns_404(app, services, monkeypatch):
    def missing(core, pin=None):
        raise ServiceError("official_unavailable", file=core)

    monkeypatch.setattr(services.library, "official_bundles", missing, raising=False)
    for name in ("manifest.json", "skeleton.skel", "skeleton.atlas", "portrait.png"):
        status, headers, _ = call(app, f"/asset/spine/official-portrait/hoshino_spr/{name}")
        # the page learns the refusal's code, never its parameters
        assert status == "404 Not Found" and headers["X-BAMT-Error"] == "official_unavailable"
        assert "hoshino_spr" not in json.dumps(headers)
    status, headers, _ = call(app, "/asset/chibi/hoshino.png")  # no such route: no refusal to explain
    assert status == "404 Not Found" and "X-BAMT-Error" not in headers


@pytest.mark.parametrize("resource_type, core", [("portrait", "hoshino_spr"), ("memorialLobby", "hoshino_home")])
def test_current_mod_and_ui_routes_do_not_wait_for_library_preview(app, services, monkeypatch, resource_type, core):
    entered, release = threading.Event(), threading.Event()

    def preview(mod_id):
        entered.set()
        assert release.wait(5), "Test did not release the preview"
        raise ServiceError("official_unavailable", file="missing original")

    monkeypatch.setattr(services.library, "preview_bundles", preview, raising=False)
    monkeypatch.setattr(
        services.library,
        "state",
        lambda key: {
            "files": [{"resource_type": resource_type, "applied": "mod:m1", "official": False, "restorable": False}]
        },
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(call, app, "/asset/spine/mod/m1/skeleton.skel")
        try:
            assert entered.wait(1)
            resource_type = {"portrait": "portrait", "memorialLobby": "memorialLobby"}[resource_type]
            for path in (
                f"/asset/spine/{resource_type}/{core}/skeleton.skel",
                "/asset/ui/atlases.json",
                "/asset/ui/sprite/Common/Common_Icon_Back.png",
            ):
                assert pool.submit(call, app, path).result(timeout=1)[0] == "200 OK"
            data = pool.submit(rpc, app, "student.get", key="hoshino").result(timeout=1)
            assert data["result"]["alts"][0]["state"]["files"][0]["applied"] == "mod:m1"
        finally:
            release.set()
        assert pending.result(timeout=1)[0] == "404 Not Found"


@pytest.mark.parametrize("held", [False, True])
def test_a_new_library_prunes_its_kept_originals_once(tmp_path, monkeypatch, held):
    # held: the App's start (build) holds the prune and the start scan until the first screen is revealed
    pruned = []

    class Library:
        def __init__(self, *args, **kwargs):
            pass

        def mods(self):
            return []

        def prune(self):
            pruned.append(self)
            return [tmp_path / "originals" / "a.bundle"]

        def judge_unfinished(self):
            return 0

    monkeypatch.setattr("bmpt.library.ModLibrary", Library)
    s = Services(
        Settings(tmp_path / "config.toml"),
        tmp_path,
        state=UiState(tmp_path / "webui.json"),
        cache=object(),
        game=FakeGame(),
        catalog=FakeCatalog(),
    )
    s.state.set_scan_consent(True)
    scans = []
    monkeypatch.setattr(s.scanner, "request", lambda *args, **kwargs: scans.append(args))
    if held:
        s.hold_maintenance()
    try:
        library = s.library
        assert s.library is library
        if held:
            time.sleep(0.2)
            assert pruned == [] and s._prune_job is None and scans == []
            return
        deadline = time.monotonic() + 5
        while (not pruned or s.jobs.busy()) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert pruned == [library] and scans
    finally:
        s.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_startup_maintenance_waits_for_reveal_and_respects_the_preference(services, monkeypatch, enabled):
    calls, finished = [], threading.Event()
    services.state.set_scan_consent(enabled)
    monkeypatch.setattr(services, "start_watch", lambda: None)
    monkeypatch.setattr(services.scanner, "request", lambda *args: calls.append("scan"))
    monkeypatch.setattr(services.library, "prune", lambda: calls.append("prune") or [])
    # the official portrait rigs are kept after the prune, with the same consent, and stop at shutdown
    monkeypatch.setattr(
        services.library,
        "archive_rigs",
        lambda cancel: calls.append("rigs" if "prune" in calls and cancel() is False else "rigs too early") or 0,
        raising=False,
    )
    warm = services._warm

    def warmed():
        try:
            warm()
        finally:
            finished.set()

    monkeypatch.setattr(services, "_warm", warmed)
    services.start()
    assert services.library is not None
    assert calls == [] and services._prune_job is None
    services.ready()
    assert finished.wait(5)
    if enabled:
        assert services.jobs.wait(services._prune_job, 5)
        assert services.jobs.get(services._prune_job).state == "done"
        assert sorted(calls) == ["prune", "rigs", "scan"]
        assert services.timings.snapshot()["library.prune"]["count"] == 1
        assert services.timings.snapshot()["library.rigs"]["count"] == 1
    else:
        assert calls == [] and services._prune_job is None
        assert services.request_scan(dismissed=True) is None
    services.ready()
    assert sorted(calls) == (["prune", "rigs", "scan"] if enabled else [])


def test_a_prune_due_before_the_first_screen_waits_for_the_maintenance(services, monkeypatch):
    pruned, due = [], [True]
    monkeypatch.setattr(services, "start_watch", lambda: None)
    monkeypatch.setattr(services.scanner, "request", lambda *args, **kwargs: None)
    monkeypatch.setattr(services.library, "take_prune_due", lambda: due and due.pop(), raising=False)
    monkeypatch.setattr(services.library, "archive_rigs", lambda cancel: 0, raising=False)
    monkeypatch.setattr(services, "_start_prune", lambda library: pruned.append(library))
    services.start()
    job = services.submit("mods.prepareCatalogs", lambda log, progress: None, writes="game")
    assert services.jobs.wait(job, 5)
    assert pruned == [] and due == [True]
    services._startup_ready = True
    services._warm()
    assert pruned == [services.library] and due == []


@pytest.mark.parametrize("consent", [True, False])
def test_startup_repairs_what_older_builds_left_without_the_crc_silently(services, monkeypatch, consent):
    # With or without the scan consent, once the first screen is revealed, as a game writer job; nothing asked
    calls, finished = [], threading.Event()
    services.state.set_scan_consent(consent)
    monkeypatch.setattr(services, "start_watch", lambda: None)
    monkeypatch.setattr(services.scanner, "request", lambda *args: None)
    monkeypatch.setattr(services.library, "prune", lambda: [])
    monkeypatch.setattr(services.library, "archive_rigs", lambda cancel: 0, raising=False)
    monkeypatch.setattr(
        services.library, "crc_repair_due", lambda: {"due": True, "entries": [{"core": "a_spr"}]}, raising=False
    )
    monkeypatch.setattr(
        services.library, "repair_crc", lambda log=None, progress=None: calls.append("repair"), raising=False
    )
    warm, start, started = services._warm, services._start_crc_repair, []

    def warmed():
        try:
            warm()
        finally:
            finished.set()

    monkeypatch.setattr(services, "_warm", warmed)
    monkeypatch.setattr(services, "_start_crc_repair", lambda library: started.append(start(library)) or started[-1])
    services.start()
    services.ready()
    assert finished.wait(5)
    assert services.jobs.wait(started[0], 5) and services.jobs.get(started[0]).state == "done"
    assert calls == ["repair"]


def test_startup_crc_repair_is_left_for_the_next_start_while_a_classic_window_is_open(services, monkeypatch):
    calls = []
    monkeypatch.setattr(
        services.library, "crc_repair_due", lambda: {"due": True, "entries": [{"core": "a_spr"}]}, raising=False
    )
    monkeypatch.setattr(
        services.library, "repair_crc", lambda log=None, progress=None: calls.append("repair"), raising=False
    )
    monkeypatch.setattr(services, "classic_open", lambda: True)
    job = services._start_crc_repair(services.library)
    assert services.jobs.wait(job, 5) and services.jobs.get(job).state == "done"
    assert calls == []
    monkeypatch.setattr(services.library, "crc_repair_due", lambda: {"due": False, "entries": []}, raising=False)
    assert services._start_crc_repair(services.library) is None


def test_startup_preferences_round_trip_and_update_info(app, services):
    prefs = rpc(app, "settings.get")["result"]
    assert "startupChecks" not in prefs and prefs["startupUpdate"] is True
    assert rpc(app, "settings.set", key="startupUpdate", value=False)["result"]["startupUpdate"] is False
    assert rpc(app, "settings.set", key="startupChecks", value=False)["error"]["code"] == "bad_params"
    saved = UiState(services.data_dir / "webui.json")
    assert saved.flag("startup_update") is False
    assert rpc(app, "app.info")["result"]["startupUpdate"] is False
    assert "startupChecks" not in rpc(app, "app.info")["result"]


def test_free_memory_preference_defaults_off_and_round_trips(app, services):
    assert rpc(app, "settings.get")["result"]["freeMemory"] is False
    assert rpc(app, "settings.set", key="freeMemory", value=True)["result"]["freeMemory"] is True
    assert UiState(services.data_dir / "webui.json").flag("free_memory") is True
    assert rpc(app, "settings.set", key="freeMemory", value="yes")["error"]["code"] == "bad_params"


def test_app_info_reports_only_consented_current_ui_cache(app, services, tmp_path):
    from bmpt.gameassets import AssetCache

    cache = services._cache = AssetCache(root=tmp_path / "cache", allowed=True)
    cache.put("ui", b"cached", version="old")
    services.state.set_consent(True)
    assert rpc(app, "app.info")["result"]["uiCached"] is False
    cache.put("ui", b"cached", version=services.game.resource_version)
    assert rpc(app, "app.info")["result"]["uiCached"] is True
    services.set_consent(False)
    assert rpc(app, "app.info")["result"]["uiCached"] is False


def test_initial_html_selects_the_cached_loading_style_before_any_rpc(app, services, tmp_path):
    from bmpt.gameassets import AssetCache

    app.ui_cached = services.ui_cached
    services._cache = cache = AssetCache(root=tmp_path / "cache", allowed=True)
    cache.put("ui", b"cached", version=services.game.resource_version)
    body = call(app, "/index.html")[2]
    assert b'class="loading full on neutral"' in body
    assert b'class="loading-fallback"' not in body
    services.state.set_consent(True)
    body = call(app, "/index.html")[2]
    assert b'class="loading full on"' in body
    assert b'class="loading-fallback"' not in body
    assert b'class="loading-plain"' not in body
    cache.clear()
    assert b'class="loading full on neutral"' in call(app, "/index.html")[2]


def test_startup_timings_are_bounded_named_and_recorded_in_seconds(app, services, monkeypatch):
    ready = []
    monkeypatch.setattr(services, "ready", lambda: ready.append(True))
    assert rpc(
        app,
        "app.ready",
        timings={
            "boot": 1250,
            "fonts": 20,
            "fallback-loading": 50,
            "sprite-loading": 1200,
            "private/path": 1,
            "settings": True,
            "info": -1,
            "strings": float("nan"),
            "mod-state": float("inf"),
        },
    ) == {"result": None}
    assert ready == [True]
    assert rpc(app, "app.timings")["result"] == services.timings.snapshot()
    measured = {key: value for key, value in services.timings.snapshot().items() if key.startswith("page.")}
    assert measured == {
        "page." + key: {"seconds": seconds, "count": 1, "max": seconds}
        for key, seconds in {"boot": 1.25, "fonts": 0.02, "fallback-loading": 0.05, "sprite-loading": 1.2}.items()
    }
    assert rpc(app, "app.ready", timings=[])["error"]["code"] == "bad_params"


def test_lobby_warm_builds_the_prefab_index_once_per_game(app, services, monkeypatch):
    calls, cabs, release = [], [], threading.Event()

    def prefabs(game):
        calls.append(game)
        release.wait(5)
        return {}

    monkeypatch.setattr(FakeGame, "_memorial_lobby_prefabs", prefabs, raising=False)
    # Dependencies must remain demand-driven instead of scanning every CAB at startup.
    monkeypatch.setattr(
        FakeGame, "_cab_index", lambda game, everything=False: cabs.append((game, everything)) or {}, raising=False
    )
    first = services.game
    # answered at once while the index is built in the background; a second call does not start another build
    assert "error" not in rpc(app, "memorialLobby.warm") and "error" not in rpc(app, "memorialLobby.warm")
    release.set()
    for thread in [t for t in threading.enumerate() if t.name == "lobby-warm"]:
        thread.join(5)
    assert calls == [first] and cabs == []
    # another game (a new game folder or file source) is warmed again
    services._game = FakeGame()
    rpc(app, "memorialLobby.warm")
    for thread in [t for t in threading.enumerate() if t.name == "lobby-warm"]:
        thread.join(5)
    assert calls == [first, services._game]
    # without a game nothing is started
    monkeypatch.setattr(services, "game_found", lambda: False)
    services._game = FakeGame()
    assert "error" not in rpc(app, "memorialLobby.warm")
    assert len(calls) == 2


def test_static_files_stay_inside_web_dir(app, tmp_path):
    app.static_dir = tmp_path
    (tmp_path / "index.html").write_text("<html>")
    assert call(app, "/")[2] == b"<html>"
    assert call(app, "/../config.toml")[0] == "404 Not Found"


def test_job_runs_and_reports_events(services):
    q = services.events.subscribe()
    job_id = services.jobs.submit(
        "apply",
        lambda log, progress, **p: services.library.apply(log=log, progress=progress, **p),
        alt_id="hoshino",
        source="mod:m1",
    )
    events = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not any(e[0] in ("job.done", "job.failed") for e in events):
        try:
            events.append(q.get(timeout=0.2))
        except Exception:
            pass
    kinds = [e[0] for e in events]
    assert kinds[:2] == ["job.queued", "job.started"] and kinds[-1] == "job.done"
    assert {"id": job_id, "lines": ["applying"]} in [e[1] for e in events if e[0] == "job.log"]
    assert services.jobs.get(job_id).result == {"applied": "mod:m1"}


def test_job_failure_keeps_worker_alive():
    bus = EventBus()
    jobs = JobRunner(bus)

    def boom(log, progress):
        raise ServiceError("game_file_locked", file="x")

    bad = jobs.submit("x", boom)
    good = jobs.submit("y", lambda log, progress: 42)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and jobs.get(good).state != "done":
        time.sleep(0.02)
    assert jobs.get(bad).error == {"code": "game_file_locked", "ref": "E2005", "params": {"file": "x"}}
    assert jobs.get(good).result == 42
    jobs.shutdown()


def test_sse_stream_delivers_events():
    bus = EventBus()
    stream = bus.stream(heartbeat=0.1)
    assert next(stream).startswith(b"retry:")
    threading.Timer(0.05, lambda: bus.publish("drop", {"paths": ["a"]})).start()
    chunk = next(stream)
    while chunk.startswith(b":"):
        chunk = next(stream)
    assert chunk == b'event: drop\ndata: {"paths":["a"]}\n\n'
    bus.close()


def test_ui_strings_fall_back_key_by_key():
    zh = ui_strings("zh-CN")
    en = ui_strings("en-US")
    assert zh["webui.tab.memorialLobby"] == "记忆大厅"
    assert en["webui.tab.chibi"] == "Chibi"
    assert set(zh) == set(en)
    assert all("·" not in v and "・" not in v for v in zh.values())
    # Traditional Chinese falls back to English, not to Simplified Chinese (i18n.fallback_language); Korean and
    # Japanese too, key by key: until its locale file ships a language shows the English strings, then its own,
    # never the Simplified Chinese ones
    for lang in ("zh-TW", "ja-JP", "ko-KR", "th-TH"):
        shipped = lang in offered_languages()
        assert (ui_strings(lang)["webui.tab.memorialLobby"] != en["webui.tab.memorialLobby"]) is shipped, lang
        assert ui_strings(lang)["webui.tab.memorialLobby"] != zh["webui.tab.memorialLobby"], lang
        assert set(ui_strings(lang)) == set(en), lang
    assert ui_strings("zh-TW")["webui.tab.memorialLobby"] == "紀念大廳"
    assert ui_strings("ja-JP")["webui.tab.memorialLobby"] == "メモリアルロビー"
    # a shipped translation: the Global client's own Korean term
    assert ui_strings("ko-KR")["webui.tab.memorialLobby"] == "메모리얼 로비"
    assert ui_strings("zh-SG")["webui.tab.memorialLobby"] == "记忆大厅"


def test_cookie_found_among_unparsable_cookies(app):
    _, headers, _ = call(app, "/?t=tok", token=None)
    ours = headers["Set-Cookie"].split(";")[0]
    status, _, _ = call(app, "/api/rpc", "POST", {"method": "app.info"}, token=None, cookie=f'junk="a;b; x=[1]; {ours}')
    assert status == "200 OK"


def test_non_ascii_token_is_refused_not_crashed(app):
    assert call(app, "/api/rpc", "POST", {"method": "app.info"}, token="星野")[0] == "403 Forbidden"
    assert call(app, "/?t=星野", token=None)[0] == "403 Forbidden"


def test_student_list_view_keeps_only_valid_fields():
    assert student_list_view(None) == {
        "group_alts": False,
        "mods": "all",
        "releaseStatus": "all",
        "sort": "recent",
        "order": "desc",
        "filters": {},
    }
    view = student_list_view(
        {
            "group_alts": True,
            "mods": "none",
            "releaseStatus": "maybe",
            "sort": "name",
            "extra": 1,
            "filters": {"memorialLobby": ["no", "no", "x"], "kind": "npc", "favorite": [], "bogus": ["yes"]},
        }
    )
    assert view == {
        "group_alts": True,
        "mods": "none",
        "releaseStatus": "all",
        "sort": "name",
        "order": "asc",
        "filters": {"memorialLobby": ["no"]},
    }
    assert student_list_view({"sort": "mods", "order": "asc"})["order"] == "asc"


def test_student_list_view_is_kept_across_launches(app, services, tmp_path):
    assert rpc(app, "settings.get")["result"]["studentList"]["sort"] == "recent"
    sent = {
        "groupAlts": True,
        "releaseStatus": "yes",
        "sort": "added",
        "order": "asc",
        "filters": {"portrait": ["replaced"]},
    }
    saved = rpc(app, "settings.set", key="studentList", value=sent)["result"]["studentList"]
    assert saved == {"mods": "all", **sent}
    # a new launch reads the same file
    legacy = {
        "group_alts": True,
        "releaseStatus": "yes",
        "sort": "added",
        "order": "asc",
        "filters": {"portrait": ["replaced"]},
    }
    assert student_list_view(UiState(tmp_path / "webui.json").get("student_list")) == {"mods": "all", **legacy}


@pytest.mark.parametrize("resource_type", [["student"], ["npc"], ["student", "npc"]])
@pytest.mark.parametrize("recruit", ["all", "yes", "no"])
def test_saved_student_list_type_filter_is_dropped_on_load_and_save(app, services, tmp_path, resource_type, recruit):
    kept = {
        "group_alts": True,
        "mods": "none",
        "releaseStatus": recruit,
        "sort": "name",
        "order": "desc",
        "filters": {"favorite": ["no"], "portrait": ["replaced"]},
    }
    legacy = {**kept, "filters": {**kept["filters"], "kind": resource_type}}
    services.state.set("student_list", legacy)
    services.state.set("voice_volume", 35)
    services.state = UiState(tmp_path / "webui.json")
    sent = {key: value for key, value in kept.items() if key not in ("group_alts", "releaseStatus")}
    sent.update(groupAlts=True, releaseStatus=recruit)
    assert rpc(app, "settings.get")["result"]["studentList"] == sent
    assert (
        rpc(app, "settings.set", key="studentList", value={**sent, "filters": legacy["filters"]})["result"][
            "studentList"
        ]
        == sent
    )
    reloaded = UiState(tmp_path / "webui.json")
    assert reloaded.get("student_list") == kept
    assert reloaded.get("voice_volume") == 35


def test_settings_offer_the_languages_with_a_locale_file(app, services, tmp_path, monkeypatch):
    from ba_modding_toolkit.i18n import i18n_manager
    from bmpt.webui import api as webui_api

    locales = tmp_path / "locales"
    locales.mkdir()
    for code, name in (("zh-CN", "简体中文"), ("en-US", "English"), ("ko-KR", "한국어"), ("th-TH", "ไทย")):
        (locales / f"{code}.json").write_text(json.dumps({"webui": {"languageName": name}}), encoding="utf-8")
    monkeypatch.setattr(webui_api, "get_locale_dir", lambda: locales)
    monkeypatch.setattr(webui_api, "offered_languages", lambda: offered_languages(locales))
    monkeypatch.setattr(i18n_manager, "lang", i18n_manager.lang)  # restored after the test
    languages = rpc(app, "settings.get")["result"]["languages"]
    assert languages == [
        {"code": "zh-CN", "name": "简体中文"},
        {"code": "en-US", "name": "English"},
        {"code": "ko-KR", "name": "한국어"},
        {"code": "th-TH", "name": "ไทย"},
    ]
    # a known language without its locale file yet (zh-TW, ja-JP) cannot be chosen
    assert rpc(app, "settings.set", key="language", value="zh-TW")["error"]["code"] == "bad_params"
    monkeypatch.setattr(i18n_manager, "set_language", lambda lang: None)
    assert "error" not in rpc(app, "settings.set", key="language", value="ko-KR")
    assert services.settings.get("language") == "ko-KR"
    assert "error" not in rpc(app, "settings.set", key="language", value="th-TH")
    assert services.settings.get("language") == "th-TH"


def test_install_update_needs_the_window_and_the_verified_download(app, services, tmp_path):
    assert rpc(app, "app.installUpdate", file=str(tmp_path / "x.dmg"))["error"]["code"] == "update_unsupported"


@pytest.fixture
def update_env(services, tmp_path, monkeypatch):
    from bmpt.host import updater

    info = updater.UpdateInfo(
        "1.1.0",
        "1.0.0",
        "",
        updater.Asset("app.dmg", "https://example.invalid/app.dmg", 8),
        updater.Asset("app.dmg.md5", "https://example.invalid/app.dmg.md5", 32),
        installable=True,
    )
    env = SimpleNamespace(info=info, downloads=[], installs=[], quits=[])
    monkeypatch.setattr(updater, "check", lambda: env.info)
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network access"))
    monkeypatch.setattr(updater, "_get", lambda *a, **kw: pytest.fail("network access"))
    monkeypatch.setattr("bmpt.webui.api.tempfile.mkdtemp", lambda **kw: str(tmp_path / "downloads"))

    def download(info, dest, progress):
        env.downloads.append(info.version)
        dest.mkdir(exist_ok=True)
        path = dest / f"{info.version}.dmg"
        path.write_bytes(b"verified")
        progress(8, 8, path.name)
        return path, "verified-md5"

    monkeypatch.setattr(updater, "download", download)
    monkeypatch.setattr(updater, "prepare_install", lambda path, md5: lambda: env.installs.append((path, md5)))

    def destroy():
        if services.on_closing():
            env.quits.append(True)
            services.on_closed()

    services.window = SimpleNamespace(destroy=destroy)
    return env


def download_update(app, services):
    job = rpc(app, "app.update")["result"]
    assert services.jobs.wait(job, 5)
    result = services.jobs.get(job)
    assert result.state == "done", result.error
    return result.result["file"]


@pytest.mark.parametrize("language", ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
def test_update_download_progress_names_the_action_and_asset(app, services, update_env, monkeypatch, language):
    translate = I18n(language).t
    monkeypatch.setattr("bmpt.webui.api.t", translate)
    rpc(app, "app.checkUpdate")
    job = rpc(app, "app.update")["result"]
    assert services.jobs.wait(job, 5)
    result = services.jobs.get(job)
    assert result.state == "done", result.error
    assert result.progress == {
        "id": job,
        "current": 8,
        "total": 8,
        "sequence": 1,
        "label": translate("webui.progress.download", name="1.1.0.dmg"),
    }


def test_update_rpc_keeps_a_verified_version_for_later_and_installs_only_on_request(app, services, update_env):
    info = rpc(app, "app.checkUpdate")["result"]
    assert info == {**update_env.info.to_json(), "downloaded": False, "file": None}
    file = download_update(app, services)
    assert services.update_file == (Path(file), "verified-md5", update_env.info.version)
    assert update_env.installs == update_env.quits == []
    # A new check produces a new UpdateInfo instance; its version still matches the retained download.
    update_env.info = replace(update_env.info)
    ready = rpc(app, "app.checkUpdate")["result"]
    assert ready["downloaded"] is True and ready["file"] == file
    assert download_update(app, services) == file
    assert update_env.downloads == ["1.1.0"]
    assert update_env.installs == update_env.quits == []
    assert rpc(app, "app.installUpdate", file=file) == {"result": None}
    assert update_env.installs == [(Path(file), "verified-md5")]
    assert update_env.quits == [True]


def test_update_rpc_keeps_and_installs_a_staged_app(app, services, update_env, monkeypatch, tmp_path):
    from bmpt.host import updater

    staged = tmp_path / ".Tool.delta-x.app"

    def download(info, dest, progress):
        staged.mkdir()
        return staged, "tree-digest"

    monkeypatch.setattr(updater, "download", download)
    rpc(app, "app.checkUpdate")
    assert download_update(app, services) == str(staged)
    ready = rpc(app, "app.checkUpdate")["result"]
    assert ready["downloaded"] is True and ready["file"] == str(staged)
    assert rpc(app, "app.installUpdate", file=str(staged)) == {"result": None}
    assert update_env.installs == [(staged, "tree-digest")]


def test_update_rpc_never_reuses_a_download_for_another_version(app, services, update_env):
    rpc(app, "app.checkUpdate")
    old = download_update(app, services)
    update_env.info = replace(update_env.info, version="1.2.0")
    info = rpc(app, "app.checkUpdate")["result"]
    assert info["version"] == "1.2.0" and info["downloaded"] is False and info["file"] is None
    assert rpc(app, "app.installUpdate", file=old)["error"]["code"] == "update_unavailable"
    new = download_update(app, services)
    assert new != old and update_env.downloads == ["1.1.0", "1.2.0"]
    assert rpc(app, "app.installUpdate", file=old)["error"]["code"] == "update_unavailable"
    assert rpc(app, "app.checkUpdate")["result"]["file"] == new
    assert update_env.installs == update_env.quits == []


def test_update_rpc_redownloads_a_missing_file_and_handles_no_release(app, services, update_env):
    rpc(app, "app.checkUpdate")
    file = download_update(app, services)
    Path(file).unlink()
    assert rpc(app, "app.installUpdate", file=file)["error"]["code"] == "update_unavailable"
    missing = rpc(app, "app.checkUpdate")["result"]
    assert missing["downloaded"] is False and missing["file"] is None
    assert download_update(app, services) == file
    assert update_env.downloads == ["1.1.0", "1.1.0"]
    update_env.info = replace(update_env.info, installable=False)
    rpc(app, "app.checkUpdate")
    assert rpc(app, "app.update")["error"]["code"] == "update_unsupported"
    update_env.info = None
    assert rpc(app, "app.checkUpdate") == {"result": None}
    assert rpc(app, "app.update")["error"]["code"] == "update_unsupported"
    assert rpc(app, "app.installUpdate", file=file)["error"]["code"] == "update_unavailable"


def test_update_rpc_rechecks_the_cache_when_queued_downloads_run(app, services, update_env):
    gate = threading.Event()
    services.jobs.submit("block", lambda log, progress: gate.wait(5))
    try:
        rpc(app, "app.checkUpdate")
        first = rpc(app, "app.update")["result"]
        second = rpc(app, "app.update")["result"]
        assert rpc(app, "app.checkUpdate")["result"]["downloaded"] is False
        gate.set()
        assert services.jobs.wait(first, 5) and services.jobs.wait(second, 5)
        assert services.jobs.get(first).state == services.jobs.get(second).state == "done"
        assert services.jobs.get(first).result == services.jobs.get(second).result
        assert update_env.downloads == ["1.1.0"]
    finally:
        gate.set()


def test_update_rpc_does_not_cache_a_failed_download_and_can_retry(app, services, update_env, monkeypatch):
    from bmpt.host import updater

    rpc(app, "app.checkUpdate")
    download = updater.download

    def fail(info, dest, progress):
        raise ServiceError("update_checksum_mismatch", file=info.asset.name)

    monkeypatch.setattr(updater, "download", fail)
    job = rpc(app, "app.update")["result"]
    assert services.jobs.wait(job, 5)
    assert services.jobs.get(job).error["code"] == "update_checksum_mismatch"
    assert services.update_file is None
    assert rpc(app, "app.checkUpdate")["result"]["downloaded"] is False
    assert update_env.installs == update_env.quits == []
    monkeypatch.setattr(updater, "download", download)
    file = download_update(app, services)
    assert rpc(app, "app.checkUpdate")["result"]["file"] == file


@pytest.mark.parametrize("code", ["classic_open", "busy", "update_unavailable", "update_unsupported"])
def test_install_update_refusals_keep_the_download_for_retry(app, services, update_env, monkeypatch, code):
    from bmpt.host import updater

    rpc(app, "app.checkUpdate")
    file = download_update(app, services)
    retained = services.update_file
    gate = threading.Event()
    job = None
    prepare = updater.prepare_install
    if code == "classic_open":
        monkeypatch.setattr(services, "classic_open", lambda: True)
    elif code == "busy":
        job = services.jobs.submit("writer", lambda log, progress: gate.wait(5), writes="game")
    elif code == "update_unavailable":
        file += ".other"
    else:

        def unsupported(path, md5):
            raise ServiceError("update_unsupported")

        monkeypatch.setattr(updater, "prepare_install", unsupported)
    try:
        assert rpc(app, "app.installUpdate", file=file)["error"]["code"] == code
        assert services.update_file == retained
        assert rpc(app, "app.checkUpdate")["result"]["downloaded"] is True
        assert update_env.installs == update_env.quits == []
    finally:
        gate.set()
    monkeypatch.setattr(services, "classic_open", lambda: False)
    monkeypatch.setattr(updater, "prepare_install", prepare)
    if job:
        assert services.jobs.wait(job, 5)
    assert rpc(app, "app.installUpdate", file=str(retained[0])) == {"result": None}
    assert update_env.installs == [(retained[0], retained[1])]
    assert update_env.quits == [True]


@pytest.mark.parametrize("closing_event", [True, False])
def test_install_update_reserves_admission_until_native_closed_and_starts_only_one_helper(
    app, services, update_env, monkeypatch, closing_event
):
    from bmpt.host import updater

    rpc(app, "app.checkUpdate")
    file = download_update(app, services)
    destroying, finish = threading.Event(), threading.Event()
    answer = {}

    def destroy():
        destroying.set()
        assert finish.wait(5)

        # Some native backends skip closing on destroy(), but all signal closed once the window is gone.
        def closed():
            if closing_event:
                assert services.on_closing() is True
            assert update_env.installs == []
            update_env.quits.append(True)
            services.on_closed()

        closer = threading.Thread(target=closed)
        closer.start()
        closer.join(5)
        assert not closer.is_alive()

    def install(path, md5):
        assert update_env.quits == [True]  # launch only after a confirmed native close
        with pytest.raises(ServiceError, match="busy"):
            services.jobs.submit("writer", lambda log, progress: None, writes="game")
        update_env.installs.append((path, md5))

    monkeypatch.setattr(services.window, "destroy", destroy)
    monkeypatch.setattr(updater, "prepare_install", lambda path, md5: lambda: install(path, md5))
    installer = threading.Thread(target=lambda: answer.update(rpc(app, "app.installUpdate", file=file)))
    installer.start()
    try:
        assert destroying.wait(5)
        assert update_env.installs == update_env.quits == []
        # The tray and the classic queue use guarded service submissions; direct library writers use jobs.submit.
        with services.classic.starting():
            with pytest.raises(ServiceError, match="busy"):
                services.submit("mods.toggle", lambda log, progress: None, writes="game")
        with pytest.raises(ServiceError, match="busy"):
            services.jobs.submit("library.adopt", lambda log, progress: None, writes="library")
        assert rpc(app, "app.openClassic")["error"]["code"] == "busy"
        assert rpc(app, "app.installUpdate", file=file)["error"]["code"] == "busy"
    finally:
        finish.set()
        installer.join(5)
    assert not installer.is_alive()
    assert answer == {"result": None}
    assert update_env.installs == [(Path(file), "verified-md5")]
    assert update_env.quits == [True]
    # A page watchdog may enable Restart again if the window survives; neither request nor callback spawns twice.
    assert rpc(app, "app.installUpdate", file=file)["error"]["code"] == "busy"
    assert services.on_closing() is True
    services.on_closed()
    assert len(update_env.installs) == 1
    with pytest.raises(ServiceError, match="busy"):
        services.jobs.submit("writer", lambda log, progress: None, writes="game")


@pytest.mark.parametrize("refusal", ["silent", "accepted", "exception", "classic_open"])
def test_install_update_never_launches_a_helper_for_a_refused_native_close_and_releases_admission(
    app, services, update_env, monkeypatch, refusal
):
    from bmpt.webui import services_window

    monkeypatch.setattr(services_window, "UPDATE_QUIT_WAIT", 0.01)
    rpc(app, "app.checkUpdate")
    file = download_update(app, services)
    destroy = services.window.destroy

    def refuse():
        assert update_env.installs == []
        if refusal == "exception":
            raise ServiceError("update_restart_failed")
        if refusal == "classic_open":
            monkeypatch.setattr(services, "classic_open", lambda: True)
            assert services.on_closing() is False
        if refusal == "accepted":
            assert services.on_closing() is True

    monkeypatch.setattr(services.window, "destroy", refuse)
    code = "classic_open" if refusal == "classic_open" else "update_restart_failed"
    assert rpc(app, "app.installUpdate", file=file)["error"]["code"] == code
    assert update_env.installs == update_env.quits == []
    assert services.update_installing is False
    assert services.update_file[0] == Path(file)
    writer = services.jobs.submit("writer", lambda log, progress: None, writes="game")
    assert services.jobs.wait(writer, 5)
    # A delayed closing callback after cancellation cannot launch the old pending helper.
    monkeypatch.setattr(services, "classic_open", lambda: False)
    assert services.on_closing() is True
    services.on_closed()
    assert update_env.installs == []
    monkeypatch.setattr(services.window, "destroy", destroy)
    assert rpc(app, "app.installUpdate", file=file) == {"result": None}
    assert update_env.installs == [(Path(file), "verified-md5")]


def test_settings_change_waits_for_the_running_job(services):
    gate = threading.Event()
    library = services.library
    job = services.jobs.submit("slow", lambda log, progress: gate.wait(5), writes="library")
    deadline = time.monotonic() + 5
    while not services.jobs.busy() and time.monotonic() < deadline:
        time.sleep(0.01)
    services._injected.discard("library")
    services._on_settings_changed()
    assert services._library is library  # not swapped while the job runs
    gate.set()
    while services.jobs.get(job).state != "done" and time.monotonic() < deadline:
        time.sleep(0.01)
    services._refresh_if_idle()
    assert services._library is None


def test_every_service_error_has_a_string():
    import os
    import re

    src = Path(__file__).resolve().parents[1] / "src"
    codes = set()
    for root in (src / "ba_modding_toolkit", src / "bmpt"):
        for folder, directories, names in os.walk(root):
            directories[:] = [name for name in directories if not name.startswith(".")]
            for name in names:
                if name.endswith(".py"):
                    codes |= set(
                        re.findall(r'ServiceError\("([a-z_]+)"', (Path(folder) / name).read_text(encoding="utf-8"))
                    )
    for lang in offered_languages():
        strings = ui_strings(lang)
        assert not [c for c in sorted(codes) if f"webui.error.{c}" not in strings], lang


def test_static_files_behind_symlinks_are_served(app, tmp_path):
    # a macOS app bundle keeps some page folders as symlinks into Contents/Resources
    page, resources = tmp_path / "web", tmp_path / "Resources" / "vendor"
    (page).mkdir()
    resources.mkdir(parents=True)
    (resources / "lib.js").write_text("var lib = 1;")
    (page / "vendor").symlink_to(resources, target_is_directory=True)
    (tmp_path / "secret.txt").write_text("no")
    app.static_dir = page
    assert call(app, "/vendor/lib.js")[2] == b"var lib = 1;"
    assert call(app, "/vendor/../../secret.txt")[0] == "404 Not Found"
    assert call(app, "/../secret.txt")[0] == "404 Not Found"


def test_program_command_in_a_compiled_build(monkeypatch, tmp_path):
    from bmpt.webui import system

    exe = tmp_path / "Tool"
    exe.write_text("")
    monkeypatch.setitem(system.__dict__, "__compiled__", True)
    monkeypatch.setattr(system.sys, "argv", [str(exe)])
    monkeypatch.setattr(system.sys, "executable", str(tmp_path / "python"))
    assert system.program_command() == [str(exe.resolve())]


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_the_window_leaves_the_pointer_and_text_selection_to_the_page(monkeypatch, tmp_path, platform):
    """pywebview's text_select=False (its default) appends "body { user-select: none; cursor: default }" to the page,
    after app.css: the game's pointer (web/js/app/cursor.js) then shows only on buttons, the system arrow everywhere
    else. The window keeps text selection on and the page turns it off itself."""
    import re
    import sys
    from types import SimpleNamespace

    from bmpt.webui import main

    class Hook:
        def __iadd__(self, handler):
            return self

    monkeypatch.setattr(main.sys, "platform", platform)
    from bmpt.webui import native

    monkeypatch.setattr(native, "webview2_version", lambda: "120.0.0.0")
    created, started = {}, {}

    def create_window(title, url, **options):
        created.update(options)
        return SimpleNamespace(
            events=SimpleNamespace(
                **{
                    name: Hook()
                    for name in (
                        "initialized",
                        "loaded",
                        "closing",
                        "closed",
                        "before_show",
                        "shown",
                        "maximized",
                        "minimized",
                        "restored",
                    )
                }
            )
        )

    monkeypatch.setitem(
        sys.modules,
        "webview",
        SimpleNamespace(settings={}, create_window=create_window, start=lambda **options: started.update(options)),
    )
    from bmpt.webui.tray import Tray

    monkeypatch.setattr(Tray, "supported", staticmethod(lambda platform=sys.platform: False))  # tests/test_tray.py
    main._run_window(
        SimpleNamespace(window=None, data_dir=tmp_path, timings=Timings(), events=EventBus(), committed=None),
        SimpleNamespace(url="http://127.0.0.1:1/"),
        False,
    )
    assert created["frameless"] is (platform != "win32")
    assert created["text_select"] is True
    assert started["private_mode"] is True

    css = (Path(main.__file__).parent.parent / "web" / "css" / "app.css").read_text(encoding="utf-8")
    body = " ".join(re.findall(r"^body\s*\{([^}]*)\}", css, re.M))
    for declaration in ("cursor: var(--cursor)", "-webkit-user-select: none", " user-select: none"):
        assert declaration in body


def test_the_close_button_preflights_readers_and_refuses_writers(services, monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    from bmpt.webui import main

    handlers = {}

    class Hook:
        def __init__(self, name):
            self.name = name

        def __iadd__(self, handler):
            handlers[self.name] = handler
            return self

    def create_window(title, url, **options):
        def destroy():
            assert handlers["closing"]() is True
            services.on_closed()
            destroyed.set()

        return SimpleNamespace(
            events=SimpleNamespace(
                **{
                    name: Hook(name)
                    for name in (
                        "initialized",
                        "loaded",
                        "closing",
                        "closed",
                        "before_show",
                        "shown",
                        "maximized",
                        "minimized",
                        "restored",
                    )
                }
            ),
            evaluate_js=lambda script, callback=None: callback(True) if callback else None,
            destroy=destroy,
        )

    monkeypatch.setitem(
        sys.modules, "webview", SimpleNamespace(settings={}, create_window=create_window, start=lambda **o: None)
    )
    destroyed = threading.Event()
    main._run_window(services, SimpleNamespace(url="http://127.0.0.1:1/"), False)
    gate = threading.Event()
    writer = services.jobs.submit("library.adopt", lambda log, progress: gate.wait(5), writes="library")
    assert handlers["closing"]() is False
    assert not destroyed.is_set()
    gate.set()
    assert services.jobs.wait(writer, 5)
    services.jobs.submit("extract", lambda log, progress: None)
    assert handlers["closing"]() is False  # synchronous veto, then asynchronous draft approval
    assert destroyed.wait(5)


@pytest.mark.parametrize("unread", [False, True])
def test_original_and_repaired_versions_share_student_list_and_band_counts(app, services, monkeypatch, unread):
    originals = [FakeMod("portrait", "hoshino"), FakeMod("memorialLobby", "hoshino", resource_type="memorialLobby")]
    repaired = [
        FakeMod("portrait-fixed", "hoshino", user_added=False),
        FakeMod("lobby-fixed", "hoshino", resource_type="memorialLobby", user_added=False),
    ]
    services.state.mark_mods_seen([] if unread else [mod.id for mod in originals])
    for original, fixed in zip(originals, repaired):
        original.repaired_copy_id = fixed.id
        fixed.repair_source_id = original.id
    for mods in (originals + repaired, repaired, originals):
        monkeypatch.setattr(services.library, "mods", lambda: mods)
        for method, params in (("students.list", {}), ("student.get", {"key": "hoshino"})):
            result = rpc(app, method, **params)["result"]
            student = result["students"][0] if method == "students.list" else result
            alt = student["alts"][0]
            assert alt["mods"] == 2
            assert alt["modCounts"] == {"portrait": 1, "memorialLobby": 1}
            assert alt["fresh"] is (unread and any(mod.user_added for mod in mods))
            if method == "student.get":
                assert {mod["id"]: mod["fresh"] for mod in alt["modList"]} == {
                    mod.id: unread and mod.user_added for mod in mods
                }


@pytest.mark.parametrize("orphan", [False, True])
def test_migrated_020_library_supplies_repair_labels_markers_and_counts(app, services, monkeypatch, tmp_path, orphan):
    from bmpt.library import ModLibrary
    from test_legacy_remap import legacy_record, write_legacy_state
    from test_library import FakeCatalog as LibraryCatalog, FakeAlt as LibraryVariant

    root = tmp_path / "legacy-library"
    original = legacy_record(root, 1, "hoshino_spr", core="hoshino_spr", target="hoshino")
    repaired = legacy_record(
        root, 2, "hoshino_spr (remapped)", core="hoshino_spr", target="hoshino", date="2026-10-01", parts=("002", "003")
    )
    original["alias"] = "My painting"
    write_legacy_state(root, [repaired] if orphan else [original, repaired])
    library = ModLibrary(root, LibraryCatalog(LibraryVariant("hoshino", "hoshino_spr")))
    monkeypatch.setattr(services.library, "mods", library.mods)
    for method, params in (("students.list", {}), ("student.get", {"key": "hoshino"})):
        result = rpc(app, method, **params)["result"]
        student = result["students"][0] if method == "students.list" else result
        alt = student["alts"][0]
        assert alt["mods"] == 1 and alt["modCounts"] == {"portrait": 1, "memorialLobby": 0}
        if method == "student.get":
            mods = {mod["id"]: mod for mod in alt["modList"]}
            fixed = mods[repaired["id"]]
            assert fixed["name"] == I18n().t("webui.remap.name", name="hoshino_spr" if orphan else "My painting")
            assert fixed["repairSourceId"]
            if not orphan:
                assert fixed["repairSourceId"] == original["id"]
                assert mods[original["id"]]["repairedCopyId"] == repaired["id"]


@pytest.mark.parametrize("copy", ["gone", "held"])
def test_a_repaired_id_reaches_the_web_ui_only_while_its_copy_exists_or_is_held(
    app, services, monkeypatch, tmp_path, copy
):
    import shutil

    from bmpt.library import ModLibrary
    from test_legacy_remap import legacy_record, write_legacy_state
    from test_library import FakeCatalog as LibraryCatalog, FakeAlt as LibraryVariant

    root = tmp_path / "library"
    original = legacy_record(root, 1, "hoshino_spr", core="hoshino_spr", target="hoshino")
    original["user_added"] = True
    records = [original]
    if copy == "gone":
        original["repaired_id"] = "d" * 32  # deleted by a build that kept the link
    else:
        fixed = legacy_record(root, 2, "hoshino_spr", core="hoshino_spr", target="hoshino", date="2026-10-01")
        fixed["user_added"], fixed["repaired_from"], original["repaired_id"] = False, original["id"], fixed["id"]
        shutil.rmtree(root / "mods" / fixed["id"])  # its folder is missing for now: the record is held
        records.append(fixed)
    write_legacy_state(root, records)
    library = ModLibrary(root, LibraryCatalog(LibraryVariant("hoshino", "hoshino_spr")))
    assert library._held_ids() == (frozenset() if copy == "gone" else {fixed["id"]})
    monkeypatch.setattr(services.library, "mods", library.mods)
    result = rpc(app, "student.get", key="hoshino")["result"]
    mods = {mod["id"]: mod for mod in result["alts"][0]["modList"]}
    assert list(mods) == [original["id"]]
    assert mods[original["id"]]["repairedCopyId"] == ("" if copy == "gone" else fixed["id"])


def test_release_page_snapshot_survives_another_check(app, services, update_env, monkeypatch):
    from bmpt.host import updater

    opened = []
    monkeypatch.setattr("bmpt.webui.api.webbrowser.open", opened.append)
    page = f"https://github.com/{updater.REPO}/releases/tag/v1.1.0"
    update_env.info.page, update_env.info.notes = page, "Exact release notes"
    assert rpc(app, "app.checkUpdate")["result"]["notes"] == "Exact release notes"
    update_env.info = None
    rpc(app, "app.checkUpdate")
    assert rpc(app, "app.openReleasePage", page=page) == {"result": None}
    assert opened == [page]
    for invalid in ("https://example.invalid/releases/tag/1.1.0", page + "/bad", page + "?next=bad", 42):
        assert rpc(app, "app.openReleasePage", page=invalid)["error"]["code"] == "update_unavailable"
    assert update_env.downloads == update_env.installs == []


def test_tours_rpc_requires_normal_ready_and_keeps_replay_local(app, services, monkeypatch, tmp_path):
    from ba_modding_toolkit.i18n import i18n_manager
    from bmpt.webui import tours
    from test_tours import release, write_locales

    manifest = (release("0.2.0", "photos"),)
    write_locales(tmp_path, manifest)
    monkeypatch.setattr("bmpt.webui.strings.get_locale_dir", lambda: tmp_path)
    monkeypatch.setattr(tours, "PUBLISHED_TOURS", manifest)
    monkeypatch.setattr(services, "game_found", lambda: pytest.fail("tour must not inspect the game"))
    monkeypatch.setattr(services, "ready", lambda: None)
    tours.launch(services.state, "0.1.0", [])
    assert rpc(app, "app.tours", launching=True)["result"]["automatic"]["pages"] == []
    for lang in tours.LOCALES:
        monkeypatch.setattr(i18n_manager, "lang", lang)
        available = rpc(app, "app.tours")["result"]["tours"]
        assert len(available) == 1
        page = available[0]["pages"][0]
        assert (page["title"], page["body"]) == (f"{lang} photos 0.2.0", f"{lang} feature copy")
    services.safe_mode = True
    rpc(app, "app.ready")
    assert rpc(app, "app.tours", launching=True)["result"]["automatic"]["pages"] == []
    services.safe_mode = False
    rpc(app, "app.ready")
    automatic = rpc(app, "app.tours", launching=True)["result"]["automatic"]
    assert automatic["versions"] == ["0.2.0"]
    assert rpc(app, "app.tourPresented", versions=automatic["versions"]) == {"result": None}
    assert rpc(app, "app.tours", launching=True)["result"]["automatic"]["pages"] == []
    assert len(rpc(app, "app.tours")["result"]["tours"]) == 1


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("consent", [True, False])
def test_historyless_profile_tour_rpc_distinguishes_upgrade_from_first_install(
    app, services, monkeypatch, tmp_path, legacy, consent
):
    from bmpt.webui.state import UiState

    path = tmp_path / "tour-profile.json"
    if legacy:
        path.write_text(json.dumps({"consent": consent, "prefs": {"spine_consent": False}}), encoding="utf-8")
    services.state = UiState(path)
    # A new install's dialogs finish before the automatic tour request.
    services.state.set_consent(consent)
    services.state.set("scan_consent", False)
    monkeypatch.setattr("ba_modding_toolkit.utils.get_version_info", lambda: {"version": "0.6.0-alpha.13"})
    monkeypatch.setattr(services, "game_found", lambda: pytest.fail("tour must not inspect the game"))
    monkeypatch.setattr(services, "ready", lambda: None)
    app.rpc = build_api(services)
    assert rpc(app, "app.tours", launching=True)["result"]["automatic"]["pages"] == []
    assert "tours" not in json.loads(path.read_text())
    services.safe_mode = True
    rpc(app, "app.ready")
    assert rpc(app, "app.tours", launching=True)["result"]["automatic"]["pages"] == []
    assert "tours" not in json.loads(path.read_text())
    services.safe_mode = False
    rpc(app, "app.ready")
    automatic = rpc(app, "app.tours", launching=True)["result"]["automatic"]
    assert bool(automatic["pages"]) is legacy
    if legacy:
        assert automatic["versions"] == ["0.6.0"]
        assert rpc(app, "app.tourPresented", versions=automatic["versions"]) == {"result": None}
    services.state = UiState(path)
    assert rpc(app, "app.tours", launching=True)["result"]["automatic"]["pages"] == []


def test_upgrade_notes_rpc_shows_the_running_versions_notes_once_after_normal_ready(
    app, services, monkeypatch, tmp_path
):
    from bmpt.webui.api import RELEASE_NOTES_DIR
    from bmpt.webui.state import UiState

    path = tmp_path / "notes-profile.json"
    path.write_text(json.dumps({"consent": True, "tours": {"highest": "0.7.0-rc.5"}}), encoding="utf-8")
    services.state = UiState(path)
    monkeypatch.setattr("ba_modding_toolkit.utils.get_version_info", lambda: {"version": "0.7.0-rc.6"})
    monkeypatch.setattr(services, "game_found", lambda: pytest.fail("the notes must not inspect the game"))
    monkeypatch.setattr(services, "ready", lambda: None)
    app.rpc = build_api(services)
    quiet = {"version": "0.7.0-rc.6", "notes": "", "current": "0.7.0-rc.6", "due": False}
    assert rpc(app, "app.upgradeNotes")["result"] == quiet, "not before app.ready"
    services.safe_mode = True
    rpc(app, "app.ready")
    assert rpc(app, "app.upgradeNotes")["result"] == quiet
    assert "notes" not in json.loads(path.read_text())["tours"]
    services.safe_mode = False
    rpc(app, "app.ready")
    shown = rpc(app, "app.upgradeNotes")["result"]
    assert shown == {
        "version": "0.7.0",
        "current": "0.7.0-rc.6",
        "due": True,
        "notes": (RELEASE_NOTES_DIR / "0.7.0.md").read_text(encoding="utf-8"),
    }
    assert rpc(app, "app.upgradeNotesPresented", version="0.7.0-rc.6") == {"result": None}
    assert rpc(app, "app.upgradeNotes")["result"]["due"] is False
    assert rpc(app, "app.upgradeNotesPresented", version=7)["error"]["code"] == "bad_params"


@pytest.fixture
def native_exit(services):
    from bmpt.webui.window_close import CloseCoordinator

    waiting, destroyed = threading.Event(), threading.Event()
    callbacks = []

    def evaluate(script, callback=None):
        if callback and "bamtValidateClose" in script:
            callback(True)
        elif callback:
            callbacks.append(callback)
            waiting.set()

    def close():
        assert services.on_closing() is True
        services.on_closed()
        destroyed.set()

    services.window = SimpleNamespace(evaluate_js=evaluate)
    services.chrome = SimpleNamespace(close=close)
    services.close_coordinator = CloseCoordinator(services, close, prompt_wait=1, close_wait=0.1)
    return SimpleNamespace(waiting=waiting, destroyed=destroyed, callbacks=callbacks)


@pytest.mark.parametrize("origin", ["app", "fallback", "native", "tray", "safe-restart", "consent"])
def test_exit_routes_share_hall_preflight_and_writer_admission(app, services, native_exit, monkeypatch, origin):
    from bmpt.webui.tray import Tray

    monkeypatch.setattr("bmpt.webui.api.can_restart_safe", lambda: True)
    monkeypatch.setattr(services, "set_consent", lambda granted: None)
    if origin == "native":
        assert services.on_closing() is False
    elif origin == "tray":
        Tray(services)._quit()
    else:
        method, params = {
            "app": ("app.quit", {}),
            "fallback": ("window.control", {"action": "close"}),
            "safe-restart": ("app.restartSafe", {}),
            "consent": ("app.consent", {"granted": False}),
        }[origin]
        assert rpc(app, method, **params) == {"result": None}
    assert native_exit.waiting.wait(1)
    assert not native_exit.destroyed.is_set()
    assert services.restart_requested is False
    save = services.jobs.submit("hall.save", lambda log, progress: None, writes="library")
    assert services.jobs.wait(save, 1)
    native_exit.callbacks[0](True)
    assert native_exit.destroyed.wait(1)
    assert services.restart_requested is (origin == "safe-restart")
    with pytest.raises(ServiceError, match="busy"):
        services.jobs.submit("writer", lambda log, progress: None, writes="game")


@pytest.mark.parametrize("origin", ["app", "native"])
def test_exit_routes_let_a_start_up_writer_finish_its_step_first(app, services, native_exit, origin):
    from bmpt.webui.jobs import START, Handover

    gate = threading.Event()

    def run(log, progress, step_out):
        gate.wait(5)
        if step_out():
            raise Handover

    job = services.submit("mods.catalogReapply", run, writes="game", rank=START, resumable=True)
    deadline = time.monotonic() + 5
    while services.jobs.get(job).state != "running" and time.monotonic() < deadline:
        time.sleep(0.01)
    if origin == "native":
        assert services.on_closing() is False
    else:
        assert rpc(app, "app.quit") == {"result": None}
    assert not native_exit.waiting.wait(0.2)  # the page is asked only once the step ended
    gate.set()
    assert native_exit.waiting.wait(2)
    assert services.jobs.get(job).state == "stopped"
    native_exit.callbacks[0](True)
    assert native_exit.destroyed.wait(1)


def test_update_draft_preflight_precedes_native_timeout_and_reservation(app, services, update_env, monkeypatch):
    from bmpt.webui.window_close import CloseCoordinator

    rpc(app, "app.checkUpdate")
    file = download_update(app, services)
    waiting, release = threading.Event(), threading.Event()

    def evaluate(script, callback=None):
        if callback:
            if "bamtPrepareClose" in script:
                waiting.set()
                assert release.wait(1)
            callback(True)

    services.window.evaluate_js = evaluate
    services.close_coordinator = CloseCoordinator(services, services.window.destroy, prompt_wait=1, close_wait=0.1)
    with ThreadPoolExecutor() as pool:
        installed = pool.submit(lambda: rpc(app, "app.installUpdate", file=file))
        assert waiting.wait(1)
        assert not services.update_installing and services._pending_update is None
        assert update_env.installs == []
        save = services.jobs.submit("hall.save", lambda log, progress: None, writes="library")
        assert services.jobs.wait(save, 1)
        release.set()
        assert installed.result(2) == {"result": True}
    assert len(update_env.installs) == 1


@pytest.mark.parametrize(
    "version, enabled",
    [
        ("0.6.0-alpha.9", True),
        ("0.6.0-alpha.9-dev", True),
        ("0.6.0-dev", True),
        ("0.6.0", False),
        ("0.6.0+build.9", False),
    ],
)
@pytest.mark.parametrize("lang", ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
def test_both_review_features_share_the_running_version_gate(app, services, monkeypatch, version, enabled, lang):
    from ba_modding_toolkit.i18n import i18n_manager
    from bmpt.webui import tours

    # the gate itself, on a tour approved only for pre-releases
    monkeypatch.setattr(
        tours, "PUBLISHED_TOURS", tuple({**tour, "approved": "prerelease"} for tour in tours.PUBLISHED_TOURS)
    )
    monkeypatch.setattr(i18n_manager, "lang", lang)
    monkeypatch.setattr("bmpt.webui.api.get_version_info", lambda: {"version": version})
    monkeypatch.setattr("ba_modding_toolkit.utils.get_version_info", lambda: {"version": version})
    app.rpc = build_api(services)
    tours.launch(services.state, "0.6.0-alpha.8", [])
    services.tours_ready = True
    prefs = rpc(app, "settings.get")["result"]
    result = rpc(app, "app.tours", launching=True)["result"]
    assert prefs["version"] == version
    assert prefs["prereleasePreviews"] is enabled
    assert bool(result["tours"]) is enabled
    assert bool(result["automatic"]["pages"]) is enabled
    if enabled:
        localized = ui_strings(lang)
        for page in result["automatic"]["pages"]:
            key = f"webui.tours.v0_6_0.{page['id']}"
            assert (page["title"], page["body"]) == (localized[f"{key}.title"], localized[f"{key}.body"])


def test_lobby_camera_save_checks_its_params_before_any_job(app, services):
    """lobby.camera.save: the variant's own lobby, a source the lobby can show, a framed view and a camera
    in range; refused before a job starts otherwise."""
    services.catalog.v.memorial_lobby = "hoshino_home"
    good = {
        "alt": "hoshino",
        "memorialLobby": "hoshino_home",
        "source": "official",
        "view": {"x": -1000, "y": -600, "w": 2000, "h": 1125},
        "scale": 1.48,
        "offset": [0, -120],
    }
    for change, code in (
        ({"memorialLobby": "other_home"}, "bad_params"),
        ({"source": "mod:missing"}, "source_unsupported"),
        ({"view": {"x": 0}}, "bad_params"),
        ({"scale": 0}, "bad_params"),
        ({"offset": [0, float("1e9")]}, "bad_params"),
    ):
        assert rpc(app, "memorialLobby.camera.save", **{**good, **change})["error"]["code"] == code
    # a lobby without a prefab cannot keep a camera
    assert rpc(app, "memorialLobby.camera.save", **good)["error"]["code"] == "memorial_lobby_camera_unsupported"


@pytest.mark.parametrize("version, enabled", [("0.7.0-rc.2", True), ("0.7.0-dev", True), ("0.7.0", False)])
def test_troubleshoot_mods_answers_only_in_pre_release_builds(app, services, monkeypatch, version, enabled):
    monkeypatch.setattr("bmpt.webui.api_mods.get_version_info", lambda: {"version": version})
    monkeypatch.setattr(
        "bmpt.library.troubleshoot.status", lambda library: {"active": False, "count": 0, "since": None}
    )
    app.rpc = build_api(services)
    state = rpc(app, "mods.troubleshootState")
    if enabled:
        assert state["result"] == {"active": False, "count": 0, "since": None}
    else:
        for method in ("mods.troubleshootState", "mods.applyOfficial", "mods.restoreConfig"):
            assert rpc(app, method)["error"]["code"] == "unknown_method"
