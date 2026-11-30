import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { controls } from "./control_prefabs.mjs";

const web = new URL("../../src/bmpt/web/js/", import.meta.url);
const source = readFileSync(new URL("settings/settings.js", web), "utf8");
const locales = ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"];
const strip = (s) => s.replace(/^import [^;]*;\n/gm, "").replace(/^export /gm, "");
class El {
  style = {};
  children = [];
  lang = "";
  className = "";
  textContent = "";
  disabled = false;
  attrs = {};
  listeners = {};
  appendChild(el) {
    this.children.push(el);
  }
  replaceChildren(...kids) {
    this.children = kids;
  }
  setAttribute(name, value) {
    this.attrs[name] = value;
  }
  addEventListener(type, fn) {
    this.listeners[type] = fn;
  }
  click() {
    return this.listeners.click?.();
  }
  remove() {}
  getContext() {
    return {
      font: "",
      measureText(s) {
        const fs = Number(this.font.match(/([\d.]+)px/)?.[1] || 40);
        return { width: [...s].reduce((w, c) => w + (/\s/.test(c) ? 0.3 : c.charCodeAt(0) < 128 ? 0.58 : 1) * fs, 0) };
      },
    };
  }
}
globalThis.document = { documentElement: new El(), createElement: (tag) => Object.assign(new El(), { tag }) };
const NGUI = await import(new URL("ui/ngui.js", web));
const { wrapPath, S } = await import(new URL("core/util.js", web));
const Rows = await import(new URL("settings/settings-rows.js", web));
const ButtonsModule = await import(new URL("ui/game-buttons.js", web));
const { errorText } = await import(new URL("core/i18n.js", web));
const { BACKDROP, XS_BUTTON, TYPE } = await import(new URL("ui/ui-tokens.js", web));
const { option, filter } = controls();
const Buttons = { smallButton: (...args) => ButtonsModule.optionButton(option, filter, ...args) };

function harness(
  locale,
  { native = true, sourceValue = "windows_global", error = null, pathLength = 1, gameDirs = null, server = null } = {},
) {
  const strings = JSON.parse(
    readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
  ).webui;
  const T = (key, values = {}) =>
    key
      .split(".")
      .reduce((v, k) => v[k], strings)
      .replace(/\{(\w+)\}/g, (_, k) => values[k]);
  const prefs = {
    fileSource: sourceValue,
    gameDirs: gameDirs || { global: "/test/global/".repeat(pathLength), japan: "/test/japan/".repeat(pathLength) },
    native,
    libraryDir: "/test/library",
    outputDir: "/test/output",
  };
  const requests = [],
    messages = [],
    failures = [],
    changed = [],
    stacked = [],
    asked = [];
  const host = new El();
  const deps = {
    NGUI,
    T,
    wrapPath,
    S,
    ...Rows,
    BACKDROP,
    XS_BUTTON,
    TYPE,
    platform: "mac",
    errorText: (err) => errorText(err, T),
    notify: (...args) => failures.push(args),
    // Popup.notice is message() with the notice caption and Confirm only (popup.js, tested in refusal_notice.test.mjs)
    Popup: {
      notice: async (text) => messages.push({ title: T("quit.title"), lines: [text], ok: T("picker.ok") }),
      plainMessage: (layer, options, finish) => asked.push({ layer, options, finish }),
      opened: (layer) => stacked.push(layer),
      closed: () => {},
    },
    $: () => host,
    // without a game folder the game's UI files are not served
    Buttons: {
      ...Buttons,
      ready: async () => {
        throw new Error("layout UIPopup_Option_PC: HTTP 404");
      },
    },
    // consent.js detectGame with the consent given (its consent path is tested in popup.test.mjs)
    Consent: {
      detectGame: async (region, ask) => {
        if (server?.askFirst && !(await ask())) return null;
        return deps.rpc("settings.detectGame", { server: region });
      },
    },
    ModSwitch: { askScan: async () => true },
    rpc: async (method, args) => {
      requests.push([method, args]);
      if (error && method === "settings.set") throw error;
      if (method === "settings.detectGame") return [`/detected/${args.server}`];
      if (method === "settings.pickFolder") return `/chosen${args.start}`;
      if (method === "settings.set" && server?.saved) return server.saved;
      return prefs;
    },
  };
  const api = new Function(
    "deps",
    "initial",
    `const {${Object.keys(deps)}} = deps; ${strip(source)};
    prefs=initial;tab='folders';onChange=async(...args)=>deps.changed.push(args);
    if(!deps.redraw)render=async()=>{};
    return {rows, set, current};`,
  )({ ...deps, changed, redraw: !!server }, prefs);
  return { ...api, prefs, requests, messages, failures, changed, T, host, stacked, asked };
}

for (const locale of locales) {
  test(`${locale}: both server rows are visible and every choose/detect action targets its own server`, async () => {
    for (const sourceValue of ["windows_global", "windows_japan"]) {
      const h = harness(locale, { sourceValue });
      const { rows } = h.rows();
      assert.deepEqual(
        rows.map((r) => r.tree.name),
        ["Server", "Game_global", "Game_japan", "Library", "Output"],
      );
      for (const region of ["global", "japan"]) {
        const row = rows.find((r) => r.tree.name === `Game_${region}`);
        assert.equal(NGUI.find(row.tree, "Title").widgets[0].text, h.T(`settings.gameDirLabel.${region}`));
        await row.hits[0].fn();
        await row.hits[1].fn();
        assert.ok(h.requests.some(([method, p]) => method === "settings.detectGame" && p.server === region));
        assert.ok(
          h.requests.some(([method, p]) => method === "settings.pickFolder" && p.start === h.prefs.gameDirs[region]),
        );
        assert.ok(
          h.requests.some(
            ([method, p]) =>
              method === "settings.set" && p.key === `gameDir.${region}` && p.value === `/detected/${region}`,
          ),
        );
        assert.ok(
          h.requests.some(
            ([method, p]) =>
              method === "settings.set" &&
              p.key === `gameDir.${region}` &&
              p.value === `/chosen${h.prefs.gameDirs[region]}`,
          ),
        );
      }
      assert.deepEqual(h.failures, []);
    }
  });

  test(`${locale}: missing directory uses the notice caption and Confirm only, with no preference refresh`, async () => {
    for (const region of ["global", "japan"]) {
      const h = harness(locale, { error: { code: "game_directory_missing", params: { region } } });
      await h.set("fileSource", `windows_${region}`);
      assert.deepEqual(h.messages, [
        { title: h.T("quit.title"), lines: [h.T(`settings.gameDirMissing.${region}`)], ok: h.T("picker.ok") },
      ]);
      assert.deepEqual(h.failures, []);
      assert.deepEqual(h.changed, []);
      assert.equal(h.current(), h.prefs);
      if (locale === "zh-CN")
        assert.equal(h.messages[0].lines[0], region === "japan" ? "未设置日服游戏目录" : "未设置国际服游戏目录");
    }
    const h = harness(locale, { error: { code: "busy", params: {} } });
    await h.set("fileSource", "windows_japan");
    assert.equal(h.messages.length, 0);
    assert.equal(h.failures[0][1].kind, "error");
  });

  test(`${locale}: folder row geometry stays within the native scrolling panel at narrow and wide window scales`, () => {
    globalThis.document.documentElement.lang = locale;
    for (const pathLength of [1, 80]) {
      const h = harness(locale, { pathLength });
      const { rows, height } = h.rows();
      let previousBottom = 0;
      for (const { tree, h: rowHeight } of rows) {
        const top = -tree.pos[1] - rowHeight / 2,
          bottom = top + rowHeight;
        assert.ok(
          Math.abs(top - previousBottom - (previousBottom ? 12 : 20)) < 1e-9 && bottom <= height,
          "rows stand 12 apart (the Game tab), the first 20 under the panel top",
        );
        previousBottom = bottom;
        if (!tree.name.startsWith("Game_")) continue;
        const value = NGUI.find(tree, "Value"),
          widget = value.widgets[0];
        const title = NGUI.find(tree, "Title").widgets[0];
        assert.ok(NGUI.glyphWidth(title.text, title.fontSize) <= title.w_);
        assert.ok(title.fontSize >= 40 && title.fontSize <= 50);
        assert.ok(widget.fontSize >= TYPE.caption.min && widget.fontSize <= TYPE.caption.fs, "the value is a caption");
        assert.ok(widget.text.split("\n").every((line) => NGUI.glyphWidth(line, widget.fontSize) <= widget.w_));
        const valueTop = value.pos[1] + widget.h_ / 2,
          valueBottom = value.pos[1] - widget.h_ / 2;
        assert.ok(valueTop <= rowHeight / 2 - 109 && valueBottom > -rowHeight / 2);
        const buttons = [NGUI.find(tree, "Btn_0"), NGUI.find(tree, "Btn_1")];
        const labels = buttons.map((b) => NGUI.find(b, "Label_Locale").widgets[0]);
        assert.equal(labels[0].fontSize, labels[1].fontSize);
        buttons.forEach((button, i) => {
          const body = button.widgets.find((w) => w.sprite === "Common_Btn_BG");
          assert.ok(body, "UIPopup_Option_PC ETCSetting/ButtonBg body");
          const [x, y] = button.pos;
          assert.ok(value.pos[0] + widget.w_ < x - body.w_ / 2);
          assert.ok(x + body.w_ / 2 < 1552 / 2);
          assert.ok(y + body.h_ / 2 <= rowHeight / 2 - 109 && y - body.h_ / 2 >= -rowHeight / 2);
          assert.ok(
            labels[i].text.split("\n").every((line) => NGUI.glyphWidth(line, labels[i].fontSize) <= labels[i].w_),
          );
          assert.ok(labels[i].fontSize >= 28 && labels[i].fontSize <= 40, "the XS small button range");
        });
        const halfBody = (b) => b.widgets.find((w) => w.sprite === "Common_Btn_BG").w_ / 2;
        assert.ok(buttons[0].pos[0] + halfBody(buttons[0]) < buttons[1].pos[0] - halfBody(buttons[1]));
        for (const [width, windowHeight] of [
          [640, 480],
          [960, 540],
          [1920, 1080],
          [2560, 1440],
        ]) {
          const scale = Math.min(width / 1920, windowHeight / 1080);
          const panelTop = (540 - 375 * S) * scale,
            panelBottom = panelTop + 854 * S * scale;
          assert.ok(panelTop >= 0 && panelBottom <= windowHeight);
          const scrollMax = Math.max(0, height - 854);
          const controlBottom = (bottom - scrollMax) * S * scale + panelTop;
          assert.ok(controlBottom <= panelBottom, "last row reachable by scrolling");
        }
      }
    }
    assert.match(source, /NGUI\.layout\("UIPopup_Option_PC"\)/);
    assert.match(source, /Math\.max\(CONTENT\.h, height\)/);
    assert.match(source, /scrollTop = scroll/);
  });
}

test("browser mode offers detection and Clear Path for both directories and omits native picker hit targets", () => {
  const h = harness("en-US", { native: false });
  for (const row of h.rows().rows.filter((r) => r.tree.name.startsWith("Game_")))
    assert.deepEqual(
      row.hits.map((hit) => hit.name),
      [h.T("settings.detect"), h.T("settings.clearPath")],
    );
});

for (const locale of locales) {
  test(`${locale}: Clear Path is offered only for a set folder and saves an empty value for its own server`, async () => {
    for (const region of ["global", "japan"]) {
      const other = region === "global" ? "japan" : "global";
      const h = harness(locale, { gameDirs: { [region]: `/test/${region}`, [other]: "" } });
      const row = (name) => h.rows().rows.find((r) => r.tree.name === `Game_${name}`);
      const clear = (name) => row(name).hits.find((hit) => hit.name === h.T("settings.clearPath"));
      assert.equal(clear(other), undefined, "nothing to clear");
      await clear(region).fn();
      assert.deepEqual(h.requests, [["settings.set", { key: `gameDir.${region}`, value: "" }]]);
    }
  });
}

// the plain popup's parts: its title, and each folder's title, value and buttons
function plainParts(host) {
  const [back, box] = host.children;
  const of = (tag) => box.children.filter((el) => el.tag === tag);
  return {
    back,
    box,
    texts: box.children.filter((el) => el.textContent && el.tag !== "button").map((el) => el.textContent),
    rows: of("div").map((actions) => actions.children),
    close: of("button")[0],
  };
}

for (const locale of locales) {
  test(`${locale}: clearing the only game folder redraws the open popup plain, with Not set and no Clear Path`, async () => {
    for (const native of [true, false]) {
      const cleared = { gameDirs: { global: "", japan: "" }, gameFound: false, native };
      const h = harness(locale, {
        native,
        gameDirs: { global: "/test/global", japan: "" },
        server: { saved: cleared },
      });
      await h.set("gameDir.global", "");
      const { box, texts, rows, close } = plainParts(h.host);
      assert.equal(box.className, "plain-popup settings-plain");
      assert.deepEqual(texts, [
        h.T("settings.title"),
        h.T("settings.gameDirLabel.global"),
        h.T("settings.notSet"),
        h.T("settings.gameDirLabel.japan"),
        h.T("settings.notSet"),
      ]);
      for (const buttons of rows)
        assert.deepEqual(
          buttons.map((b) => [b.textContent, b.disabled]),
          [
            [h.T("settings.detect"), false],
            [h.T("settings.change"), !native],
            [h.T("settings.clearPath"), true],
          ],
        );
      assert.equal(close.attrs["aria-label"], h.T("display.close"));
      assert.deepEqual(h.stacked, [h.host], "the popup keeps its place on the stack");
      assert.deepEqual(h.failures, []);
      await rows[1][0].click();
      assert.deepEqual(h.requests.at(-2), ["settings.detectGame", { server: "japan" }]);
      assert.deepEqual(h.requests.at(-1), ["settings.set", { key: "gameDir.japan", value: "/detected/japan" }]);
      close.click();
      assert.equal(h.host.hidden, true);
    }
  });
}

test("without a game folder Detect asks to check game files in the plain popup", async () => {
  const cleared = { gameDirs: { global: "", japan: "" }, gameFound: false, native: false };
  for (const answer of [true, false, null]) {
    const h = harness("en-US", { server: { saved: cleared, askFirst: true } });
    await h.set("gameDir.global", "");
    h.requests.length = 0;
    const detecting = plainParts(h.host).rows[0][0].click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const [{ layer, options, finish }] = h.asked;
    assert.equal(layer, h.host);
    assert.equal(options.title, h.T("mods.scan.title"));
    assert.deepEqual(
      options.buttons.map((b) => [b.label, b.value]),
      [
        [h.T("mods.scan.no"), false],
        [h.T("mods.scan.yes"), true],
      ],
    );
    await finish(answer);
    await detecting;
    assert.deepEqual(
      h.requests.map(([method]) => method),
      [...(answer === null ? [] : ["mods.consent"]), ...(answer ? ["settings.detectGame", "settings.set"] : [])],
    );
  }
});
