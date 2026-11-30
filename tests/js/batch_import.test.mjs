// The shipped page on a stand-in DOM, game renderer and the shared import RPC contract.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { makeImportLayouts, find, renderImportTree, FRAME_META, framePixels } from "./import_prefabs.mjs";
import { IMPORT_PAGE_MODULES } from "./helpers/source-text.mjs";

const walk = (element) => [element, ...element.children.flatMap(walk)];
function matches(element, selector) {
  if (selector === "*") return true;
  if (selector.endsWith(":not(:disabled)"))
    return !element.disabled && matches(element, selector.replace(":not(:disabled)", ""));
  if (selector.startsWith(".")) return element.classList.contains(selector.slice(1));
  if (selector === "[data-action]") return !!element.dataset.action;
  return element.tagName === selector.toUpperCase();
}
class El {
  constructor(tag = "div") {
    Object.assign(this, {
      tagName: tag.toUpperCase(),
      children: [],
      parentNode: null,
      style: {},
      dataset: {},
      attrs: {},
      listeners: {},
      className: "",
      _text: "",
      hidden: false,
      disabled: false,
      value: "",
      checked: false,
      scrollTop: 0,
    });
    this.classList = {
      contains: (key) => this.className.split(" ").includes(key),
      add: (...keys) => {
        this.className = [...new Set([...this.className.split(" "), ...keys])].join(" ");
      },
      remove: (...keys) => {
        this.className = this.className
          .split(" ")
          .filter((key) => !keys.includes(key))
          .join(" ");
      },
      toggle: (key, on) => (on ? this.classList.add(key) : this.classList.remove(key)),
    };
  }
  get textContent() {
    return this._text + this.children.map((child) => child.textContent).join("");
  }
  set textContent(text) {
    this._text = String(text);
    this.replaceChildren();
  }
  get firstElementChild() {
    return this.children[0] || null;
  }
  get childNodes() {
    return [...this.children];
  }
  get isConnected() {
    return body.contains(this);
  }
  contains(element) {
    return walk(this).includes(element);
  }
  appendChild(element) {
    element.remove();
    this.children.push(element);
    element.parentNode = this;
    return element;
  }
  append(...elements) {
    elements.forEach((element) => this.appendChild(element));
  }
  replaceChildren(...elements) {
    [...this.children].forEach((child) => child.remove());
    this.append(...elements);
  }
  remove() {
    if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((child) => child !== this);
    this.parentNode = null;
  }
  querySelectorAll(selector) {
    return walk(this)
      .slice(1)
      .filter((element) => selector.split(/,\s*/).some((part) => matches(element, part)));
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  closest(selector) {
    for (let element = this; element; element = element.parentNode) if (matches(element, selector)) return element;
    return null;
  }
  setAttribute(key, value) {
    this.attrs[key] = String(value);
  }
  getAttribute(key) {
    return this.attrs[key] ?? null;
  }
  removeAttribute(key) {
    delete this.attrs[key];
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  focus() {
    document.activeElement = this;
  }
  blur() {
    if (document.activeElement === this) document.activeElement = body;
  }
  async dispatch(type, props = {}) {
    const event = {
      type,
      target: this,
      defaultPrevented: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
      stopPropagation() {
        this.stopped = true;
      },
      ...props,
    };
    for (let element = this; element; element = element.parentNode) {
      for (const fn of element.listeners[type] || []) await fn(event);
      if (event.stopped) break;
    }
    return event;
  }
  click() {
    return this.disabled ? Promise.resolve() : this.dispatch("click");
  }
  getContext() {
    return { measureText: (text) => ({ width: text.length * 10 }) };
  }
}
const body = new El("body");
globalThis.document = {
  body,
  activeElement: body,
  documentElement: new El("html"),
  createElement: (tag) => new El(tag),
  querySelector: () => null,
  getElementById: (id) => walk(body).find((element) => element.id === id),
};
Object.defineProperty(globalThis, "navigator", { value: { platform: "Mac" }, configurable: true });
globalThis.addEventListener = () => {};
const errorRegistry = JSON.parse(readFileSync(new URL("../../src/bmpt/web/error-codes.json", import.meta.url), "utf8"));
globalThis.fetch = async (url) => {
  assert.equal(url, "/error-codes.json");
  return { ok: true, json: async () => errorRegistry };
};
const observers = [];
globalThis.IntersectionObserver = class {
  constructor(callback) {
    this.callback = callback;
    this.items = new Set();
    observers.push(this);
  }
  observe(element) {
    this.items.add(element);
  }
  unobserve(element) {
    this.items.delete(element);
  }
  disconnect() {
    this.items.clear();
  }
  reveal() {
    this.callback(
      [...this.items].filter((item) => item.isConnected).map((target) => ({ target, isIntersecting: true })),
    );
  }
};
const { createImportPage, entryIdentity, catalogEntries } = await import("../../src/bmpt/web/js/mods/batch-import.js");
const { importAssistants, suggestImports } = await import("../../src/bmpt/web/js/mods/import-assistants.js");
const {
  importArtwork,
  clipButtonPatterns,
  selectionWindow,
  ROW_SELECTION,
  ROW_SCALE,
  ROW_WIDTH,
  ROW_HEIGHT,
  PAPER_CENTRE,
  EMPTY_GAP,
  emptyBlock,
} = await import("../../src/bmpt/web/js/mods/import-layout.js");
const { DIALOG_H } = await import("../../src/bmpt/web/js/mods/batch-import.js");
const { frameOutline } = await import("../../src/bmpt/web/js/ui/row-thumbnail.js");
const { ROW_W: OPTION_WIDTH, rowBase, radioRow } = await import("../../src/bmpt/web/js/settings/settings-rows.js");
const { S } = await import("../../src/bmpt/web/js/core/util.js");
const { SPACE, TYPE, LINE, CONTROL, POPUP_FOOTER, POPUP_FRAME, POPUP_TYPE } = await import(
  "../../src/bmpt/web/js/ui/ui-tokens.js"
);
const { container } = await import("../../src/bmpt/web/js/ui/ui-grid.js");
// separate lines of a row stack LINE.stack of the row's one size apart (List_01's meta lines)
const PITCH = LINE.stack * TYPE.dense.fs;
// run a page test in en-US and zh-CN (the design system's geometry is checked in both), restoring en-US after
const inLocales = (name, fn) => {
  for (const locale of ["en-US", "zh-CN"])
    test(`${name} in ${locale}`, async () => {
      const load = (code) =>
        flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${code}.json`, import.meta.url), "utf8")));
      try {
        setStrings(locale, load(locale));
        await fn(locale);
      } finally {
        setStrings("en-US", load("en-US"));
      }
    });
};
const { createImportState, sourceFolder } = await import("../../src/bmpt/web/js/mods/import-state.js");
const { setStrings, T } = await import("../../src/bmpt/web/js/core/i18n.js");
// a conversion route as the page words it, from the current locale's own server and platform names
const conversion = (server, platform) => {
  const side = (from, on) => `${T(`settings.server.${from}`)} ${T(`import.source.${on}`)}`;
  return T("import.source.route", { source: side(server, platform), target: side("global", "windows") });
};
const flatten = (data, prefix = "", result = {}) => {
  for (const [key, value] of Object.entries(data)) {
    if (typeof value === "object") flatten(value, `${prefix}${key}.`, result);
    else result[prefix + key] = value;
  }
  return result;
};
setStrings(
  "en-US",
  flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
);
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  return { promise, resolve, reject };
};
const flush = async () => {
  for (let i = 0; i < 35; i++) await Promise.resolve();
};
const options = {
  matchStrategy: "containerNameType",
  assetTypes: ["ALL"],
  skipUnchanged: true,
  crcCorrection: "auto",
  compression: "lzma",
  extraBytes: "0x08080808",
  createBackup: true,
  threads: 4,
  outputFolder: null,
  enableAfterImport: true,
};
const filled = (text, params) => text.replace(/\{(\w+)\}/g, (_, key) => params[key] ?? "");
const entry = (id, state = "ready", kind = "portrait") => ({
  id,
  paths: [`/fixtures/${id}.bundle`],
  alt: id,
  core: `${id}_spr`,
  resourceType: kind,
  files: [{ path: `/fixtures/${id}.bundle`, size: 1024, target: `${id}_spr.bundle` }],
  size: 1024,
  state,
  reason: state === "blocked" ? "no_target" : null,
  libraryId: state === "library" ? "lib-known" : null,
  preview: ["portrait", "memorialLobby", "chibi"].includes(kind) ? { kind: "import", key: `source-${id}` } : null,
});
const mixed = () => [
  entry("a"),
  entry("b", "update", "memorialLobby"),
  entry("c", "library"),
  entry("d", "installed"),
  entry("e", "blocked", "chibi"),
];
const catalog = {
  students: ["a", "b", "c", "d", "e"].map((id) => ({
    key: id,
    alts: [
      {
        key: id,
        customAliases: id === "a" ? ["Saved Alias"] : [],
        fileId: `${id}_spr`,
        portrait: `${id}_spr`,
        memorialLobby: `${id}_home`,
        chibi: `${id}_chibi`,
        officialThumbnail: `/portrait/${id}.png`,
        background: `/bg/${id}.png`,
        names: { en: { full: `Student ${id}` }, ja: { full: `JP ${id}` } },
      },
    ],
  })),
};

async function fixture({ licensed = false, native = true, suggest, countIcons = false, blockedConfirm = false } = {}) {
  body.replaceChildren();
  observers.length = 0;
  const host = body.appendChild(new El()),
    dialog = body.appendChild(new El());
  dialog.id = "dialog";
  dialog.hidden = true;
  const calls = [],
    analyses = [],
    runs = [],
    sources = [],
    messages = [],
    answers = [],
    thumbs = [],
    chibiThumbs = [],
    scopes = [],
    popupStack = [],
    holds = [],
    frames = [];
  let pickerHold = null,
    pickerPaths = [],
    pickError = null,
    optionsError = null,
    saveError = null,
    changed = 0;
  const call = async (method, params) => {
    calls.push({ method, params });
    if (method === "import.options") {
      if (optionsError) throw optionsError;
      return structuredClone(options);
    }
    if (method === "import.setOptions") {
      if (saveError) throw saveError;
      return structuredClone(params);
    }
    if (method === "import.pick") {
      if (pickError) throw pickError;
      if (pickerHold) return pickerHold.promise;
      return { paths: pickerPaths };
    }
    if (method === "import.catalog")
      return {
        students: [
          ...structuredClone(catalog.students),
          {
            key: "future",
            studentNames: { en: "Future" },
            alts: [
              {
                key: "future",
                names: { en: { full: "Future Student" } },
                fileId: "future",
                portrait: null,
                memorialLobby: null,
                chibi: null,
              },
            ],
          },
        ],
      };
    if (["import.analyze", "import.run", "import.setSource", "import.assignAlt"].includes(method)) {
      const list = method === "import.analyze" ? analyses : method === "import.run" ? runs : sources,
        job = { ...deferred(), id: `job-${calls.length}`, params };
      list.push(job);
      return job.id;
    }
    assert.fail(`Unexpected RPC ${method}`);
  };
  const node = (name, pos = [0, 0], widgets = [], children = []) => ({ name, pos, widgets, children, scale: [1, 1] });
  const layouts = makeImportLayouts(),
    layoutSnapshot = structuredClone(layouts),
    rendered = [],
    loaded = [];
  let renderHold = null,
    imagesHold = null,
    thumbsHold = null,
    decodeHold = null,
    thumbnailFor = null;
  const label = (text, fontSize, color, w_, h_, opts = {}) => ({
    text,
    fontSize,
    color,
    w_,
    h_,
    pivot: 4,
    depth: 9,
    ...opts,
  });
  const ui = {
    node,
    label,
    fitText: (text, fs) => ({ text, fs }),
    fitGroup: (captions, fs) => captions.map((text) => ({ text, fs: fs - 2 })),
    glyphWidth: (text, fs) => String(text).length * fs,
    init: async () => {},
    layout: async (name) => {
      loaded.push(name);
      assert.ok(layouts[name], `Unexpected layout ${name}`);
      return layouts[name];
    },
    atlasIndex: () => ({
      Common: {
        Card_Select_Line: FRAME_META,
        ...(countIcons
          ? Object.fromEntries(
              ["Student", "Play", "Craft"].map((name) => [`Common_Icon_${name}`, { width: 48, height: 48 }]),
            )
          : {}),
      },
    }),
    spritePixels: async () => framePixels(),
    find,
    render: async (tree, host, opts) => {
      rendered.push({ tree, opts, host });
      const view = await renderImportTree(tree, host, opts);
      if (renderHold?.predicate(tree)) {
        const hold = renderHold;
        renderHold = null;
        await hold.promise;
      }
      if (imagesHold?.predicate(tree)) {
        view.images = [imagesHold.promise];
        imagesHold = null;
      }
      return view;
    },
    decoded: async (element) => {
      if (decodeHold?.predicate(element)) await decodeHold.promise;
    },
  };
  const popups = {
    ready: async () => {},
    message: async (message) => {
      messages.push(message);
      const answer = answers.shift() || { button: "cancel", checked: false };
      return answer.promise || answer;
    },
    popupFrame: (...args) => {
      frames.push(args);
      return node("Popup");
    },
    opened: (host, close, { el, loading } = {}) => {
      if (loading) {
        el.style.visibility = "hidden";
        el.inert = true;
      }
      popupStack.push({ host, close });
    },
    reveal: async (layer, work) => {
      await Promise.all(work);
      layer.style.visibility = "";
      layer.inert = false;
    },
    ...(blockedConfirm ? { disabledConfirm: () => node("DisabledConfirm") } : {}),
    closed: () => popupStack.pop(),
    closable() {},
    hit: (host, _view, _path, fn, attrs) => {
      const button = new El("button");
      button.dataset.action = attrs.action;
      button.setAttribute("aria-label", attrs.name);
      button.addEventListener("click", fn);
      host.appendChild(button);
      return button;
    },
  };
  // the game's scrollbar (scrollbar.js) on a stand-in: where it was drawn and every sync it was given
  const drawnBars = [];
  const bars = async (barHost, track, options) => {
    const bar = new El();
    bar.className = `scrollbar ${options.className}`;
    bar.track = track;
    bar.options = options;
    bar.syncs = [];
    bar.sync = (visible, total, offset) => {
      bar.syncs.push([visible, total, offset]);
      bar.hidden = total <= visible;
    };
    barHost.appendChild(bar);
    drawnBars.push(bar);
    return bar;
  };
  const page = createImportPage({
    host,
    call,
    ui,
    popups,
    allowed: () => licensed,
    suggest,
    bars,
    loading: {
      hold: (work, opts) => {
        const hold = { opts, active: true };
        holds.push(hold);
        const done = Promise.resolve()
          .then(work)
          .finally(() => {
            hold.active = false;
          });
        opts.until.then(() => {
          hold.active = false;
        });
        return done;
      },
    },
    jobs: (id, progress, options = {}) => {
      const job = [...analyses, ...runs, ...sources].find((job) => job.id === id);
      job.progress = progress;
      job.connection = options.onConnection;
      return job.promise;
    },
    thumbnails: () => {
      const scope = {
        cancel: () => {
          scope.cancelled = true;
        },
        thumb: (...args) => {
          thumbs.push(args);
          return thumbnailFor?.(...args) || thumbsHold?.promise || Promise.resolve(`blob:${args[0]}`);
        },
      };
      scopes.push(scope);
      return scope;
    },
    chibiThumbnails: (...args) => {
      chibiThumbs.push(args);
      return thumbsHold?.promise || Promise.resolve(`blob:chibi:${args[0]}:${args[1]}`);
    },
  });
  const destinations = [];
  const context = {
    info: { native },
    go: (...args) => destinations.push(args),
    goOther: () => destinations.push("other"),
    invalidateStudentList: () => changed++,
  };
  await page.show(context, catalog);
  await flush();
  const action = (name, parent = host) => walk(parent).find((element) => element.dataset.action === name);
  const row = (id) => walk(host).find((element) => element.dataset.entry === id);
  const phase = () => host.children[0].dataset.phase;
  const analyze = async (entries = mixed(), paths = entries.flatMap((entry) => entry.paths)) => {
    const adding = page.drop(paths);
    await flush();
    analyses.at(-1).resolve({ entries, skipped: 0 });
    await adding;
    await page.settled();
    await flush();
    return adding;
  };
  return {
    page,
    context,
    destinations,
    host,
    dialog,
    layouts,
    layoutSnapshot,
    rendered,
    loaded,
    calls,
    drawnBars,
    frames,
    holds,
    holdPicker: () => {
      pickerHold = deferred();
      return pickerHold;
    },
    holdThumbs: () => {
      thumbsHold = deferred();
      return thumbsHold;
    },
    thumbnailFor: (fn) => {
      thumbnailFor = fn;
    },
    holdDecode: (predicate) => {
      decodeHold = { ...deferred(), predicate };
      return decodeHold;
    },
    holdImages: (predicate) => {
      const hold = { ...deferred(), predicate };
      imagesHold = hold;
      return hold;
    },
    holdRender: (predicate) => {
      const hold = { ...deferred(), predicate };
      renderHold = hold;
      return hold;
    },
    analyses,
    runs,
    sources,
    messages,
    answers,
    thumbs,
    scopes,
    popupStack,
    action,
    row,
    phase,
    analyze,
    chibiThumbs,
    changed: () => changed,
    picker: (paths) => {
      pickerPaths = paths;
    },
    pickError: (error) => {
      pickError = error;
    },
    optionsError: (error) => {
      optionsError = error;
    },
    saveError: (error) => {
      saveError = error;
    },
  };
}

test("empty screen has add actions and zero Mods, without AI UI or tooltips", async () => {
  const h = await fixture();
  assert.equal(h.phase(), "idle");
  assert.match(h.host.textContent, /No Mods/);
  assert.doesNotMatch(h.host.textContent, /0 Mods/);
  assert.equal(h.action("start").disabled, true);
  assert.equal(h.action("files").disabled, false);
  assert.equal(h.action("folder").disabled, false);
  assert.doesNotMatch(h.host.textContent, /AI|master switch|step/i);
  assert.ok(walk(h.host).every((element) => !element.getAttribute("title")));
});

test("preview and game choices lead Advanced Options as On/Off rows and save independently", async () => {
  const h = await fixture();
  assert.doesNotMatch(h.host.textContent, /Select for Preview|Apply to Game/, "not on the page itself");
  await h.page.openOptions();
  await h.page.settled();
  const groups = walk(h.dialog)
    .filter((element) => element.dataset.option)
    .slice(0, 2);
  assert.deepEqual(
    groups.map((group) => group.dataset.option),
    ["previewAfterImport", "enableAfterImport"],
  );
  assert.deepEqual(
    groups.map((group) => group.getAttribute("aria-label")),
    ["Select for Preview", "Apply to Game"],
  );
  const choice = (group, value) => walk(group).find((element) => element.dataset.value === value);
  assert.equal(choice(groups[0], "false").getAttribute("aria-checked"), "true", "preview selection defaults off");
  assert.equal(choice(groups[1], "true").getAttribute("aria-checked"), "true", "application keeps its saved on");
  await choice(groups[0], "true").click();
  await choice(groups[1], "false").click();
  await h.action("ok", h.dialog).click();
  await flush();
  const saved = h.calls.filter((call) => call.method === "import.setOptions").at(-1).params;
  assert.equal(saved.previewAfterImport, true);
  assert.equal(saved.enableAfterImport, false);
  assert.equal(h.page.importState.state.options.previewAfterImport, true);
  assert.equal(h.page.importState.state.options.enableAfterImport, false);
});

test("the empty list's message and drop hint centre on the grey frame, with or without search", async () => {
  const h = await fixture();
  const [cx, cy] = PAPER_CENTRE(S);
  const centre = (element) => {
    const [x, y, w, hh] = rectOf(element);
    return [x + w / 2, y + hh / 2];
  };
  for (const searching of [false, true]) {
    if (searching) {
      await h.action("searchToggle").click();
      await h.page.settled();
    }
    const list = h.host.querySelector(".import-list"),
      [, top] = rectOf(list);
    const [title, note] = h.host.querySelector(".import-empty").children.map(centre);
    // the stand-in canvas has no ink metrics: each label's ink is its em box, both at the same size
    closeTo(title[0] + 26, cx);
    closeTo(note[0] + 26, cx);
    closeTo(note[1] - title[1], EMPTY_GAP);
    closeTo(top + (title[1] + note[1]) / 2, cy);
  }
});

test("the empty block puts its ink centre on the frame's centre", () => {
  const at = emptyBlock(300, { top: -20, bottom: 8 }, { top: -10, bottom: 12 }, 85);
  closeTo((at.title - 20 + (at.note + 12)) / 2, 300);
  closeTo(at.note - at.title, 85);
  const single = emptyBlock(300, { top: -20, bottom: 8 });
  closeTo(single.title + (-20 + 8) / 2, 300);
  assert.equal(single.note, null);
});

test("Remove Imported keeps pending and failed rows and never calls a library mutation", async () => {
  const h = await fixture();
  await h.analyze([
    entry("a"),
    entry("b", "library"),
    entry("c", "installed"),
    entry("d", "blocked"),
    entry("e", "done"),
  ]);
  const before = h.calls.length;
  await h.action("removeImported").click();
  await h.page.settled();
  assert.deepEqual(
    h.page.importState.state.entries.map((row) => row.id),
    ["a", "d"],
  );
  assert.equal(h.calls.length, before);
  assert.equal(h.page.importState.state.checked.has("a"), true);
});

test("manual character picker searches cross-server students and confirms ownership through its own RPC", async () => {
  const h = await fixture();
  const unknown = { ...entry("unidentified", "blocked", "memorialLobby"), alt: null, reason: "mod_target_unknown" };
  await h.analyze([unknown]);
  await h.action("assignCharacter").click();
  await flush();
  await h.page.settled();
  const search = h.dialog.querySelector("input");
  search.value = "Future";
  await search.dispatch("input");
  await h.page.settled();
  assert.match(h.dialog.textContent, /Future Student/);
  const future = walk(h.dialog).find((element) => element.dataset.value === "future");
  await future.click();
  const confirming = h.action("ok", h.dialog).click();
  await flush();
  assert.deepEqual(h.calls.find((call) => call.method === "import.assignAlt").params, {
    id: "unidentified",
    alt: "future",
  });
  h.sources.at(-1).resolve({
    ...unknown,
    alt: "future",
    assignedAlt: "future",
    libraryOnly: true,
    state: "ready",
    reason: null,
    revision: 9,
  });
  await confirming;
  await h.page.settled();
  assert.equal(h.page.importState.state.entries[0].alt, "future");
  assert.equal(h.page.importState.state.analysisRevision, 9);
});

test("Assign Character says so when nothing matches, and blocks Confirm while the chosen student is filtered out", async () => {
  const h = await fixture({ blockedConfirm: true });
  const unknown = { ...entry("unidentified", "blocked", "memorialLobby"), alt: null, reason: "mod_target_unknown" };
  await h.analyze([unknown]);
  await h.action("assignCharacter").click();
  await flush();
  await h.page.settled();
  const ok = h.action("ok", h.dialog),
    search = h.dialog.querySelector("input");
  const confirm = () => h.rendered.findLast((item) => item.tree.name === "DisabledConfirm").host;
  const type = async (value) => {
    search.value = value;
    await search.dispatch("input");
    await h.page.settled();
    await flush();
  };
  const assigned = () => h.calls.filter((call) => call.method === "import.assignAlt").length;
  assert.equal(ok.disabled, false, "nothing chosen yet: as before");
  assert.equal(confirm().hidden, true);
  await type("Future");
  await walk(h.dialog)
    .find((element) => element.dataset.value === "future")
    .click();
  assert.equal(ok.disabled, false);
  assert.doesNotMatch(h.dialog.textContent, /No matching assets/);
  // a search that matches nothing: the message in the list, Confirm blocked and drawn as the game's disabled button
  await type("zzz-no-such-student");
  assert.match(h.dialog.textContent, /No matching assets/);
  assert.equal(walk(h.dialog).filter((element) => element.dataset.value).length, 0, "no options");
  assert.equal(ok.disabled, true);
  assert.equal(ok.getAttribute("aria-disabled"), "true");
  assert.equal(confirm().hidden, false);
  await h.action("ok", h.dialog).click();
  await flush();
  assert.equal(assigned(), 0, "the hidden choice is not assigned");
  // a match that leaves the chosen student out blocks too; one that includes the student frees Confirm
  await type("Student a");
  assert.doesNotMatch(h.dialog.textContent, /No matching assets/);
  assert.equal(ok.disabled, true, "Future Student is hidden by this search");
  await type("");
  assert.equal(ok.disabled, false);
  assert.equal(confirm().hidden, true);
  assert.equal(ok.getAttribute("aria-disabled"), "false");
  const confirming = ok.click();
  await flush();
  assert.equal(assigned(), 1);
  h.sources.at(-1).resolve({
    ...unknown,
    alt: "future",
    assignedAlt: "future",
    libraryOnly: true,
    state: "ready",
    reason: null,
    revision: 9,
  });
  await confirming;
  await h.page.settled();
});

test("language changes retain import choices, search input and capture scope without another analysis", async () => {
  const h = await fixture({ licensed: true });
  try {
    await h.analyze();
    h.page.importState.select("b");
    h.page.importState.checkAll(true);
    const checked = [...h.page.importState.state.checked],
      selected = h.page.importState.state.selected;
    const input =
      h.host.querySelector("input.student-list-search") ||
      h.host.querySelectorAll("input").find((el) => el.classList.contains("student-list-search"));
    const calls = h.calls.length,
      scope = h.scopes[0];
    for (const lang of ["ja-JP", "en-US", "ja-JP"]) {
      const strings = flatten(
        JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${lang}.json`, import.meta.url), "utf8")),
      );
      setStrings(lang, strings);
      h.page.relabel();
      await h.page.settled();
      assert.equal(h.action("files").getAttribute("aria-label"), strings["webui.import.addFiles"]);
      assert.equal(input.getAttribute("aria-label"), strings["webui.import.search"]);
      assert.ok(input.isConnected, "the text input is not recreated");
      assert.equal(h.page.importState.state.selected, selected);
      assert.deepEqual([...h.page.importState.state.checked], checked);
      assert.equal(h.scopes.length, 1);
      assert.ok(!scope.cancelled);
      assert.equal(h.calls.length, calls, "no analysis or settings reread during localization");
    }
  } finally {
    h.page.hide();
    setStrings(
      "en-US",
      flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
    );
  }
});

test("four incoming chibis render in the list and comparison without a Spine licence", async () => {
  const h = await fixture();
  await h.analyze(["a", "b", "c", "d"].map((id) => entry(id, "ready", "chibi")));
  for (const [index, id] of ["a", "b", "c", "d"].entries()) {
    const list = h.host.querySelector(".import-list");
    list.scrollTop = index * ROW_HEIGHT;
    await list.dispatch("scroll");
    await h.page.settled();
    assert.equal(h.row(id).querySelector(".import-thumb").dataset.source, `blob:chibi:${id}:import:source-${id}`);
    assert.ok(h.chibiThumbs.some(([key, source]) => key === id && source === `import:source-${id}`));
  }
  assert.equal(h.thumbs.length, 0, "chibis use only the 3D renderer");
  h.page.importState.select("b");
  await h.page.settled();
  assert.deepEqual(
    h.host.querySelectorAll(".import-preview-image").map((image) => image.dataset.source),
    ["blob:chibi:b:live", "blob:chibi:b:import:source-b"],
  );
  await h.action("start").click();
  await flush();
  h.runs[0].resolve({
    results: ["a", "b", "c", "d"].map((id) => ({ id, outcome: "imported", libraryId: `lib-${id}` })),
  });
  await flush();
  await h.page.results();
  await h.page.settled();
  assert.ok(
    !h.chibiThumbs.some(([, source]) => source.startsWith("mod:")),
    "result artwork reuses the analyzed input preview",
  );
});

test("an NPC chibi without a student list entry renders from the analyzed alt key", async () => {
  const h = await fixture();
  await h.analyze([{ ...entry("en0002", "ready", "chibi"), core: "en0002" }]);
  assert.equal(h.row("en0002").querySelector(".import-thumb").dataset.source, "blob:chibi:en0002:import:source-en0002");
  assert.deepEqual(
    h.host.querySelectorAll(".import-preview-image").map((image) => image.dataset.source),
    ["blob:chibi:en0002:live", "blob:chibi:en0002:import:source-en0002"],
  );
});

test("a refused row's badge opens its reason and what the check read of its files", async () => {
  const h = await fixture(),
    pending = h.page.drop(["/fixtures/folder"]);
  await flush();
  const refused = {
    ...entry("e", "blocked", "chibi"),
    error: {
      code: "mod_platform_mismatch",
      params: { file: "e.bundle", platform: "Android", expected: "StandaloneWindows64" },
    },
    reason: "mod_platform_mismatch",
    bundles: [
      { file: "e.bundle", platforms: ["Android"], unity: ["2021.3"], cabs: ["cab-" + "1".repeat(32)], references: 0 },
    ],
  };
  h.analyses[0].resolve({ entries: [entry("a"), refused], skipped: 0 });
  await pending;
  await h.page.settled();
  assert.equal(h.row("a").querySelector(".import-row-badge"), null, "a ready row has no details");
  const before = h.messages.length;
  h.row("e").querySelector(".import-row-badge").click();
  await flush();
  const shown = h.messages.at(-1);
  assert.equal(h.messages.length, before + 1);
  assert.equal(shown.title, "Details");
  assert.equal(
    shown.lines[0],
    "Incompatible Platform - build target Android, required StandaloneWindows64 (E3007)",
    "the reason carries the reference and no file name",
  );
  assert.deepEqual(shown.lines.slice(1), ["e.bundle\nBuild Target: Android\nUnity Version: 2021.3"]);
  assert.ok(!("compact" in shown), "details use the default content-fitted frame");
  assert.equal(h.page.importState.state.selected, "a", "opening the details does not select the row");
});

test("analyzing locks edits; mixed states default to ready/update only, with aligned row cells", async () => {
  const h = await fixture(),
    pending = h.page.drop(["/fixtures/folder"]);
  await flush();
  assert.equal(h.phase(), "analyzing");
  assert.doesNotMatch(h.host.textContent, /Analyzing/);
  for (const action of ["files", "folder", "clear", "recheck", "options", "start"])
    assert.equal(h.action(action).disabled, true);
  h.analyses[0].resolve({ entries: mixed(), skipped: 3 });
  await pending;
  await h.page.settled();
  assert.deepEqual([...h.page.importState.state.checked], ["a", "b"]);
  assert.equal(h.action("start").getAttribute("aria-label"), "Import (2)");
  for (const id of ["c", "d", "e"]) {
    const input = h.row(id).querySelector("input");
    assert.equal(input.checked, false);
    assert.equal(input.disabled, true);
    h.page.importState.toggle(id, true);
    assert.equal(h.page.importState.state.checked.has(id), false);
  }
  assert.match(h.row("e").textContent, /No Matching Game File/);
  assert.match(h.row("a").textContent, /Saved Alias/);
  // the same cells, and a refused row's badge opens its details
  assert.equal(h.row("a").children.length + 1, h.row("e").children.length);
  assert.ok(h.row("e").querySelector(".import-row-badge") && !h.row("a").querySelector(".import-row-badge"));
  assert.equal(h.thumbs.length, 0, "declined Spine licence leaves thumbnail slots empty");
});

test("search includes all catalog names and aliases; state counts are unfiltered and sort toggles", async () => {
  const h = await fixture();
  await h.analyze();
  await h.action("searchToggle").click();
  const search = h.host.querySelector(".import-search");
  search.value = "JP b";
  await search.dispatch("input", { isComposing: true });
  assert.ok(h.row("a"));
  await search.dispatch("compositionend");
  await h.page.settled();
  assert.ok(!h.row("a"));
  assert.ok(h.row("b"));
  await h.action("filter").click();
  await flush();
  await h.page.settled();
  assert.match(h.dialog.textContent, /Already in Library \(1\)/);
  await walk(h.dialog)
    .find((e) => e.dataset.value === "blocked")
    .click();
  await h.action("ok", h.dialog).click();
  await h.page.settled();
  assert.ok(!h.row("b"));
  search.value = "";
  await search.dispatch("input");
  await h.page.settled();
  assert.ok(h.row("e"));
  await h.action("filter").click();
  await flush();
  await walk(h.dialog)
    .find((e) => e.dataset.value === "all")
    .click();
  await h.action("ok", h.dialog).click();
  await h.page.settled();
  const before = walk(h.host)
    .filter((element) => element.dataset.entry)
    .map((element) => element.dataset.entry);
  await h.action("order").click();
  await h.page.settled();
  assert.deepEqual(
    walk(h.host)
      .filter((element) => element.dataset.entry)
      .map((element) => element.dataset.entry),
    before.reverse(),
  );
});

test("all/none follow eligibility; removal keeps source files out of the next full analysis", async () => {
  const h = await fixture();
  await h.analyze();
  await h.action("none").click();
  assert.equal(h.page.importState.state.checked.size, 0);
  await h.action("all").click();
  assert.deepEqual([...h.page.importState.state.checked], ["a", "b"]);
  await h.row("b").querySelector("button").click();
  await h.action("remove").click();
  await h.page.settled();
  assert.ok(!h.row("b"));
  const recheck = h.page.importState.recheck();
  await flush();
  assert.deepEqual(
    h.analyses.at(-1).params.paths,
    mixed()
      .filter((entry) => entry.id !== "b")
      .flatMap((entry) => entry.paths),
  );
  h.analyses.at(-1).resolve({ entries: mixed().filter((entry) => entry.id !== "b"), skipped: 0 });
  await recheck;
  await h.action("clear").click();
  assert.equal(h.page.importState.state.entries.length, 0);
  assert.equal(h.action("start").disabled, true);
});

test("file and folder pickers follow the contract; recursive resets off and cancellation adds nothing", async () => {
  const h = await fixture();
  await h.action("files").click();
  await flush();
  assert.deepEqual(h.calls.find((call) => call.method === "import.pick").params, { folder: false, recursive: false });
  assert.equal(h.analyses.length, 0);
  h.answers.push({ button: "ok", checked: true });
  await h.action("folder").click();
  await flush();
  assert.deepEqual(h.calls.filter((call) => call.method === "import.pick").at(-1).params, {
    folder: true,
    recursive: true,
  });
  h.answers.push({ button: "cancel", checked: true });
  await h.action("folder").click();
  await flush();
  assert.equal(h.messages.at(-1).check.checked, false);
  assert.equal(h.calls.filter((call) => call.method === "import.pick").length, 2);
});

test("duplicate source paths are silently skipped; new input analyzes all retained files", async () => {
  const h = await fixture();
  await h.analyze([entry("a")]);
  await h.page.drop(entry("a").paths);
  assert.equal(h.analyses.length, 1);
  const adding = h.page.drop([...entry("a").paths, ...entry("b").paths]);
  await flush();
  assert.deepEqual(h.analyses.at(-1).params.paths, ["/fixtures/a.bundle", "/fixtures/b.bundle"]);
  h.analyses.at(-1).resolve({ entries: [entry("a"), entry("b")], skipped: 1 });
  await adding;
  assert.equal(h.page.importState.state.entries.length, 2);
  assert.doesNotMatch(h.host.textContent, /duplicate/i);
});

test("Import starts immediately with only selected eligible entries and no confirmation popup", async () => {
  const h = await fixture();
  await h.analyze();
  h.page.importState.toggle("a", false);
  await h.action("start").click();
  await flush();
  assert.equal(h.messages.length, 0);
  assert.equal(h.runs.length, 1);
  assert.deepEqual(h.runs[0].params.ids, ["b"]);
  h.runs[0].resolve({ results: [] });
  await flush();
});

test("running captures IDs/options, follows job progress, survives hiding and shows per-Mod results", async () => {
  const h = await fixture();
  await h.analyze();
  h.answers.push({ button: "ok" });
  await h.action("start").click();
  await flush();
  assert.equal(h.phase(), "running");
  assert.deepEqual(h.runs[0].params, { ids: ["a", "b"], options });
  assert.equal(h.action("options").disabled, true);
  assert.equal(h.row("a").querySelector("input").disabled, true);
  h.runs[0].progress({ done: 0, index: 2, total: 2, current: "b", phase: "update", step: "import.step.crc" });
  await h.page.settled();
  assert.equal(h.host.querySelector(".import-progress"), null);
  assert.doesNotMatch(h.host.textContent, /Updating.*Student b/);
  assert.equal(
    h.holds.findLast((hold) => hold.active).opts.progress(),
    "Completed 0 / 2, remaining 2\nUpdating Student b - Memorial Lobby - Repairing CRC",
  );
  h.page.hide();
  assert.equal(h.scopes[0].cancelled, true);
  h.runs[0].resolve({
    results: [
      { id: "a", outcome: "imported", reason: null, libraryId: "lib-a", applied: false },
      { id: "b", outcome: "failed", reason: "unreadable", libraryId: null, applied: false },
    ],
  });
  await flush();
  await h.page.show(h.context, catalog);
  assert.equal(h.phase(), "done");
  assert.equal(h.changed(), 1);
  assert.equal(h.action("start").getAttribute("aria-label"), "View Results");
  assert.doesNotMatch(h.host.textContent, /Done: 1, failed: 1/);
  await h.page.results();
  assert.match(h.dialog.textContent, /Added to Library/);
  assert.match(h.dialog.textContent, /Not Applied/);
  assert.match(h.dialog.textContent, /Unreadable File/);
  assert.equal(walk(h.dialog).filter((element) => element.dataset.result).length, 2);
  await h.action("ok", h.dialog).click();
  assert.equal(h.dialog.hidden, true);
});

test("a disconnected import keeps its original job and completed count until resumed results arrive", async () => {
  const h = await fixture();
  await h.analyze([entry("a"), entry("b", "convert", "memorialLobby")]);
  await h.action("start").click();
  await flush();
  const job = h.runs[0];
  job.progress({
    completed: 1,
    done: 1,
    remaining: 1,
    total: 2,
    current: "b",
    index: 2,
    phase: "convert",
    step: "import.step.crc",
  });
  job.connection(false);
  await h.page.settled();
  assert.equal(h.phase(), "running");
  assert.equal(h.page.importState.state.jobId, job.id);
  assert.equal(h.page.importState.state.reconnecting, true);
  assert.equal(h.page.importState.state.error, null);
  assert.equal(h.holds.findLast((hold) => hold.active).opts.progress(), "Completed 1 / 2, remaining 1\nReconnecting");
  assert.equal(h.action("recheck").disabled, true);
  assert.equal(h.action("start").disabled, true);
  assert.equal(await h.page.importState.start(), false);
  assert.equal(await h.page.importState.recheck(), false);
  assert.equal(await h.page.drop(entry("c").paths), false);
  assert.equal(h.calls.filter(({ method }) => method === "import.run").length, 1);
  assert.equal(h.analyses.length, 1, "loss of status transport must not reanalyze or resubmit the batch");
  h.page.hide();
  await h.page.show(h.context, catalog);
  await h.page.settled();
  assert.equal(h.page.importState.state.jobId, job.id);
  assert.equal(h.page.importState.state.reconnecting, true);
  job.connection(true);
  await h.page.settled();
  assert.equal(h.page.importState.state.reconnecting, false);
  assert.match(h.holds.findLast((hold) => hold.active).opts.progress(), /^Completed 1 \/ 2, remaining 1\n/);
  assert.doesNotMatch(h.holds.findLast((hold) => hold.active).opts.progress(), /Reconnecting/);
  const results = [
    { id: "a", outcome: "imported", libraryId: "resumed-a" },
    { id: "b", outcome: "failed", state: "blocked", reason: "unreadable", libraryId: null },
  ];
  job.resolve({ results });
  await flush();
  await h.page.settled();
  await flush();
  assert.equal(h.phase(), "done");
  assert.deepEqual(h.page.importState.state.results, results);
  assert.equal(h.page.importState.state.entries.find(({ id }) => id === "a").libraryId, "resumed-a");
  assert.equal(h.page.importState.state.entries.find(({ id }) => id === "b").state, "blocked");
  assert.equal(h.page.importState.state.jobId, null);
  assert.equal(h.page.importState.state.reconnecting, false);
  assert.equal(
    h.holds.some((hold) => hold.active),
    false,
  );
  job.connection(false);
  job.progress({ done: 0, total: 2 });
  assert.equal(h.page.importState.state.reconnecting, false);
  assert.equal(h.page.importState.state.progress, null);
  assert.equal(h.calls.filter(({ method }) => method === "import.run").length, 1);
});

test("analysis reconnection retains numeric progress and ignores old connection callbacks after the next job starts", async () => {
  const h = await fixture(),
    adding = h.page.drop(entry("a").paths);
  await flush();
  const job = h.analyses[0];
  job.progress({ current: 3, total: 8 });
  job.connection(false);
  assert.equal(h.phase(), "analyzing");
  assert.equal(h.page.importState.busy(), true);
  assert.equal(h.holds.findLast((hold) => hold.active).opts.progress(), "Reconnecting 3 / 8");
  assert.equal(await h.page.importState.recheck(), false);
  assert.equal(h.analyses.length, 1);
  job.connection(true);
  assert.equal(h.holds.findLast((hold) => hold.active).opts.progress(), "Analyzing 3 / 8");
  job.resolve({ entries: [entry("a")], skipped: 0, revision: 9 });
  await adding;
  await h.page.settled();
  assert.equal(h.phase(), "idle");
  assert.equal(h.page.importState.state.valid, true);
  assert.equal(h.page.importState.state.jobId, null);
  await h.action("start").click();
  await flush();
  job.connection(false);
  job.progress({ current: 0, total: 8 });
  assert.equal(h.phase(), "running");
  assert.equal(h.page.importState.state.jobId, h.runs[0].id);
  assert.equal(h.page.importState.state.reconnecting, false);
  assert.equal(h.page.importState.state.progress.total, 1);
  h.runs[0].resolve({ results: [] });
  await flush();
  await h.page.settled();
});

test("manual-source analysis stays busy while reconnecting and still reports a terminal job failure", async () => {
  const h = await fixture();
  await h.analyze([entry("a")]);
  const changing = h.page.importState.setSource("a", "global", "windows");
  await flush();
  const job = h.sources[0];
  job.connection(false);
  assert.equal(h.phase(), "analyzing");
  assert.equal(h.page.importState.state.jobId, job.id);
  assert.equal(h.holds.findLast((hold) => hold.active).opts.progress(), "Reconnecting");
  assert.equal(await h.page.importState.setSource("a", "global", "android"), false);
  assert.equal(h.sources.length, 1);
  job.connection(true);
  job.reject({ code: "entry_changed" });
  await changing;
  await h.page.settled();
  assert.equal(h.phase(), "error");
  assert.equal(h.page.importState.state.error.code, "entry_changed");
  assert.equal(h.page.importState.state.jobId, null);
  assert.equal(h.page.importState.state.reconnecting, false);
});

test("analysis and run errors remain visible and prevent stale execution until recheck", async () => {
  const h = await fixture();
  const adding = h.page.drop(["/fixtures/new.bundle"]);
  await flush();
  h.analyses[0].reject({ code: "game_running" });
  await adding;
  await h.page.settled();
  assert.equal(h.phase(), "error");
  assert.match(h.messages.at(-1).lines.join(" "), /Close the game first/);
  assert.equal(h.action("start").disabled, true);
  assert.equal(h.messages.at(-1).title, "Notice");
  assert.equal(h.messages.at(-1).error, undefined, "a refusal has no Error Report action");
  assert.ok(!h.messages.at(-1).lines.join(" ").includes("E2009"));
  const retry = h.page.importState.recheck();
  await flush();
  assert.deepEqual(h.analyses[1].params.paths, ["/fixtures/new.bundle"]);
  h.analyses[1].resolve({ entries: [entry("a")], skipped: 0 });
  await retry;
  h.answers.push({ button: "ok" });
  await h.action("start").click();
  await flush();
  h.runs[0].reject({ code: "future_error" });
  await flush();
  assert.equal(h.phase(), "error");
  assert.match(h.messages.at(-1).lines.join(" "), /Import Failed/);
  assert.doesNotMatch(h.host.textContent, /future_error/);
  assert.equal(h.action("start").disabled, true);
  assert.equal(h.action("recheck").disabled, false);
});

test("the import page's Failed popup retains a supplied backend reference", async () => {
  const h = await fixture(),
    adding = h.page.drop(["/fixtures/new.bundle"]);
  await flush();
  const error = { code: "mod_parts_missing", ref: "E3999", params: { file: "new.bundle" } };
  h.analyses[0].reject(error);
  await adding;
  await h.page.settled();
  assert.equal(h.messages.at(-1).title, "Failed");
  assert.ok(h.messages.at(-1).lines.at(-1).endsWith(" (E3999)"));
  assert.equal(h.messages.at(-1).error, error);
});

test("advanced options save the exact Options contract and isolate ALL from individual types", async () => {
  const h = await fixture();
  await h.page.openOptions();
  const inputs = walk(h.dialog).filter((element) => element.tagName === "INPUT");
  const types = h.dialog.querySelector("fieldset").querySelectorAll("input");
  assert.equal(types[0].checked, true);
  types[1].checked = true;
  await types[1].dispatch("change");
  assert.equal(types[0].checked, false);
  const workers = inputs.find((input) => input.type === "number");
  workers.value = "0";
  await workers.dispatch("input");
  await h.action("ok", h.dialog).click();
  assert.match(h.dialog.textContent, /Threads: 1 or more/);
  assert.equal(h.dialog.hidden, false);
  workers.value = "8";
  await workers.dispatch("input");
  const output = inputs.find((input) => input.getAttribute("aria-label") === "Output Folder");
  output.value = " /fixtures/output ";
  await output.dispatch("input");
  await h.action("ok", h.dialog).click();
  assert.equal(h.dialog.hidden, true);
  assert.deepEqual(h.calls.find((call) => call.method === "import.setOptions").params, {
    ...options,
    assetTypes: ["Texture2D"],
    threads: 8,
    outputFolder: "/fixtures/output",
  });
});

test("options save errors keep the dialog open and report localized text", async () => {
  const h = await fixture();
  await h.page.openOptions();
  h.saveError({ code: "bad_params" });
  await h.action("ok", h.dialog).click();
  assert.equal(h.dialog.hidden, false);
  assert.match(h.dialog.textContent, /Invalid parameters/);
  await h.action("cancel", h.dialog).click();
  assert.equal(h.dialog.hidden, true);
});

test("licensed previews pair the current game with analyzed sources and draw incoming row thumbnails", async () => {
  const h = await fixture({ licensed: true });
  await h.analyze();
  assert.ok(h.thumbs.some(([base]) => base.includes("/portrait/a_spr/")));
  assert.ok(h.thumbs.some(([base, frame]) => base.includes("/import/source-a/") && frame === "portrait"));
  assert.doesNotMatch(h.host.textContent, /Preview Unavailable/);
  for (const observer of observers) observer.reveal();
  await flush();
  assert.ok(
    h.thumbs.some(
      ([base, frame, , memorialLobby]) => base.includes("/import/source-b/") && frame === "card" && memorialLobby,
    ),
  );
  assert.ok(!h.thumbs.some(([base, frame]) => base.includes("/memorialLobby/b_home/") && frame === "card"));
  h.page.importState.select("c");
  await flush();
  assert.ok(h.thumbs.some(([base]) => base.includes("/mod/lib-known/")));
  h.page.importState.select("b");
  await flush();
  assert.ok(h.thumbs.some(([base]) => base.includes("/memorialLobby/b_home/")));
});

test("missing incoming previews leave the slot empty and never borrow current game art", async () => {
  const h = await fixture({ licensed: true });
  await h.analyze([{ ...entry("a"), preview: null }]);
  assert.match(h.host.textContent, /Preview Unavailable/);
  for (const observer of observers) observer.reveal();
  await flush();
  assert.ok(h.thumbs.every(([base, frame]) => base.includes("/portrait/a_spr/") && frame === "portrait"));
  assert.equal(h.row("a").querySelector(".import-thumb").dataset.source, undefined);
});

test("reanalysis replaces the incoming preview for the same entry ID", async () => {
  const h = await fixture({ licensed: true });
  await h.analyze([entry("a")]);
  const checking = h.page.importState.recheck();
  await flush();
  h.analyses
    .at(-1)
    .resolve({ entries: [{ ...entry("a"), preview: { kind: "import", key: "source-a-new" } }], skipped: 0 });
  await checking;
  await flush();
  assert.ok(h.thumbs.some(([base, frame]) => base.includes("/import/source-a-new/") && frame === "portrait"));
  assert.ok(
    h.host
      .querySelector(".incoming")
      .querySelector(".import-preview-image")
      .dataset.source.includes("/import/source-a-new/"),
  );
});

test("special memorial lobby categories keep memorial lobby source selection and framing", async () => {
  const h = await fixture({ licensed: true });
  const special = structuredClone(catalog);
  special.students[1].alts[0].spineCategory = "spinebackground";
  await h.page.show(h.context, special);
  await h.analyze([entry("b", "ready", "memorialLobby")]);
  assert.ok(
    h.thumbs.some(
      ([base, frame, , memorialLobby, framing]) =>
        base.includes("/memorialLobby/b_home/") && frame === "landscape" && memorialLobby && framing === "scene",
    ),
  );
  assert.ok(
    h.thumbs.some(
      ([base, frame, , memorialLobby, framing]) =>
        base.includes("/import/source-b/") && frame === "landscape" && memorialLobby && framing === "scene",
    ),
  );
});

test("DOM drops forward native paths and browser-only drops explain native availability", async () => {
  const h = await fixture({ native: false });
  await h.host.children[0].dispatch("drop", { dataTransfer: { files: [{ name: "a.bundle" }] } });
  await h.page.settled();
  assert.match(h.messages.at(-1).lines.join(" "), /Not available in browser mode/);
  assert.equal(h.analyses.length, 0);
  await h.host.children[0].dispatch("drop", { dataTransfer: { files: [{ path: "/fixtures/a.bundle" }] } });
  await flush();
  assert.deepEqual(h.analyses[0].params, { paths: ["/fixtures/a.bundle"], recursive: false });
  h.analyses[0].resolve({ entries: [entry("a")], skipped: 0 });
  await flush();
});

test("optional helpers are consulted on copies, failures are contained and selection stays authoritative", async () => {
  const h = await fixture({
    suggest: async ({ entries }) => {
      entries[0].state = "blocked";
      return [{ select: ["e"] }];
    },
  });
  await h.analyze();
  await flush();
  assert.equal(h.page.importState.state.entries[0].state, "ready");
  assert.deepEqual([...h.page.importState.state.checked], ["a", "b"]);
  assert.deepEqual(h.page.importState.state.suggestions, [{ select: ["e"] }]);
  const provider = () => [{ match: "a" }],
    broken = () => {
      throw new Error("optional");
    };
  importAssistants.add(provider);
  importAssistants.add(broken);
  try {
    assert.deepEqual(await suggestImports({ entries: [] }), [{ match: "a" }]);
  } finally {
    importAssistants.clear();
  }
  assert.equal(entryIdentity(entry("a"), catalogEntries(catalog)).name, "Saved Alias");
});

test("initial option loading locks selection and a changed context prevents starting", async () => {
  const reading = deferred(),
    importState = createImportState({
      rpc: async (method) => (method === "import.options" ? reading.promise : "job"),
      waitJob: async () => ({ entries: [entry("a")], skipped: 0 }),
    });
  await importState.add(entry("a").paths);
  const starting = importState.start();
  await flush();
  importState.toggle("a", false);
  assert.equal(importState.state.checked.has("a"), true);
  assert.equal(await importState.add(["/fixtures/later.bundle"]), false);
  importState.invalidate();
  reading.resolve(options);
  assert.equal(await starting, false);
  assert.equal(importState.state.valid, false);
});

test("recheck respects manual deselection and automatically selects newly eligible entries", async () => {
  const h = await fixture();
  await h.analyze();
  h.page.importState.toggle("a", false);
  const recheck = h.page.importState.recheck();
  await flush();
  const entries = mixed();
  entries[4].state = "ready";
  entries[4].reason = null;
  h.analyses.at(-1).resolve({ entries, skipped: 0 });
  await recheck;
  assert.deepEqual([...h.page.importState.state.checked], ["b", "e"]);
});

test("a game-file change during analysis requires another check before import", async () => {
  const h = await fixture(),
    pending = h.page.drop(["/fixtures/a.bundle"]);
  await flush();
  h.page.importState.invalidate();
  h.analyses[0].resolve({ entries: [entry("a")], skipped: 0 });
  await pending;
  await h.page.settled();
  assert.equal(h.page.importState.state.valid, false);
  assert.equal(h.phase(), "error");
  assert.match(h.messages.at(-1).lines.join(" "), /Game files changed, check again/);
  assert.equal(h.action("start").disabled, true);
});

test("failed option reads cannot release an in-flight analysis lock", async () => {
  const reading = deferred(),
    checking = deferred();
  let optionReads = 0;
  const importState = createImportState({
    rpc: async (method) => {
      if (method === "import.options") {
        optionReads++;
        return reading.promise;
      }
      return "job";
    },
    waitJob: () => checking.promise,
  });
  const firstRead = importState.loadOptions(),
    secondRead = importState.loadOptions();
  const analyzing = importState.add(["/fixtures/a.bundle"]);
  await flush();
  reading.reject({ code: "bad_params" });
  await firstRead;
  await secondRead;
  assert.equal(optionReads, 1);
  assert.equal(importState.state.phase, "analyzing");
  assert.equal(importState.busy(), true);
  checking.resolve({ entries: [entry("a")], skipped: 0 });
  await analyzing;
  assert.equal(importState.state.phase, "idle");
  assert.equal(importState.state.valid, true);
});

test("the window's native drop event goes directly to Batch Import on its route", async () => {
  const source = readFileSync(new URL("../../src/bmpt/web/js/app/main.js", import.meta.url), "utf8");
  const drop = source.slice(
    source.indexOf("  // Only Import Mod takes files dropped"),
    source.indexOf('  $("top-option").addEventListener'),
  );
  const calls = [];
  let handler;
  const env = {
    on: (_event, fn) => {
      handler = fn;
    },
    location: { hash: "#/import" },
    addEventListener: () => {},
    BatchImport: { drop: async (paths) => calls.push(paths) },
    notify: () => assert.fail("no drop error"),
    errorText: String,
  };
  new Function("env", `const { ${Object.keys(env).join(", ")} } = env; ${drop}`)(env);
  await handler({ paths: ["/fixtures/a.bundle"] });
  assert.deepEqual(calls, [["/fixtures/a.bundle"]]);
});

const treeNodes = (tree) => [tree, ...(tree.children || []).flatMap(treeNodes)];
test("the page clones runtime Items/Mailbox widgets and has no invented empty preview or key hint", async () => {
  const h = await fixture();
  assert.deepEqual(h.loaded, [
    "UINonEquipmentInventory",
    "UIMailBox",
    "UIMailBoxContent",
    "UIPopup_FilterSort",
    "UINonEquipmentInventoryListItem",
    "UIPopup_GachaCharList.Btn_Checkbox",
    "UICharacterCollection",
  ]);
  assert.equal(h.host.querySelector(".import-detail").textContent, "");
  await h.analyze();
  await h.page.openOptions();
  await h.page.settled();
  assert.equal(h.dialog.querySelector("select"), null, "options use the game's radio widgets");
  for (const { tree } of h.rendered.filter(({ tree }) => !tree.name.startsWith("Option_")))
    for (const n of treeNodes(tree))
      for (const w of n.widgets) {
        if ("w_" in w) assert.equal(w.prefabMarker, true, `invented widget: ${n.name}`);
      }
  assert.deepEqual(h.layouts, h.layoutSnapshot, "runtime cached prefabs are never mutated");
  assert.equal(h.host.querySelector("img"), null, "pictures bind to prefab UITexture widgets");
  assert.equal(h.host.querySelector(".import-preview-image").dataset.path, "EquipPos/Texture");
  assert.equal(h.row("a").querySelector(".import-thumb").dataset.path, "List_01/BG_Icon/Icon_Arona");
  for (const file of IMPORT_PAGE_MODULES) {
    const source = readFileSync(new URL(`../../src/bmpt/web/js/mods/${file}`, import.meta.url), "utf8");
    assert.doesNotMatch(source, /ui\.(sprite|node)\(|import\.choose|\b[Kk]ey[Hh]int/, file);
  }
  const css = readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8");
  const rules = css.slice(
    css.indexOf("/* Batch Import:"),
    css.indexOf("/* Batch Import:") + css.slice(css.indexOf("/* Batch Import:")).indexOf("\n/*", 3),
  );
  assert.doesNotMatch(rules, /border-radius|box-shadow|#[0-9a-f]{3,8}|linear-gradient|drop-shadow/i);
});

// the kind (Portrait, Memorial Lobby, 3D) is on the name's line: right aligned on the divider's end, its box
// centred on the name's
const boxCentreY = (node) => {
  const w = node.widgets.find((w) => "text" in w);
  return node.pos[1] + ([-1, 0, 1][Math.floor((w.pivot ?? 4) / 3)] * w.h_) / 2;
};
function kindOnTitle(tree) {
  const from = find(tree, "Label_From");
  assert.equal(from.pos[0], 926);
  assert.equal(from.widgets[0].pivot, 5);
  assert.ok(Math.abs(boxCentreY(from) - boxCentreY(find(tree, "Label_System"))) <= 1e-9, "centred on the name");
}

test("mail row columns and native checkbox/selection widgets stay aligned for every state", async () => {
  const h = await fixture();
  await h.analyze();
  const cards = h.rendered.filter(({ tree }) => ["List_01", "List_02"].includes(tree.name));
  assert.equal(cards.length, 5);
  for (const { tree } of cards) {
    assert.equal(find(tree, "Label_Locale_Received").pos[1], 20);
    kindOnTitle(tree);
    assert.ok(find(tree, "TimeLimit").pos[1] <= 20);
    assert.ok(find(tree, "Label_System").widgets[0].prefabMarker);
    assert.equal(find(tree, "Btn_Receive"), undefined, "row actions are selection, not a decorative receive button");
  }
  const tones = cards.map(({ tree }) => find(tree, "TimeLimit/Bg").widgets[0].color);
  assert.equal(new Set(tones).size, 5, "status tones come from distinct game widgets");
  for (const id of ["a", "b", "c", "d", "e"]) {
    assert.ok(h.row(id).querySelector(".import-check-art"));
    assert.equal(h.row(id).querySelector(".import-selection").hidden, id !== "a");
  }
  h.page.importState.select("e");
  await h.page.settled();
  assert.equal(h.row("a").querySelector(".import-selection").hidden, true);
  assert.equal(h.row("e").querySelector(".import-selection").hidden, false);
  assert.equal(h.row("e").querySelector("input").checked, false);
});

test("state filter cancellation preserves the list and advanced radio controls save the exact option values", async () => {
  const h = await fixture();
  await h.analyze();
  await h.action("filter").click();
  await flush();
  await walk(h.dialog)
    .find((e) => e.dataset.value === "blocked")
    .click();
  await h.action("cancel", h.dialog).click();
  assert.ok(h.row("a"));
  assert.ok(h.row("e"));
  await h.page.openOptions();
  for (const value of ["path_id", "off", "lz4"])
    await walk(h.dialog)
      .find((e) => e.dataset.value === value)
      .click();
  await h.action("ok", h.dialog).click();
  assert.deepEqual(h.calls.find((c) => c.method === "import.setOptions").params, {
    ...options,
    matchStrategy: "path_id",
    crcCorrection: "off",
    compression: "lz4",
  });
});

test("a late button render cannot replace a newer count or enabled state", async () => {
  const h = await fixture();
  const hold = h.holdRender((tree) => treeNodes(tree).some((n) => n.widgets.some((w) => w.text === "Import (1)")));
  const adding = h.page.drop(entry("a").paths);
  await flush();
  h.analyses[0].resolve({ entries: [entry("a")], skipped: 0 });
  await adding;
  await flush();
  h.page.importState.toggle("a", false);
  await flush();
  hold.resolve();
  await h.page.settled();
  assert.equal(h.action("start").disabled, true);
  assert.equal(h.action("start").getAttribute("aria-label"), "Import (0)");
  assert.equal(h.action("start").textContent, "Import (0)");
});

test("resized real button patterns are clipped to the inclined body at every page scale and flip", async () => {
  const layouts = makeImportLayouts(),
    art = importArtwork({ find, fitText: (text, fs) => ({ text, fs }) }, layouts);
  for (const primary of [false, true])
    for (const width of [180, 230, 330])
      for (const scale of [0.34, 0.4, 0.5, 0.6])
        for (const flip of [0, 3]) {
          const tree = art.button("A long action caption", width / scale, primary);
          for (const n of treeNodes(tree)) for (const w of n.widgets) if (/_Pt$/.test(w.sprite || "")) w.flip = flip;
          const view = await renderImportTree(tree, new El(), { scale, origin: [width / 2, 50] });
          clipButtonPatterns(view);
          for (const [path, entry] of view.nodes) {
            const w = entry.node.widgets.find((w) => /_Pt$/.test(w.sprite || ""));
            if (!w) continue;
            const parent = view.nodes.get(path.slice(0, path.lastIndexOf("/")));
            const bg = parent.node.widgets.find((w) => w.sprite === "Common_Btn_BG");
            const rect = (e) => ["left", "top", "width", "height"].map((k) => parseFloat(e.style[k]));
            const [bl, bt, bw, bh] = rect(parent.els[0]),
              [pl, pt, pw, ph] = rect(entry.els[0]);
            assert.ok(entry.els[0].style.clipPath.startsWith("polygon("));
            const points = entry.els[0].style.clipPath.match(/-?[\d.]+(?=px)/g).map(Number);
            assert.equal(points.length, 8);
            assert.ok(points.every(Number.isFinite));
            for (let i = 0; i < points.length; i += 2) {
              const x = pl + pw / 2 + (points[i] - pw / 2) * (flip === 3 ? -1 : 1);
              const y = pt + ph / 2 + (points[i + 1] - ph / 2) * (flip === 3 ? -1 : 1);
              const left = bl + Math.tan((bg.incline * Math.PI) / 180) * (bh / 2 - (y - bt));
              assert.ok(y >= bt - 1e-6 && y <= bt + bh + 1e-6);
              assert.ok(x >= left - 1e-6 && x <= left + bw + 1e-6, "pattern escapes the prefab body");
            }
          }
        }
});

const { XS_BUTTON } = await import("../../src/bmpt/web/js/ui/ui-tokens.js");
// the list's tools: the Items prefab's 162-high bodies at the page's tool scale, which went down with the small button
const TOOL_SCALE = (0.34 * CONTROL.buttonXS.h) / CONTROL.buttonS.h;
const { BUTTON_BODY_H } = await import("../../src/bmpt/web/js/mods/import-layout.js");
const drawn = (h, element) => h.rendered.findLast((item) => item.host === element.art);
const rectOf = (element) => ["left", "top", "width", "height"].map((key) => parseFloat(element.style[key]));
const closeTo = (actual, expected) => assert.ok(Math.abs(actual - expected) < 0.02, `${actual} != ${expected}`);

test("analysis holds the page through generated stills and never flashes catalog thumbnails", async () => {
  const h = await fixture({ licensed: true }),
    gate = h.holdThumbs();
  const adding = h.page.drop(["/fixtures/a.bundle"]);
  await flush();
  assert.ok(h.holds.some((hold) => hold.active && hold.opts.all));
  h.analyses.at(-1).resolve({ entries: [entry("a")], skipped: 0 });
  await adding;
  await flush();
  assert.equal(h.phase(), "idle");
  assert.ok(
    h.holds.some((hold) => hold.active),
    "the hold continues after analysis until generated stills settle",
  );
  assert.equal(h.row("a"), undefined, "the newly analyzed list is staged until its visible stills are ready");
  const image = h.rendered.findLast(({ tree }) => tree.name === "List_01").host.querySelector(".import-thumb");
  assert.ok(!image.style.backgroundImage);
  assert.equal(image.dataset.source, undefined);
  const textures = h.rendered.filter(({ opts }) => opts.textures?.Icon_Arona || opts.textures?.Texture);
  for (const { opts } of textures) for (const source of Object.values(opts.textures)) assert.equal(await source, null);
  gate.resolve("blob:generated-still");
  await h.page.settled();
  await flush();
  assert.equal(image.dataset.source, "blob:generated-still");
  assert.equal(image.firstElementChild.style.backgroundSize, "cover");
  assert.ok(image.style.clipPath.startsWith("polygon(") && image.style.clipPath.split(",").length > 4);
  for (const preview of h.host.querySelectorAll(".import-preview-image"))
    assert.equal(preview.style.backgroundPosition, "center top");
  assert.ok(!h.holds.some((hold) => hold.active));
});

test("a large analyzed folder prepares only visible thumbnails before committing its list", async () => {
  const h = await fixture({ licensed: true }),
    gates = new Map();
  h.thumbnailFor((base, frame) => {
    const key = `${base}|${frame}`;
    if (!gates.has(key)) gates.set(key, deferred());
    return gates.get(key).promise;
  });
  const entries = Array.from({ length: 12 }, (_, i) => entry(`folder_${i}`));
  const adding = h.page.drop(entries.flatMap((item) => item.paths));
  await flush();
  h.analyses.at(-1).resolve({ entries, skipped: 0 });
  await adding;
  await flush();
  const cards = h.thumbs.filter(([, frame]) => frame === "card");
  assert.ok(cards.length > 0 && cards.length <= 3, "offscreen rows do not occupy the GPU capture queue");
  assert.equal(
    walk(h.host).filter((node) => node.dataset.entry).length,
    0,
    "the list stays staged while a visible picture is unfinished",
  );
  for (const [key, gate] of gates) gate.resolve(`blob:${key}`);
  await h.page.settled();
  await flush();
  assert.equal(walk(h.host).filter((node) => node.dataset.entry).length, 12);
  assert.equal(
    h.holds.some((hold) => hold.active),
    false,
    "unrequested offscreen pictures do not extend the initial hold",
  );
  const list = h.host.querySelector(".import-list");
  const totalHeight = list.children.reduce((sum, row) => sum + (parseFloat(row.style.height) || ROW_HEIGHT), 0);
  list.scrollTop = totalHeight - parseFloat(list.style.height);
  const scrolling = list.dispatch("scroll");
  await flush();
  assert.ok(
    h.thumbs.filter(([, frame]) => frame === "card").length > cards.length,
    "scrolling schedules the newly visible rows",
  );
  assert.ok(
    h.thumbs.filter(([, frame]) => frame === "card").length < entries.length,
    "rows between the two viewports remain lazy",
  );
  for (const [key, gate] of gates) gate.resolve(`blob:${key}`);
  await scrolling;
  await h.page.settled();
});

test("filtering from the bottom prepares the clamped viewport before replacing a shorter list", async () => {
  const h = await fixture({ licensed: true });
  const entries = Array.from({ length: 12 }, (_, i) => entry(`range_${i}`));
  await h.analyze(entries);
  const list = h.host.querySelector(".import-list");
  list.scrollTop =
    list.children.reduce((sum, row) => sum + parseFloat(row.style.height), 0) - parseFloat(list.style.height);
  await list.dispatch("scroll");
  await h.page.settled();
  assert.ok(list.scrollTop > 0);
  assert.equal(
    h.thumbs.some(([base, frame]) => base.includes("/source-range_5/") && frame === "card"),
    false,
  );
  const gate = deferred();
  h.thumbnailFor((base, frame) => (base.includes("/source-range_5/") && frame === "card" ? gate.promise : null));
  await h.action("searchToggle").click();
  const search = h.host.querySelector(".import-search");
  search.value = "range_5";
  await search.dispatch("input");
  await flush();
  assert.equal(list.children.length, 12, "the old list remains until the actual post-filter viewport is ready");
  assert.ok(h.thumbs.some(([base, frame]) => base.includes("/source-range_5/") && frame === "card"));
  gate.resolve("blob:filtered-middle");
  await h.page.settled();
  assert.equal(list.children.length, 1);
  assert.equal(list.scrollTop, 0);
  assert.equal(h.row("range_5").querySelector(".import-thumb").dataset.source, "blob:filtered-middle");
});

test("visible thumbnail decoding belongs to the list reveal barrier", async () => {
  const h = await fixture({ licensed: true }),
    decode = h.holdDecode((element) => element.classList.contains("import-thumb"));
  const adding = h.page.drop(entry("a").paths);
  await flush();
  h.analyses.at(-1).resolve({ entries: [entry("a")], skipped: 0 });
  await adding;
  await flush();
  assert.equal(h.row("a"), undefined, "a generated blob is insufficient until its displayed image decodes");
  assert.ok(h.holds.some((hold) => hold.active));
  decode.resolve();
  await h.page.settled();
  await flush();
  assert.ok(h.row("a").querySelector(".import-thumb").dataset.source);
  assert.equal(
    h.holds.some((hold) => hold.active),
    false,
  );
});

test("a settled preview failure reveals its fallback and releases the visible-image barrier", async () => {
  const h = await fixture({ licensed: true });
  h.thumbnailFor(() => Promise.reject(new Error("Unsupported preview")));
  await h.analyze([entry("a")]);
  assert.ok(h.row("a"));
  assert.equal(h.row("a").querySelector(".import-thumb").dataset.source, undefined);
  assert.equal(
    h.holds.some((hold) => hold.active),
    false,
  );
});

test("successful import and its result popup reuse prepared input thumbnails without new captures", async () => {
  const h = await fixture({ licensed: true });
  await h.analyze([entry("a"), entry("b", "convert", "memorialLobby")]);
  const prepared = h.thumbs.length;
  await h.action("start").click();
  await flush();
  await h.page.settled();
  assert.equal(h.thumbs.length, prepared, "running-state labels do not change a picture's identity");
  h.runs[0].resolve({
    results: [
      { id: "a", outcome: "imported", libraryId: "added-a" },
      { id: "b", outcome: "imported", libraryId: "converted-b" },
    ],
  });
  await flush();
  await h.page.settled();
  await h.page.results();
  await h.page.settled();
  assert.equal(h.thumbs.length, prepared, "completion and result rows reuse the immutable analyzed input source");
  assert.ok(
    h.thumbs.every(([base]) => !base.includes("/mod/")),
    "no unverified transfer to converted output artwork",
  );
});

for (const kind of ["portrait", "chibi"])
  test(`an applied ${kind} refreshes only the current-game comparison once`, async () => {
    const h = await fixture({ licensed: true });
    await h.analyze([entry("a", "ready", kind)]);
    const calls = () => (kind === "chibi" ? h.chibiThumbs : h.thumbs);
    const live = (args) => (kind === "chibi" ? args[1] === "live" : args[0].includes("/spine/portrait/"));
    const currentBefore = calls().filter(live),
      incomingBefore = calls().filter((args) => !live(args)).length;
    await h.action("start").click();
    await flush();
    h.runs[0].resolve({
      results: [{ id: "a", outcome: "imported", libraryId: "applied-a", configured: true, applied: true }],
    });
    await flush();
    await h.page.settled();
    assert.equal(
      calls().filter(live).length,
      currentBefore.length + 1,
      "the current game may now contain different files",
    );
    assert.equal(
      calls().filter((args) => !live(args)).length,
      incomingBefore,
      "the analyzed input image stays reusable",
    );
    if (kind === "chibi") assert.notEqual(calls().filter(live).at(-1)[2].version, currentBefore[0][2].version);
    h.page.importState.select("a");
    h.page.relabel();
    await h.page.settled();
    assert.equal(
      calls().filter(live).length,
      currentBefore.length + 1,
      "a result is invalidated once, not on every render",
    );
  });

for (const kind of ["portrait", "chibi"])
  test(`external invalidation refreshes only live ${kind} pictures and defers during analysis`, async () => {
    const h = await fixture({ licensed: true });
    await h.analyze([entry("a", "ready", kind)]);
    const calls = () => (kind === "chibi" ? h.chibiThumbs : h.thumbs);
    const live = (args) => (kind === "chibi" ? args[1] === "live" : args[0].includes("/spine/portrait/"));
    const before = calls().filter(live).length,
      incoming = calls().filter((args) => !live(args)).length;
    for (let i = 1; i <= 2; i++) {
      h.page.invalidate();
      await h.page.settled();
      assert.equal(calls().filter(live).length, before + i, "even an already invalid list rechecks the current game");
      assert.equal(
        calls().filter((args) => !live(args)).length,
        incoming,
        "an external game change does not invalidate immutable input artwork",
      );
    }
    const checking = h.page.importState.recheck();
    await flush();
    h.page.invalidate();
    await flush();
    assert.equal(
      calls().filter(live).length,
      before + 2,
      "analysis invalidation must not start a competing preview render",
    );
    h.analyses.at(-1).resolve({ entries: [entry("a", "ready", kind)], skipped: 0 });
    await checking;
    await h.page.settled();
    assert.equal(calls().filter(live).length, before + 3);
    assert.equal(calls().filter((args) => !live(args)).length, incoming);
    if (kind === "chibi")
      assert.equal(
        new Set(
          calls()
            .filter(live)
            .map((args) => args[2].version),
        ).size,
        before + 3,
      );
  });

test("external change events during import leave live invalidation to applied results", async () => {
  const h = await fixture({ licensed: true });
  await h.analyze([entry("a")]);
  const before = h.thumbs.length;
  await h.action("start").click();
  await flush();
  h.page.invalidate();
  await h.page.settled();
  assert.equal(h.thumbs.length, before);
  h.runs[0].resolve({
    results: [{ id: "a", outcome: "imported", libraryId: "deferred-a", configured: true, applied: false }],
  });
  await flush();
  await h.page.settled();
  assert.equal(h.thumbs.length, before, "a deferred configuration did not change game bytes");
});

test("a late obsolete row drawing cannot overwrite a newer staged status after adoption", async () => {
  const h = await fixture(),
    old = h.holdRender((tree) => tree.name === "List_01");
  const adding = h.page.drop(entry("a").paths);
  await flush();
  h.analyses[0].resolve({ entries: [entry("a")], skipped: 0 });
  await adding;
  await flush();
  const change = h.page.importState.setSource("a", "global", "windows");
  await flush();
  h.sources[0].resolve(entry("a", "blocked"));
  await change;
  await flush();
  const row = h.row("a");
  assert.ok(row, "the new row can adopt the original container while its old paint is delayed");
  const latest = row.art;
  assert.equal(drawn(h, row).tree.name, "List_02");
  old.resolve();
  await h.page.settled();
  assert.equal(row.art, latest, "old paint cannot remove the current status art");
  assert.equal(drawn(h, row).tree.name, "List_02");
});

test("leaving during thumbnail generation releases the hold and ignores late pictures", async () => {
  const h = await fixture({ licensed: true }),
    gate = h.holdThumbs();
  const adding = h.page.drop(["/fixtures/a.bundle"]);
  await flush();
  h.analyses.at(-1).resolve({ entries: [entry("a")], skipped: 0 });
  await adding;
  await flush();
  const image = h.rendered.findLast(({ tree }) => tree.name === "List_01").host.querySelector(".import-thumb");
  h.page.hide();
  await flush();
  assert.ok(!h.holds.some((hold) => hold.active));
  assert.equal(h.scopes.at(-1).cancelled, true);
  gate.resolve("blob:late-still");
  await h.page.settled();
  assert.equal(image.dataset.source, undefined);
});

for (const wideFrame of [false, true])
  test(`list and result text clears every thumbnail widget${wideFrame ? " with a wider inclined selection frame" : ""}`, async (t) => {
    const h = await fixture({ licensed: true });
    if (wideFrame)
      Object.assign(find(h.layouts.UINonEquipmentInventoryListItem, "Card/Normal/Cover_Select").widgets[0], {
        w_: 380,
        incline: 15,
      });
    const converting = {
      ...entry("a", "convert"),
      source: { server: "japan", platform: "android" },
      target: { server: "global", platform: "windows" },
    };
    await h.analyze([converting, entry("b", "update"), entry("c", "installed")]);
    const gapOf = (row) => {
      const image = row.querySelector(".import-thumb"),
        [x, y, , height] = rectOf(image);
      assert.ok((wideFrame || x >= 0) && y >= 0 && y + height <= parseFloat(row.style.height || "216"));
      assert.equal(image.style.overflow, "hidden");
      assert.ok(image.style.clipPath.startsWith("polygon(") && image.style.clipPath.split(",").length > 4);
      const slot = artworkBounds(h, row, (path) => /\/BG_Icon(?:\/|$)/.test(path));
      const selection = row.querySelector(".import-selection");
      if (selection)
        for (const box of artworkBounds(h, selection)) {
          slot.push([
            box[0] + parseFloat(selection.style.left),
            box[1],
            box[2] + parseFloat(selection.style.left),
            box[3],
          ]);
        }
      const right = Math.max(...slot.map((box) => box[2]));
      const text = artworkBounds(h, row, (path) =>
        /\/(Label_System|Label_Locale_Received|Platform|Label_Locale_Limit)$/.test(path),
      );
      const gap = Math.min(...text.map((box) => box[0])) - right;
      assert.ok(gap >= 28, `thumbnail-to-text gap: ${gap.toFixed(2)} stage px`);
      const { tree, opts } = drawn(h, row);
      assert.equal(find(tree, "BG").widgets[0].w_, 2208);
      assert.equal(find(tree, "Label_Locale_Received").pos[1], 20);
      assert.ok(find(tree, "TimeLimit").pos[1] <= 20);
      const [kind] = artworkBounds(h, row, (path) => /\/Label_From$/.test(path));
      assert.ok(
        kind && Math.abs(kind[2] - (opts.origin[0] + 926 * opts.scale)) < 0.01,
        "the kind ends on the divider's end",
      );
      if (selection) closeTo(parseFloat(row.querySelector(".import-check").style.left), 1192.32 - 66);
      return gap;
    };
    const listGap = Math.min(...["a", "b", "c"].map((id) => gapOf(h.row(id))));
    await h.action("start").click();
    await flush();
    h.runs[0].resolve({
      results: [converting, entry("b")].map((item) => ({
        id: item.id,
        outcome: "imported",
        libraryId: `lib-${item.id}`,
        applied: true,
      })),
    });
    await flush();
    await h.page.results();
    await h.page.settled();
    const resultGap = Math.min(
      ...walk(h.dialog)
        .filter((row) => row.dataset.result)
        .map(gapOf),
    );
    assert.ok(listGap >= 32 - 1e-8);
    assert.ok(resultGap >= 32 - 1e-8);
    t.diagnostic(`Minimum rendered gap: list ${listGap.toFixed(2)} px; results ${resultGap.toFixed(2)} px`);
  });

test("both preview tags align to the panel top and both image slots to its header bottom", async () => {
  const h = await fixture();
  await h.analyze([entry("a")]);
  const panel = h.host.querySelector(".import-panel"),
    preview = h.host.querySelector(".import-detail");
  for (const box of h.host.querySelectorAll(".import-preview")) {
    const tag = box.art.children.find((e) => e.dataset.path === "EquipPos/Text_Type/TypeBG");
    const image = box.querySelector(".import-preview-image");
    const circle = box.art.children.find((e) => e.dataset.path === "EquipPos/BGCilcle");
    closeTo(parseFloat(preview.style.top) + parseFloat(tag.style.top), parseFloat(panel.style.top));
    closeTo(parseFloat(preview.style.top) + parseFloat(image.style.top), parseFloat(panel.style.top) + 44);
    assert.equal(circle, undefined, "preview decorations are removed from both pictures");
  }
  assert.equal(h.host.querySelectorAll(".import-preview").length, 2);
});

test("buttons side by side share one caption size: the list's tools, and Advanced Options with Recheck", async () => {
  // a group fit that shrinks the longest caption: the shared size is the smallest any caption needs
  const asked = [];
  const ui = {
    find,
    fitText: (text, fs) => ({ text, fs }),
    fitGroup: (captions, max, min, widths, lines, opts) => {
      asked.push({ captions, max, min, widths, lines, opts });
      const fs = Math.min(max, ...captions.map((text, i) => Math.floor(widths[i] / String(text).length)));
      return captions.map((text) => ({ text, fs, lines: 1 }));
    },
  };
  const layouts = makeImportLayouts(),
    art = importArtwork(ui, layouts);
  const captions = ["Add Files", "Add Folder", "Select All", "Deselect All", "Remove", "Remove Imported", "Clear"];
  const widths = [174, 190, 126, 140, 150, 224, 156].map((width) => width / TOOL_SCALE);
  const size = art.buttonSize(captions, widths);
  // the prefab's own size (Btn_Receive) down to 70 %, each caption's room XS_BUTTON.fitInset less than its button,
  // inside the body less XS_BUTTON.boxInsetH
  const body = find(layouts.UIMailBoxContent, "List_01/Btn_Receive"),
    label = find(body, "Label_Locale").widgets.find((w) => "text" in w);
  assert.equal(asked[0].max, label.fontSize);
  assert.equal(asked[0].min, label.fontSize * 0.7);
  assert.deepEqual(
    asked[0].widths,
    widths.map((width) => width - XS_BUTTON.fitInset),
  );
  assert.equal(asked[0].lines, 2);
  assert.equal(asked[0].opts.maxH, body.widgets.find((w) => "sprite" in w).h_ - XS_BUTTON.boxInsetH);
  const sizes = widths.map((width, i) => {
    const tree = art.button(captions[i], width, false, true, size);
    const text = treeNodes(tree)
      .flatMap((n) => n.widgets)
      .find((w) => "text" in w && w.text === captions[i]);
    assert.ok(text, captions[i]);
    assert.ok(text.w_ >= width - XS_BUTTON.fitInset, "the label box is as wide as the room the caption was fitted to");
    assert.equal(text.h_, body.widgets.find((w) => "sprite" in w).h_ - XS_BUTTON.boxInsetH);
    return text.fontSize;
  });
  assert.equal(new Set(sizes).size, 1, `one size on every button: ${sizes}`);
  assert.equal(sizes[0], size);
  // without a shared size a button fits its own caption
  const alone = art.button("Remove Imported", widths[5]);
  assert.ok(
    treeNodes(alone)
      .flatMap((n) => n.widgets)
      .some((w) => "text" in w && w.text === "Remove Imported"),
  );
});

test("the page gives the list's tools one size and the row under the list another, Import included", async () => {
  const h = await fixture();
  await h.page.settled();
  const size = (action) => {
    const { tree } = drawn(h, h.action(action));
    return treeNodes(tree)
      .flatMap((n) => n.widgets)
      .find((w) => "text" in w && w.text).fontSize;
  };
  const tools = ["files", "folder", "all", "none", "remove", "removeImported", "clear"].map(size);
  assert.equal(new Set(tools).size, 1, `the seven tools: ${tools}`);
  assert.equal(size("options"), size("recheck"));
  assert.equal(size("start"), size("recheck"), "Import's caption is its neighbours' size, not the Items prefab's 72");
  // the shared size comes from the group fit (the stand-in takes 2 off the prefab's size), not from each caption alone
  assert.ok(tools[0] < 60 && size("options") < (XS_BUTTON.fs * BUTTON_BODY_H) / CONTROL.buttonXS.h);
});

inLocales(
  "footer: the row under the list is one row of buttonS controls SPACE.m apart, right-aligned to the list's tools",
  async () => {
    const h = await fixture();
    await h.page.settled();
    const [options, recheck, start] = ["options", "recheck", "start"].map((action) => rectOf(h.action(action)));
    for (const rect of [options, recheck, start]) {
      closeTo(rect[3], CONTROL.buttonXS.h * S);
      closeTo(rect[1] + rect[3] / 2, 902);
    }
    closeTo(start[2], XS_BUTTON.w * S);
    closeTo(recheck[2], XS_BUTTON.w * S);
    closeTo(start[0] - recheck[0] - recheck[2], SPACE.m * S);
    closeTo(recheck[0] - options[0] - options[2], SPACE.m * S);
    const clear = rectOf(h.action("clear")),
      panelLeft = 602;
    closeTo(start[0] + start[2], panelLeft + clear[0] + clear[2]);
    // the left column's name plate ends where the list does (its box 587 down, the plate's foot 107 into the box)
    await h.analyze([entry("a")]);
    await h.page.settled();
    closeTo(rectOf(h.host.querySelector(".import-name-banner"))[1], 587);
    closeTo(132 + 587 + 107, 826);
    // Import is the popups' gold, Mailbox's ReceiveAll
    assert.equal(
      treeNodes(drawn(h, h.action("start")).tree)
        .flatMap((n) => n.widgets)
        .find((w) => w.sprite === "Common_Btn_BG").color,
      "#f6e94b/1.00",
    );
    // every body is drawn at one scale and one height, gold or blue, enabled or not
    for (const action of ["options", "recheck", "start"]) {
      const { tree, opts } = drawn(h, h.action(action));
      closeTo(opts.scale, (XS_BUTTON.h * S) / BUTTON_BODY_H);
      const body = treeNodes(tree)
        .flatMap((n) => n.widgets)
        .find((w) => w.sprite === "Common_Btn_BG");
      assert.equal(body.h_, BUTTON_BODY_H, action);
    }
  },
);

inLocales(
  "footer: the list's tools fill the list's width in one row SPACE.m apart, level, a body high, SPACE.m under the list",
  async () => {
    const h = await fixture();
    await h.page.settled();
    const keys = ["files", "folder", "all", "none", "remove", "removeImported", "clear"],
      rects = keys.map((key) => rectOf(h.action(key)));
    const gap = SPACE.m * S,
      list = rectOf(h.host.querySelector(".import-list"));
    closeTo(rects[0][0], list[0]);
    closeTo(rects.at(-1)[0] + rects.at(-1)[2], list[0] + list[2]);
    for (const [i, rect] of rects.entries()) {
      closeTo(rect[1], list[1] + 506 + gap);
      closeTo(rect[3], BUTTON_BODY_H * TOOL_SCALE);
      if (i) closeTo(rect[0] - rects[i - 1][0] - rects[i - 1][2], gap);
    }
    // each tool keeps the share of the strip its caption was fitted to: widths 174 190 126 140 150 224 156 in the
    // same proportions
    const shares = [174, 190, 126, 140, 150, 224, 156],
      total = shares.reduce((sum, share) => sum + share, 0);
    shares.forEach((share, i) => closeTo(rects[i][2], (share / total) * (1220 - 6 * gap)));
    // the row under the list ends where the tools do, and its four slots (Fill All, Advanced Options, Recheck,
    // Import) are SPACE.m apart
    const row = ["options", "recheck", "start"].map((key) => rectOf(h.action(key))),
      fill = rectOf(h.action("fillAll"));
    closeTo(row[2][0] + row[2][2], 602 + list[0] + list[2]);
    closeTo(row[0][0] - fill[0] - fill[2], gap);
  },
);

inLocales("header: the merge toggle ends SPACE.l before the search button and shares its centre line", async () => {
  const h = await fixture();
  await h.page.settled();
  const toggle = rectOf(h.action("merge")),
    search = rectOf(h.action("searchToggle"));
  closeTo(search[0] - (toggle[0] + toggle[2]), SPACE.l * S);
  closeTo(toggle[1] + toggle[3] / 2, search[1] + search[3] / 2);
});

inLocales(
  "dialog: Advanced Options is the L frame with its content in a container padded SPACE.xl, the groups stacked SPACE.l apart",
  async () => {
    const h = await fixture();
    await h.page.openOptions();
    await h.page.settled();
    assert.equal(h.frames.at(-1)[1], POPUP_FRAME.L.w, "the frame is POPUP_FRAME.L wide");
    const inner = container({ w: POPUP_FRAME.L.w, h: DIALOG_H, padding: [0, SPACE.xl] }).inner,
      area = h.dialog.querySelector(".import-dialog-content");
    assert.equal(inner.w, POPUP_FRAME.L.w - 2 * SPACE.xl);
    const [left, , width] = rectOf(area);
    closeTo(left, 960 - (POPUP_FRAME.L.w / 2) * S + SPACE.xl * S);
    closeTo(width, inner.w * S);
    closeTo(left + width / 2, 960);
    // the stack: Settings' rows, OPTION_WIDTH wide, centred in the area less its 16 px for the scrollbar, SPACE.l
    // apart, with the hint and the error line after them
    const body = h.dialog.querySelector(".import-options"),
      parts = body.children;
    assert.equal(parts.length, 11 + 2);
    closeTo(parseFloat(body.style.width), width - 32);
    parts.forEach((part, i) => {
      const [x, y, w, height] = rectOf(part);
      closeTo(w, OPTION_WIDTH * S);
      closeTo(x, (width - 32 - OPTION_WIDTH * S) / 2);
      if (i) {
        const [, previousY, , previousH] = rectOf(parts[i - 1]);
        closeTo(y - previousY - previousH, SPACE.l * S);
      } else closeTo(y, 0);
      if (i === parts.length - 1) closeTo(parseFloat(body.style.height), y + height);
    });
    // the groups keep Settings' row heights
    const groups = walk(h.dialog).filter((element) => element.dataset.option);
    assert.equal(groups.length, 11);
    await h.action("close", h.dialog).click();
    // Import State keeps the frame it had
    await h.action("filter").click();
    await flush();
    await h.page.settled();
    assert.equal(h.frames.at(-1)[1], 1800);
    assert.equal(h.frames.at(-1)[2], DIALOG_H);
    await h.action("close", h.dialog).click();
  },
);

test("every page action swaps its whole disabled prefab, including both dotted patterns, through the job lifecycle", async () => {
  const h = await fixture();
  const actions = ["files", "folder", "options", "clear", "remove", "all", "none", "recheck", "start"];
  const check = async () => {
    await h.page.settled();
    for (const action of actions) {
      const button = h.action(action),
        { tree } = drawn(h, button);
      const patterns = treeNodes(tree).flatMap((n) => n.widgets.filter((w) => /_Pt$/.test(w.sprite || "")));
      assert.ok(patterns.length);
      const kind = button.disabled ? "B_C" : action === "start" ? "Y_S" : "B_S";
      assert.ok(
        patterns.every((w) => w.sprite === `Common_Btn_Normal_${kind}_Pt`),
        action,
      );
      if (button.disabled) {
        assert.equal(patterns.length, 2, "the entire Mailbox disabled state is retained");
        assert.equal(patterns[1].color, "#ffffff/0.80");
        assert.equal(patterns[1].flip, 3);
      }
      for (const n of treeNodes(tree)) assert.ok(n.scale.every((scale) => scale > 0));
    }
  };
  await check();
  const pending = h.page.drop(entry("a").paths);
  await flush();
  await check();
  h.analyses[0].resolve({ entries: [entry("a")], skipped: 0 });
  await pending;
  await check();
  const graphic = h.row("a").querySelector(".import-check-art");
  assert.equal(find(drawn(h, graphic).tree, "CheckBoxIcon").active, true);
  h.answers.push({ button: "ok" });
  await h.action("start").click();
  await flush();
  await check();
  assert.equal(find(drawn(h, graphic).tree, "CheckBoxIcon").active, false);
  assert.equal(find(drawn(h, graphic).tree, "CheckBoxIcon_Disable").active, true);
  h.runs[0].resolve({ results: [{ id: "a", outcome: "imported", libraryId: "lib-a", applied: false }] });
  await flush();
  await check();
  assert.equal(h.action("start").disabled, false, "View Results uses the enabled primary state");
  assert.equal(h.action("all").disabled, true);
});

test("advanced boolean, choice, resource and input rows share Settings' body, title, dotted line and spacing", async () => {
  const h = await fixture();
  await h.page.openOptions();
  await h.page.settled();
  const groups = walk(h.dialog).filter((element) => element.dataset.option);
  assert.equal(groups.length, 11);
  for (const group of groups) {
    const { tree, opts } = drawn(h, group),
      key = group.dataset.option;
    const height = parseFloat(group.style.height) / S;
    // a popup's cards, one size under the Settings page's (POPUP_TYPE.card)
    const base = rowBase(`Option_${key}`, 0, height, find(tree, "Title").widgets[0].text, POPUP_TYPE.card);
    assert.deepEqual(tree.widgets, base.widgets);
    assert.deepEqual(find(tree, "Title"), find(base, "Title"));
    assert.deepEqual(find(tree, "DotLine"), find(base, "DotLine"));
    assert.equal(opts.scale, S);
    closeTo(parseFloat(group.style.width), OPTION_WIDTH * S);
  }
  assert.deepEqual(
    groups.slice(0, 2).map((group) => group.dataset.option),
    ["previewAfterImport", "enableAfterImport"],
  );
  const enable = groups.find((group) => group.dataset.option === "createBackup");
  assert.equal(enable.querySelector("input"), null, "boolean options show labelled On/Off choices");
  const off = walk(enable).find((element) => element.dataset.value === "false");
  await off.click();
  await h.page.settled();
  assert.equal(off.getAttribute("aria-checked"), "true");
  assert.equal(
    walk(enable)
      .find((element) => element.dataset.value === "true")
      .getAttribute("aria-checked"),
    "false",
  );
  const expected = radioRow(
    "Option_createBackup",
    0,
    "Create Backup",
    [
      [true, "On"],
      [false, "Off"],
    ],
    false,
    () => {},
    { type: POPUP_TYPE.card },
  ).tree;
  assert.deepEqual(drawn(h, enable).tree, expected);
  await h.action("ok", h.dialog).click();
  assert.equal(h.calls.find((call) => call.method === "import.setOptions").params.createBackup, false);
});

test("search and editable option fields cover the real sprite, keep text inside its frame, and put clear above the art", async () => {
  const h = await fixture();
  await h.action("searchToggle").click();
  await h.page.openOptions();
  await h.page.settled();
  for (const wrap of [
    ...h.host.querySelectorAll(".import-input-wrap"),
    ...h.dialog.querySelectorAll(".import-input-wrap"),
  ]) {
    const { tree, opts } = drawn(h, wrap),
      input = wrap.querySelector("input");
    const body = tree.widgets.find((w) => "sprite" in w),
      line = find(tree, "BG_Line").widgets.find((w) => "sprite" in w);
    closeTo(body.w_ * opts.scale, parseFloat(wrap.style.width));
    closeTo(line.w_, body.w_);
    closeTo(line.h_, body.h_);
    const [x, y, w, height] = rectOf(input);
    assert.ok(x >= 0 && x + w <= parseFloat(wrap.style.width));
    assert.ok(y >= 0 && y + height <= 112 * S);
    closeTo(y + height / 2, 56 * S);
    assert.equal(find(tree, "InputField/Label_Search").widgets[0].text, "");
    assert.equal(find(tree, "InputField/Label_Locale_Input").widgets[0].text, "");
    if (input.classList.contains("import-search")) {
      const clear = wrap.querySelector(".import-search-clear"),
        [cx, cy, cw, ch] = rectOf(clear);
      assert.ok(cx >= x + w && cx + cw <= parseFloat(wrap.style.width));
      closeTo(cy + ch / 2, 56 * S);
      assert.equal(cw, 110 * S);
      assert.equal(input.type, "text", "the student list's native input avoids a second browser search cancel icon");
    } else {
      assert.equal(find(tree, "Icon_Search").active, false);
      assert.equal(find(tree, "Btn_Close").active, false);
      closeTo(w, (body.w_ - 60) * S);
    }
  }
  await h.action("cancel", h.dialog).click();
  await h.analyze();
  const input = h.host.querySelector(".import-search");
  input.value = "b_home";
  await input.dispatch("input");
  await h.page.settled();
  assert.equal(h.row("a"), undefined);
  await h.host.querySelector(".import-search-clear").click();
  await h.page.settled();
  assert.ok(h.row("a"));
  assert.equal(document.activeElement, input);
  await input.dispatch("keydown", { key: "Enter", isComposing: true });
  assert.equal(document.activeElement, input);
  await input.dispatch("keydown", { key: "Enter" });
  assert.equal(document.activeElement, body);
});

test("the Items header retains its own control sizes, transforms and states with hit areas over its widgets", async () => {
  const h = await fixture(),
    source = find(h.layouts.UINonEquipmentInventory, "Inventory_ListControl/RightCanvas/ListBG/BG_Top_Widget");
  const header = h.host.querySelector(".import-header");
  const assertTools = () => {
    const { tree, opts } = drawn(h, header);
    assert.equal(opts.scale, S);
    assert.deepEqual(tree.pos, [1272 / S - 692, 440 - 901]);
    const expanded = h.action("searchToggle").getAttribute("aria-expanded") === "true";
    for (const [key, path] of [
      ["filter", "SortBtn/Btn_Normal"],
      ["order", "OrderBtn/Btn_Normal"],
      ["searchToggle", `SearchBtn/${expanded ? "Btn_Pressed" : "Btn_Normal"}`],
    ]) {
      const n = find(tree, path),
        original = find(source, path),
        parent = path.split("/")[0];
      assert.deepEqual(n.widgets, original.widgets, `${key}: actual Items sprite`);
      assert.deepEqual(n.pos, original.pos);
      assert.deepEqual(find(tree, parent).pos, find(source, parent).pos);
      assert.deepEqual(find(tree, parent).scale, find(source, parent).scale);
      const graphic = header.art.children.find((e) => e.dataset.path === `BG_Top_Widget/${path}`);
      rectOf(h.action(key)).forEach((v, i) => closeTo(v, rectOf(graphic)[i]));
    }
    const ascending = h.action("order").getAttribute("aria-label") === "Ascending";
    assert.equal(find(tree, "OrderBtn/Btn_Normal/Icon_Up").active, ascending);
    assert.equal(find(tree, "OrderBtn/Btn_Normal/Icon_down").active, !ascending);
    const filtered = h.action("filter").getAttribute("aria-label").startsWith("Cannot Import");
    assert.equal(find(tree, "SortBtn/Btn_Normal/FilterMarker_On").active, filtered);
    assert.equal(find(tree, "SortBtn/Btn_Normal/FilterMarker_Off").active, !filtered);
    assert.ok(
      !find(tree, "SortBtn/Btn_Normal/Type_2/Text").widgets[0].ellipsis,
      "the state caption wraps instead of ending in an ellipsis",
    );
  };
  assertTools();
  await h.analyze();
  await h.action("order").click();
  await h.page.settled();
  assertTools();
  await h.action("filter").click();
  await flush();
  await walk(h.dialog)
    .find((e) => e.dataset.value === "blocked")
    .click();
  await h.action("ok", h.dialog).click();
  await h.page.settled();
  assertTools();
  const search = h.host.querySelector(".import-search"),
    wrap = h.host.querySelector(".import-input-wrap"),
    list = h.host.querySelector(".import-list");
  assert.equal(wrap.hidden, true);
  closeTo(parseFloat(list.style.top), 110);
  await h.action("searchToggle").click();
  await h.page.settled();
  assertTools();
  assert.equal(wrap.hidden, false);
  assert.equal(document.activeElement, search);
  closeTo(parseFloat(list.style.top), 202);
  search.value = "JP e";
  await search.dispatch("compositionend");
  assert.ok(h.row("e"));
  await h.action("searchToggle").click();
  await h.page.settled();
  assertTools();
  assert.equal(wrap.hidden, true);
  closeTo(parseFloat(list.style.top), 110);
  assert.equal(search.value, "JP e");
  assert.deepEqual(h.layouts, h.layoutSnapshot);
});

// Include each inclined sprite's overhang: the button rectangles alone do not show it.
function artworkBounds(h, element, predicate = () => true) {
  const { tree } = drawn(h, element);
  return element.art.children
    .filter((e) => predicate(e.dataset.path))
    .map((e) => {
      const path = e.dataset.path.split("/").slice(1).join("/"),
        n = path ? find(tree, path) : tree;
      const w = n.widgets.find((w) => "sprite" in w || "text" in w || "texture" in w);
      const [x, y, width, height] = rectOf(e),
        skew = Math.abs((Math.tan(((w.incline || 0) * Math.PI) / 180) * height) / 2);
      return [x - skew, y, x + width + skew, y + height];
    });
}

test("empty, full, filtered and long Thai toolbars fit the header, with search clear of the list", async () => {
  const english = flatten(
    JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8")),
  );
  const thai = flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/th-TH.json", import.meta.url), "utf8")));
  try {
    for (const strings of [
      english,
      thai,
      {
        ...thai,
        "webui.import.list": thai["webui.import.list"].repeat(12),
        "webui.import.filterCount": thai["webui.import.filterCount"].repeat(12),
      },
    ]) {
      setStrings(strings === english ? "en-US" : "th-TH", strings);
      const h = await fixture();
      const check = async () => {
        await h.page.settled();
        const header = h.host.querySelector(".import-header"),
          panel = h.host.querySelector(".import-panel");
        const [, , width] = rectOf(panel),
          headerBottom = parseFloat(header.style.height);
        for (const [l, t, r, b] of artworkBounds(h, header)) {
          assert.ok(l >= 0 && r <= width, `header x: ${l}..${r} outside 0..${width}`);
          assert.ok(t >= 0 && b <= headerBottom, `header y: ${t}..${b} outside 0..${headerBottom}`);
        }
        const title = artworkBounds(h, header, (p) => p.endsWith("Label_Locale_Title"))[0];
        const controls = artworkBounds(h, header, (p) => !p.endsWith("Label_Locale_Title"));
        assert.ok(title[2] < Math.min(...controls.map((r) => r[0])), "title stays left of the tools");
        const list = h.host.querySelector(".import-list");
        const [_lx, ly, _lw, lh] = rectOf(list);
        assert.ok(ly > headerBottom);
        assert.ok(ly + lh < parseFloat(h.action("files").style.top));
        const wrap = h.host.querySelector(".import-input-wrap");
        if (!wrap.hidden) {
          const [sx, sy, sw, sh] = rectOf(wrap);
          assert.ok(sx >= 0 && sx + sw <= width);
          assert.ok(sy > headerBottom && sy + sh < ly);
        }
        for (const n of [find(drawn(h, header).tree, "Label_Locale_Title")]) {
          const label = n.widgets.find((w) => "text" in w);
          assert.equal(label.ellipsis, true);
          assert.ok(!label.text.includes("\n"));
        }
        assert.ok(!find(drawn(h, header).tree, "SortBtn/Btn_Normal/Type_2/Text").widgets[0].ellipsis);
      };
      await check();
      await h.action("searchToggle").click();
      await check();
      await h.analyze(Array.from({ length: 150 }, (_, i) => entry(`mod-${i}`, i % 2 ? "blocked" : "ready")));
      await check();
      await h.action("order").click();
      await check();
      await h.action("filter").click();
      await flush();
      await walk(h.dialog)
        .find((e) => e.dataset.value === "blocked")
        .click();
      await h.action("ok", h.dialog).click();
      await check();
      const search = h.host.querySelector(".import-search");
      search.value = "missing";
      await search.dispatch("input");
      await h.page.settled();
      assert.equal(h.host.querySelectorAll(".import-row").length, 0);
      await check();
      await h.host.querySelector(".import-search-clear").click();
      await check();
      await h.action("searchToggle").click();
      await check();
    }
  } finally {
    setStrings("en-US", english);
  }
});

test("footer artwork clears the whole bottom nav and the list and dialog contents leave room for their buttons", async () => {
  const h = await fixture();
  const navTop = 1080 - 104;
  for (const action of ["options", "recheck", "start"]) {
    const button = h.action(action),
      top = parseFloat(button.style.top),
      height = parseFloat(button.style.height);
    assert.ok(top + height <= navTop - 24 + 0.01);
    for (const child of button.art.children) {
      if (child.style.clipPath) continue; // The inclined body's clipping bounds its decorative patterns.
      const [, y, , h] = rectOf(child);
      assert.ok(top + y + h <= navTop - 24 + 0.1);
    }
  }
  const panel = h.host.querySelector(".import-panel"),
    list = h.host.querySelector(".import-list");
  assert.ok(parseFloat(panel.style.top) + parseFloat(panel.style.height) < parseFloat(h.action("start").style.top));
  assert.ok(parseFloat(list.style.top) + parseFloat(list.style.height) < parseFloat(h.action("all").style.top));
  const css = readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8");
  assert.match(css, /\.import-search-clear\s*\{\s*z-index:\s*40/);
  const rule = css.match(/\.import-dialog-content\s*\{([^}]+)\}/)[1];
  const top = Number(rule.match(/top:\s*(\d+)px/)[1]),
    height = Number(rule.match(/height:\s*(\d+)px/)[1]);
  // the dialog's XS footer: its bodies' tops POPUP_FOOTER.bottom + the body's height above the frame's bottom edge;
  // the area ends about SPACE.xl (26 px) above them, and its frame's top keeps the title's band over it
  const frameTop = 540 - (POPUP_FRAME.frameY + DIALOG_H / 2) * S,
    frameBottom = 540 - (POPUP_FRAME.frameY - DIALOG_H / 2) * S;
  const popupButtonTop = frameBottom - (POPUP_FOOTER.bottom + POPUP_FOOTER.control.h) * S;
  assert.ok(top + height <= popupButtonTop - SPACE.xl * S + 1, `${top + height} ${popupButtonTop}`);
  assert.ok(top + height >= popupButtonTop - SPACE.xl * S - 4, "no more padding than SPACE.xl over the footer");
  assert.ok(top - frameTop >= 83 && top - frameTop <= 84, "the area keeps its place under the title's band");
});

test("all six locales retain option labels, On/Off choices and the same saved values", async () => {
  const load = (locale) =>
    flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8")));
  try {
    for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"]) {
      const strings = load(locale);
      setStrings(locale, strings);
      const h = await fixture();
      await h.page.openOptions();
      await h.page.settled();
      for (const group of walk(h.dialog).filter((element) => element.dataset.option)) {
        const own = {
          previewAfterImport: "webui.import.selectPreview",
          enableAfterImport: "webui.import.applyGame",
          createBackup: "webui.import.options.backup",
          matchStrategy: "webui.import.options.strategy",
          crcCorrection: "webui.import.options.crc",
          assetTypes: "webui.import.options.types",
          threads: "webui.import.options.workers",
          outputFolder: "webui.import.options.output",
        };
        const key = group.dataset.option,
          title = strings[own[key] || `webui.import.options.${key}`];
        assert.ok(title, `${locale}: ${key}`);
        assert.ok(group.textContent.includes(title), `${locale}: visible ${key}`);
        if (["extraBytes", "threads", "outputFolder"].includes(key))
          assert.equal(group.querySelector("input").getAttribute("aria-label"), title);
        if (["createBackup", "skipUnchanged", "previewAfterImport", "enableAfterImport"].includes(key)) {
          assert.equal(group.getAttribute("aria-label"), title);
          const controls = group.querySelectorAll("button");
          assert.deepEqual(
            controls.map((control) => control.getAttribute("aria-label")),
            [strings["webui.settings.post.on"], strings["webui.settings.post.off"]],
          );
        }
      }
      await h.action("ok", h.dialog).click();
      assert.deepEqual(h.calls.find((call) => call.method === "import.setOptions").params, options);
    }
  } finally {
    setStrings("en-US", load("en-US"));
  }
});

test("advanced popup stays hidden until its body images finish, with native fields aligned during preparation", async () => {
  const h = await fixture(),
    hold = h.holdImages((tree) => tree.name === "SearchNameArea");
  const opening = h.page.openOptions();
  try {
    await flush();
    const layer = h.dialog.children[0];
    assert.equal(layer.style.visibility, "hidden");
    const field = walk(h.dialog)
      .find((element) => element.dataset.option === "extraBytes")
      .querySelector("input");
    assert.ok(parseFloat(field.style.width) > 0);
    closeTo(parseFloat(field.style.top), 10 * S);
    hold.resolve();
    await opening;
    await h.page.settled();
    assert.equal(layer.style.visibility, "");
    assert.equal(layer.inert, false);
  } finally {
    hold.resolve();
    await opening;
  }
});

test("unknown source opens game radio choices and reanalyzes only its entry", async () => {
  const h = await fixture({ licensed: true });
  const unknown = {
    ...entry("a", "blocked"),
    reason: "source_unknown",
    source: null,
    target: { server: "global", platform: "windows" },
  };
  await h.analyze([unknown, entry("b")]);
  assert.match(h.host.textContent, /Unknown source, select manually/);
  assert.equal(find(drawn(h, h.row("a")).tree, "Platform"), undefined, "an unknown source is not a conversion route");
  assert.ok(
    h.thumbs.some(([base]) => base.includes("/import/source-a")),
    "blocked source keeps its preview",
  );
  await h.action("source").click();
  await flush();
  await h.page.settled();
  assert.match(h.dialog.textContent, /Source Server/);
  assert.match(h.dialog.textContent, /Source Platform/);
  const radios = walk(h.dialog).filter((element) => element.getAttribute("role") === "radio");
  assert.deepEqual(
    radios.map((element) => element.dataset.value),
    ["global", "japan", "android", "ios", "windows"],
  );
  await radios.find((element) => element.dataset.value === "japan").click();
  await radios.find((element) => element.dataset.value === "ios").click();
  const accepting = h.action("ok", h.dialog).click();
  await flush();
  assert.deepEqual(h.sources[0].params, { id: "a", server: "japan", platform: "ios" });
  assert.equal(h.action("source").disabled, true);
  h.sources[0].resolve({
    ...unknown,
    state: "update",
    reason: null,
    source: { server: "japan", platform: "ios", detected: false },
  });
  await accepting;
  await h.page.settled();
  assert.equal(h.page.importState.state.entries[1].id, "b");
  assert.equal(h.analyses.length, 1);
  assert.ok(h.page.importState.state.checked.has("a"));
  assert.ok(h.page.importState.state.checked.has("b"));
  assert.ok(h.host.textContent.includes(conversion("japan", "ios")), h.host.textContent);
  assert.equal(h.dialog.hidden, true);
});

test("source selection cancellation leaves the entry untouched", async () => {
  const h = await fixture();
  const unknown = {
    ...entry("a", "blocked"),
    reason: "source_unknown",
    source: null,
    target: { server: "global", platform: "windows" },
  };
  await h.analyze([unknown]);
  await h.action("source").click();
  await flush();
  await h.action("cancel", h.dialog).click();
  assert.equal(h.sources.length, 0);
  assert.equal(h.page.importState.state.entries[0], unknown);
});

test("all six locales translate source routes, choices and conversion reasons", async () => {
  const load = (locale) =>
    flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8")));
  try {
    for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"]) {
      const strings = load(locale);
      setStrings(locale, strings);
      const h = await fixture();
      await h.analyze([
        {
          ...entry("a", "blocked"),
          reason: "source_unknown",
          source: null,
          target: { server: "global", platform: "windows" },
        },
      ]);
      assert.equal(h.action("source").getAttribute("aria-label"), strings["webui.import.source.choose"]);
      await h.action("source").click();
      await flush();
      await h.page.settled();
      assert.ok(h.dialog.textContent.includes(strings["webui.import.source.server"]));
      assert.ok(h.dialog.textContent.includes(strings["webui.import.source.platform"]));
      assert.equal(walk(h.dialog).filter((element) => element.getAttribute("role") === "radio").length, 5);
      assert.ok(!h.dialog.textContent.includes("import.source."));
      await h.action("cancel", h.dialog).click();
    }
  } finally {
    setStrings("en-US", load("en-US"));
  }
});

test("merged rows keep alt identity, say every asset kind and state as an ungrouped row does, and select only eligible Mods", async () => {
  const h = await fixture({ licensed: true });
  const a = entry("a"),
    memorialLobby = { ...entry("a-memorial-lobby", "update", "memorialLobby"), alt: "a" };
  const chibi = { ...entry("a-chibi", "blocked", "chibi"), alt: "a" };
  const other = { ...entry("generic", "ready", "other"), alt: "a" };
  await h.analyze([a, memorialLobby, chibi, other]);
  const merge = h.action("merge").querySelector("input");
  assert.equal(merge.checked, false);
  assert.equal(walk(h.host).filter((e) => e.dataset.entry).length, 4);
  merge.checked = true;
  await merge.dispatch("change");
  await h.page.settled();
  assert.equal(walk(h.host).filter((e) => e.dataset.entry).length, 2, "generic Mods never merge into a student");
  const row = h.row("a"),
    check = row.querySelector("input");
  check.checked = false;
  await check.dispatch("change");
  assert.deepEqual([...h.page.importState.state.checked], ["generic"]);
  check.checked = true;
  await check.dispatch("change");
  assert.deepEqual([...h.page.importState.state.checked].sort(), ["a", "a-memorial-lobby", "generic"]);
  assert.equal(h.page.importState.state.checked.has("a-chibi"), false);
  const newPortrait = { ...entry("a-second"), alt: "a" };
  const adding = h.page.drop(newPortrait.paths);
  await flush();
  h.analyses.at(-1).resolve({ entries: [a, memorialLobby, chibi, other, newPortrait], skipped: 0 });
  await adding;
  await h.page.settled();
  assert.equal(h.row("a"), row, "the student row survives adding more assets");
  const tree = drawn(h, row).tree,
    text = (path) =>
      find(tree, path)
        .widgets.find((w) => "text" in w)
        .text.replace(/\n/g, "");
  assert.equal(text("Label_Locale_Received"), "Portrait ×2, Memorial Lobby ×1, Chibi ×1");
  assert.equal(find(tree, "Label_From").children.length, 0, "no icon counts in the list");
  assert.notEqual(find(tree, "TimeLimit").active, false, "the states are on the status tag");
  for (const state of [/Ready/, /Pending Update/]) assert.match(text("TimeLimit/Label_Locale_TimeLimit"), state);
  assert.ok(h.thumbs.some(([, , , , , bg]) => bg === "/bg/a.png"));
});

test("results omit state badges, follow the merge setting and route every student or generic Mod", async () => {
  const h = await fixture({ countIcons: true });
  const a = entry("a"),
    memorialLobby = { ...entry("a-memorial-lobby", "update", "memorialLobby"), alt: "a" },
    chibi = { ...entry("a-chibi", "ready", "chibi"), alt: "a" },
    other = entry("generic", "ready", "other");
  await h.analyze([a, memorialLobby, chibi, other]);
  const merge = h.action("merge").querySelector("input");
  merge.checked = true;
  await merge.dispatch("change");
  h.answers.push({ button: "ok" });
  await h.action("start").click();
  await flush();
  h.runs[0].resolve({
    results: [a, memorialLobby, chibi, other].map((entry) => ({
      id: entry.id,
      outcome: "imported",
      libraryId: `lib-${entry.id}`,
      applied: true,
    })),
  });
  await flush();
  await h.page.results();
  await h.page.settled();
  const rows = walk(h.dialog).filter((element) => element.dataset.result);
  assert.equal(rows.length, 2);
  assert.match(h.dialog.textContent, /Applied/);
  for (const row of rows) assert.equal(find(drawn(h, row).tree, "TimeLimit").active, false);
  await h.action("go", rows[0]).click();
  assert.deepEqual(h.destinations, [["a", "a", "portrait"]]);
  assert.equal(h.dialog.hidden, true);
  await h.page.results();
  await h.page.settled();
  const memorialLobbyCount = walk(h.dialog).find((element) => element.dataset.kind === "memorialLobby");
  assert.ok(memorialLobbyCount);
  const row = memorialLobbyCount.parentNode,
    word = row.art.children.find((element) => element.dataset.path === "List_01/Label_From/memorialLobby/Count");
  assert.equal(
    row.art.children.some((element) => /Label_From\/\w+\/Icon$/.test(element.dataset.path || "")),
    false,
    "words, no tiny icons",
  );
  const [left, top, width, height] = rectOf(memorialLobbyCount),
    [ix, iy, iw, ih] = rectOf(word);
  assert.ok(left <= ix && top <= iy && left + width >= ix + iw && top + height >= iy + ih);
  await memorialLobbyCount.click();
  assert.deepEqual(h.destinations.at(-1), ["a", "a", "memorialLobby"]);
  await h.page.results();
  await h.page.settled();
  await walk(h.dialog)
    .find((element) => element.dataset.kind === "chibi")
    .click();
  assert.deepEqual(h.destinations.at(-1), ["a", "a", "chibi"]);
  await h.page.results();
  await h.page.settled();
  await h
    .action(
      "go",
      walk(h.dialog).find((row) => row.dataset.result === "generic"),
    )
    .click();
  assert.equal(h.destinations.at(-1), "other");
});

test("navigation preserves completed, failed and pending rows until explicit removal", async () => {
  const h = await fixture();
  await h.analyze([entry("a"), entry("b", "done"), entry("c", "blocked"), entry("d", "installed")]);
  h.page.importState.select("c");
  h.page.hide();
  await h.page.show(h.context, catalog);
  await h.page.settled();
  assert.deepEqual(
    h.page.importState.state.entries.map(({ id }) => id),
    ["a", "b", "c", "d"],
  );
  assert.equal(h.page.importState.state.selected, "c");
  assert.deepEqual([...h.page.importState.state.checked], ["a"]);
  h.page.importState.removeImported();
  const recheck = h.page.importState.recheck();
  await flush();
  assert.deepEqual(h.analyses.at(-1).params.paths, [...entry("a").paths, ...entry("c").paths]);
  h.analyses.at(-1).resolve({ entries: [entry("a"), entry("c", "blocked")], skipped: 0 });
  await recheck;
});

test("navigation during Recheck retains its response and existing list context", async () => {
  const h = await fixture();
  await h.analyze([entry("a", "done"), entry("b"), entry("c", "blocked")]);
  const pending = h.page.importState.recheck();
  await flush();
  h.page.hide();
  await h.page.show(h.context, catalog);
  await h.page.settled();
  assert.deepEqual(
    h.page.importState.state.entries.map(({ id }) => id),
    ["a", "b", "c"],
  );
  h.analyses
    .at(-1)
    .resolve({ entries: [entry("a", "installed"), entry("b", "update"), entry("c", "blocked")], skipped: 0 });
  await pending;
  await h.page.settled();
  assert.deepEqual(
    h.page.importState.state.entries.map(({ id }) => id),
    ["a", "b", "c"],
  );
  assert.deepEqual([...h.page.importState.state.checked], ["b"]);
});

test("the shared page hold reports both analysis and import progress through artwork completion", async () => {
  const h = await fixture();
  const analyzing = h.page.drop(entry("a").paths);
  await flush();
  const hold = () => h.holds.findLast((hold) => hold.active);
  assert.equal(hold().opts.all, true);
  h.analyses[0].progress({ current: 3, total: 12 });
  assert.equal(hold().opts.progress(), "Analyzing 3 / 12");
  h.analyses[0].resolve({ entries: [entry("a")], skipped: 0 });
  await analyzing;
  await h.page.settled();
  await flush();
  h.answers.push({ button: "ok" });
  await h.action("start").click();
  await flush();
  h.runs[0].progress({ done: 0, index: 1, total: 2, current: "a", phase: "apply", step: "import.step.apply" });
  assert.equal(hold().opts.progress(), "Completed 0 / 2, remaining 2\nApplying Mods Saved Alias - Portrait");
  h.runs[0].reject({ code: "internal" });
  await flush();
  await h.page.settled();
  await flush();
  assert.equal(hold(), undefined);
});

test("all six locales use short completion, merge and applied labels", () => {
  for (const lang of ["zh-CN", "zh-TW", "en-US", "ja-JP", "ko-KR", "th-TH"]) {
    const data = JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${lang}.json`, import.meta.url))).webui.import;
    for (const text of [data.state.done, data.merge, data.applied, data.notApplied])
      assert.ok(text && !/[{}]/.test(text));
    assert.deepEqual(
      [...data.waitProgress.matchAll(/\{(\w+)\}/g)].map((m) => m[1]),
      ["label", "done", "total"],
    );
    if (lang === "zh-CN") {
      assert.equal(data.state.done, "\u5df2\u5b8c\u6210");
      assert.equal(data.applied, "\u5df2\u5b89\u88c5");
    }
  }
});

test("re-entering recreates cancelled row stills and merged rows prefer an available rendered asset", async () => {
  const h = await fixture({ licensed: true });
  const chibi = { ...entry("a-chibi", "ready", "chibi"), alt: "a" },
    portrait = entry("a");
  await h.analyze([chibi, portrait]);
  const merge = h.action("merge").querySelector("input");
  merge.checked = true;
  await merge.dispatch("change");
  await h.page.settled();
  assert.ok(h.row("a"));
  const count = h.thumbs.filter(([base, frame]) => base.includes("/import/source-a/") && frame === "card").length;
  h.page.hide();
  await h.page.show(h.context, catalog);
  await h.page.settled();
  assert.ok(h.thumbs.filter(([base, frame]) => base.includes("/import/source-a/") && frame === "card").length > count);
  assert.match(h.row("a").querySelector(".import-thumb").dataset.source, /source-a/);
});

test("conversion is eligible, counted separately, and routes sit below aligned metadata", async () => {
  const h = await fixture();
  const converting = {
    ...entry("a", "convert"),
    source: { server: "japan", platform: "android" },
    target: { server: "global", platform: "windows" },
  };
  await h.analyze([converting, entry("b", "update")]);
  assert.deepEqual([...h.page.importState.state.checked], ["a", "b"]);
  const tree = drawn(h, h.row("a")).tree,
    meta = find(tree, "Label_Locale_Received"),
    platform = find(tree, "Platform");
  assert.equal(platform.widgets[0].text, conversion("japan", "android"));
  assert.equal(platform.pos[0], meta.pos[0]);
  assert.ok(platform.pos[1] < meta.pos[1]);
  const graphics = h.row("a").art.children;
  const platformBox = rectOf(graphics.find((element) => element.dataset.path === "List_01/Platform"));
  const kindBox = rectOf(graphics.find((element) => element.dataset.path === "List_01/Label_From"));
  assert.ok(platformBox[1] >= kindBox[1] + kindBox[3], "route follows the entire kind block");
  assert.ok(
    platformBox[0] + platformBox[2] <= drawn(h, h.row("a")).opts.origin[0] + 926 * 0.54,
    "route stays inside the row text area",
  );
  const noteBox = rectOf(graphics.find((element) => element.dataset.path === "List_01/Label_Locale_Limit"));
  assert.ok(platformBox[1] + platformBox[3] < noteBox[1]);
  assert.ok(
    !find(tree, "Label_Locale_Limit").widgets[0].text || noteBox[1] + noteBox[3] <= parseFloat(h.row("a").style.height),
  );
  assert.doesNotMatch(h.host.querySelector(".import-detail").textContent, /→/);
  assert.equal(h.action("source").disabled, false, "detected origins remain manually correctable");
  await h.action("filter").click();
  await flush();
  await h.page.settled();
  assert.match(h.dialog.textContent, /Pending Conversion \(1\)/);
  assert.match(h.dialog.textContent, /Pending Update \(1\)/);
});

for (const merged of [false, true])
  test(`only conversions reserve a platform line in ${merged ? "merged" : "individual"} list and result rows`, async () => {
    const h = await fixture(),
      target = { server: "global", platform: "windows" };
    const same = { ...entry("a"), source: { ...target, detected: true }, target };
    const memorialLobby = {
      ...entry("a-memorial-lobby", "update", "memorialLobby"),
      alt: "a",
      source: { ...target },
      target,
    };
    const platform = { ...entry("b", "convert"), source: { ...target, platform: "android" }, target };
    const server = { ...entry("c", "convert"), source: { ...target, server: "japan" }, target };
    const blocked = { ...entry("d", "blocked"), source: { ...target }, target };
    await h.analyze([same, memorialLobby, platform, server, blocked]);
    if (merged) {
      const merge = h.action("merge").querySelector("input");
      merge.checked = true;
      await merge.dispatch("change");
      await h.page.settled();
    }
    const check = (row, route) => {
      const { tree, opts } = drawn(h, row),
        platform = find(tree, "Platform"),
        note = find(tree, "Label_Locale_Limit");
      assert.doesNotMatch(row.textContent, /Global PC → Global PC/);
      if (route) assert.equal(platform.widgets[0].text, route);
      else {
        assert.equal(platform, undefined);
        assert.ok(row.art.children.every((element) => !element.dataset.path.endsWith("/Platform")));
        assert.equal(note.pos[0] + note.widgets[0].w_, 926, "the note can use the row text band");
      }
      assert.ok(
        note.pos[1] <= 20 - PITCH && (20 - note.pos[1]) % PITCH === 0,
        "notes follow the wrapped metadata and route, a LINE.stack pitch a line",
      );
      const graphic = row.art.children.find((element) => element.dataset.path.endsWith("/Label_Locale_Limit"));
      closeTo(rectOf(graphic)[1], opts.origin[1] - note.pos[1] * opts.scale);
    };
    check(h.row("a"));
    if (!merged) check(h.row("a-memorial-lobby"));
    check(h.row("d"));
    check(h.row("b"), conversion("global", "android"));
    check(h.row("c"), conversion("japan", "windows"));
    await h.action("start").click();
    await flush();
    h.runs[0].resolve({
      results: [same, memorialLobby, platform, server].map((item) => ({
        id: item.id,
        outcome: "imported",
        libraryId: `lib-${item.id}`,
        applied: true,
      })),
    });
    await flush();
    await h.page.results();
    await h.page.settled();
    for (const row of walk(h.dialog).filter((element) => element.dataset.result)) {
      check(row, { b: conversion("global", "android"), c: conversion("japan", "windows") }[row.dataset.result]);
      assert.match(row.textContent, /Applied/);
    }
  });

test("the page has no status widget during analysis, completion or picker failures", async () => {
  const h = await fixture();
  const picker = h.holdPicker(),
    picking = h.action("files").click();
  await flush();
  assert.equal(h.phase(), "picking");
  assert.equal(
    h.holds.some((hold) => hold.active),
    false,
    "native selection has no wait overlay",
  );
  assert.equal(h.host.querySelector(".import-progress"), null);
  picker.resolve({ paths: [] });
  await picking;
  await flush();
  h.pickError({ code: "native_unavailable" });
  await h.action("files").click();
  await flush();
  assert.match(h.messages.at(-1).lines.join(" "), /Not available in browser mode/);
  assert.equal(h.host.querySelector(".import-progress"), null);
});

test("row metadata, kind, badge text and checkbox share a top edge and fixed font in all six locales", async () => {
  try {
    for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"]) {
      setStrings(
        locale,
        flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"))),
      );
      const h = await fixture();
      await h.analyze();
      for (const id of ["a", "b", "c", "d", "e"]) {
        const row = h.row(id),
          { tree } = drawn(h, row),
          prefix = tree.name;
        const paths = ["Label_Locale_Received", "TimeLimit/Label_Locale_TimeLimit"];
        const labels = [...paths, "Label_From"].map((path) => find(tree, path).widgets[0]);
        assert.ok(labels[0].fontSize === 42);
        assert.deepEqual(
          labels.map((w) => w.fontSize),
          Array(3).fill(labels[0].fontSize),
        );
        const tops = paths.map(
          (path) => rectOf(row.art.children.find((el) => el.dataset.path === `${prefix}/${path}`))[1],
        );
        tops.push(parseFloat(row.querySelector(".import-check").style.top));
        assert.ok(tops.every((top) => top >= tops[0] - 1e-8));
        kindOnTitle(tree);
        const divider = find(tree, "Line"),
          title = find(tree, "Label_System");
        assert.equal(divider.widgets[0].pivot, 3);
        assert.equal(divider.pos[0], title.pos[0]);
        closeTo(divider.pos[0] + divider.widgets[0].w_, 926);
      }
    }
  } finally {
    setStrings(
      "en-US",
      flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
    );
  }
});

test("the entire white mail gradient stretches to the card edge without clipping off its fade", async () => {
  const h = await fixture();
  for (const name of ["List_01", "List_02"])
    find(h.layouts.UIMailBoxContent, name).children.push({
      name: "Sprite",
      active: true,
      pos: [-210, 0],
      scale: [1, 1],
      widgets: [{ texture: "Mail_White_Highlight", w_: 1324, h_: 329, pivot: 4, prefabMarker: true }],
      children: [],
    });
  await h.analyze();
  for (const id of ["a", "c"]) {
    const { tree } = drawn(h, h.row(id)),
      gradient = find(tree, "Sprite"),
      bg = find(tree, "BG");
    assert.equal(gradient.widgets[0].w_, bg.widgets[0].w_);
    assert.equal(gradient.pos[0], bg.pos[0]);
    assert.equal(gradient.widgets[0].texture, "Mail_White_Highlight");
  }
});

test("manual source selection is limited to unknown sources and conversion routes", async () => {
  const h = await fixture(),
    target = { server: "global", platform: "windows" };
  await h.analyze([
    { ...entry("a"), source: target, target },
    { ...entry("b"), target },
    { ...entry("c"), source: { ...target, platform: "android" }, target },
    { ...entry("d"), source: { platform: "windows" }, target },
  ]);
  assert.equal(h.action("source"), undefined);
  for (const id of ["b", "c", "d"]) {
    h.page.importState.select(id);
    await h.page.settled();
    assert.ok(h.action("source"));
  }
  h.page.importState.select("a");
  await h.page.settled();
  assert.equal(h.action("source"), undefined);
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`long metadata and kinds wrap at the beta font size in list and result rows in ${locale}`, async () => {
    try {
      const strings = JSON.parse(
        readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
      );
      setStrings(locale, flatten(strings));
      for (const merged of [false, true])
        for (const countIcons of [false, true]) {
          const h = await fixture({ countIcons });
          const entries = [
            { ...entry("a"), core: "shiroko_swimsuit_very_long_variant_identifier_spr", size: 123456789 },
            { ...entry("a-memorial-lobby", "ready", "memorialLobby"), alt: "a" },
            { ...entry("a-chibi", "ready", "chibi"), alt: "a" },
            entry("b", "update", "memorialLobby"),
          ];
          await h.analyze(entries);
          if (merged) {
            const toggle = h.action("merge").querySelector("input");
            toggle.checked = true;
            await toggle.dispatch("change");
            await h.page.settled();
          }
          const check = (rows, result = false) => {
            let shared;
            for (const row of rows) {
              const { tree } = drawn(h, row),
                meta = find(tree, "Label_Locale_Received").widgets[0];
              shared ??= meta.fontSize;
              assert.equal(meta.fontSize, shared, "all rows share a size");
              const paths = [
                "Label_Locale_Received",
                ...(find(tree, "Label_From").children.length
                  ? find(tree, "Label_From").children.map((n) => `Label_From/${n.name}/Count`)
                  : ["Label_From"]),
                ...(!result && !merged ? ["TimeLimit/Label_Locale_TimeLimit"] : []),
              ].filter((path) => find(tree, path).active !== false);
              const boxes = [];
              for (const path of paths) {
                const w = find(tree, path).widgets[0];
                assert.equal(w.fontSize, shared);
                assert.equal(w.ellipsis, false);
                assert.doesNotMatch(w.text, /…/);
                assert.ok(
                  String(w.text)
                    .split("\n")
                    .every((line) => line.length * w.fontSize <= w.w_ + 0.01),
                  path,
                );
                boxes.push(rectOf(row.art.children.find((el) => el.dataset.path === `${tree.name}/${path}`)));
              }
              const apart = (a, b) =>
                a[0] + a[2] <= b[0] || b[0] + b[2] <= a[0] || a[1] + a[3] <= b[1] || b[1] + b[3] <= a[1];
              for (let i = 0; i < boxes.length; i++)
                for (let j = i + 1; j < boxes.length; j++)
                  assert.ok(apart(boxes[i], boxes[j]), `text cells ${paths[i]} and ${paths[j]} do not overlap`);
              // every text beside the action control (its rows of the card) ends before it; the name's line is above it
              const control = result ? h.action("go", row) : row.querySelector(".import-check");
              assert.ok(
                control,
                `${result ? "go" : "check"} control of ${row.dataset.entry || row.dataset.result} ${row.className}`,
              );
              const [left, top, height] = ["left", "top", "height"].map((key) => parseFloat(control.style[key]));
              const beside = boxes.filter((box) => box[1] < top + height && top < box[1] + box[3]);
              assert.ok(
                beside.length && beside.every((box) => box[0] + box[2] < left),
                "text clears the action control",
              );
            }
          };
          const rows = walk(h.host).filter((el) => el.dataset.entry);
          check(rows);
          if (!merged) {
            const expected = strings.webui.import.metaOne
              .replace("{id}", entries[0].core)
              .replace("{n}", "1")
              .replace("{size}", "117.7 MB");
            assert.equal(
              find(drawn(h, h.row("a")).tree, "Label_Locale_Received").widgets[0].text.replace(/\n/g, ""),
              expected,
            );
          }
          await h.action("start").click();
          await flush();
          h.runs[0].resolve({
            results: entries.map(({ id }) => ({ id, outcome: "imported", libraryId: `lib-${id}` })),
          });
          await flush();
          await h.page.results();
          await h.page.settled();
          check(
            walk(h.dialog).filter((el) => el.dataset.result),
            true,
          );
        }
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url)))),
      );
    }
  });

test("import identities and search keep aliases on the selected skin", () => {
  const data = {
    students: [
      {
        key: "base",
        alts: [
          { key: "base", customAliases: ["Original nickname"], names: { en: { full: "Original" } } },
          { key: "skin", customAliases: ["Skin nickname", "Search skin"], names: { en: { full: "Maid" } } },
          { key: "other", names: { en: { full: "Swimsuit" } } },
        ],
      },
    ],
  };
  const catalog = catalogEntries(data),
    identity = (alt) => entryIdentity({ alt }, catalog);
  assert.equal(identity("skin").name, "Skin nickname");
  assert.match(identity("skin").search, /search skin/);
  assert.equal(identity("base").name, "Original nickname");
  assert.doesNotMatch(identity("base").search, /skin nickname|search skin/);
  assert.equal(identity("other").name, "Swimsuit");
  assert.doesNotMatch(identity("other").search, /nickname/);
});

test("portrait comparisons are vertical side by side; memorial lobbies are landscape with current above incoming", async () => {
  for (const kind of ["portrait", "memorialLobby"]) {
    const h = await fixture({ licensed: true });
    await h.analyze([entry("a", "ready", kind)]);
    const column = h.host.querySelector(".import-detail"),
      boxes = h.host.querySelectorAll(".import-preview");
    const images = boxes.map((box) => box.querySelector(".import-preview-image"));
    const bounds = boxes.map(rectOf),
      pictures = images.map(rectOf);
    assert.match(boxes[0].textContent, /Current Game/);
    assert.match(boxes[1].textContent, /Incoming Mod/);
    if (kind === "portrait") {
      assert.ok(bounds[0][0] + bounds[0][2] < bounds[1][0]);
      closeTo(bounds[0][1], bounds[1][1]);
      assert.ok(pictures.every(([, , w, h]) => h > w));
    } else {
      assert.ok(bounds[0][1] + bounds[0][3] < bounds[1][1]);
      closeTo(bounds[0][0], bounds[1][0]);
      assert.ok(pictures.every(([, , w, h]) => w > h));
    }
    const banner = rectOf(h.host.querySelector(".import-name-banner"));
    for (let i = 0; i < 2; i++) {
      const [x, y, w, hgt] = bounds[i];
      assert.ok(x >= 0 && x + w <= parseFloat(column.style.width));
      assert.ok(y + hgt <= banner[1] - 10, "clear of the category tag, which stands 10 above the plate's box");
      const tag = boxes[i].art.children.find((el) => el.dataset.path === "EquipPos/Text_Type/TypeBG");
      assert.ok(rectOf(tag)[1] + rectOf(tag)[3] <= pictures[i][1] + 0.01, "caption stays with its picture");
    }
    assert.ok(
      parseFloat(column.style.top) + parseFloat(column.style.height) < 861.5,
      "the comparison stays above the footer",
    );
  }
});

test("list and result pictures follow the same small rounded frame contour in every selection state", async () => {
  const h = await fixture({ licensed: true });
  const frame = find(h.layouts.UINonEquipmentInventoryListItem, "Card/Normal/Cover_Select");
  Object.assign(frame.widgets[0], { w_: 246, h_: 228, incline: 12, radius: 27 });
  await h.analyze([entry("a"), entry("b"), entry("c", "installed")]);
  const expected = selectionWindow(
    { ...frame, pos: [0, 0] },
    { Common: { Card_Select_Line: FRAME_META } },
    frameOutline(framePixels()),
  );
  const check = (row) => {
    const { tree, opts } = drawn(h, row),
      slot = find(tree, "BG_Icon/Icon_Arona").widgets[0];
    const picture = row.querySelector(".import-thumb"),
      [x, y, w, height] = rectOf(picture);
    closeTo(w, expected.width * opts.scale);
    closeTo(height, expected.height * opts.scale);
    assert.ok(w < (246 * ROW_SELECTION.scale * opts.scale) / ROW_SCALE);
    assert.ok(height < (228 * ROW_SELECTION.scale * opts.scale) / ROW_SCALE);
    assert.ok(picture.style.clipPath.startsWith("polygon(") && picture.style.clipPath.split(",").length > 4);
    closeTo(x + w / 2, opts.origin[0] + expected.x * opts.scale);
    closeTo(y + height / 2, opts.origin[1] - expected.y * opts.scale);
    assert.equal(slot.incline, 12);
    assert.equal(slot.radius, 0, "the measured polygon supplies the frame rounding");
    assert.ok(slot.clipPolygon.length > 4);
    closeTo(parseFloat(picture.style.borderRadius), slot.radius * opts.scale);
    assert.equal(picture.style.transform, "skewX(-12deg)");
    assert.equal(picture.firstElementChild.style.transform, "skewX(12deg)", "the subject remains upright");
    assert.equal(picture.firstElementChild.style.backgroundSize, "cover");
    assert.equal(picture.firstElementChild.style.backgroundPosition, "center");
    const bleed = ((Math.tan((12 * Math.PI) / 180) * height) / w) * 100;
    closeTo(parseFloat(slot.imgWidth), 100 + bleed);
    closeTo(parseFloat(slot.imgLeft), -bleed / 2);
    return [w, height, slot.incline, slot.radius];
  };
  assert.deepEqual(check(h.row("a")), check(h.row("b")));
  assert.deepEqual(check(h.row("a")), check(h.row("c")));
  assert.equal(h.row("b").querySelector(".import-selection").hidden, true);
  for (const selected of ["b", "a"]) {
    h.page.importState.select(selected);
    await h.page.settled();
    assert.equal(h.row(selected).querySelector(".import-selection").hidden, false);
    assert.equal(h.row(selected === "a" ? "b" : "a").querySelector(".import-selection").hidden, true);
    assert.deepEqual(check(h.row("a")), check(h.row("b")), "selection only changes the frame's visibility");
  }
  await h.action("start").click();
  await flush();
  h.runs[0].resolve({ results: ["a", "b"].map((id) => ({ id, outcome: "imported", libraryId: `lib-${id}` })) });
  await flush();
  await h.page.results();
  await h.page.settled();
  for (const row of walk(h.dialog).filter((el) => el.dataset.result)) check(row);
});

test("atlas slice cuts never become the thumbnail corner radius", () => {
  const frame = {
    name: "Frame",
    active: true,
    pos: [0, 0],
    scale: [1, 1],
    widgets: [{ sprite: "Frame", atlas: "Items", w_: 240, h_: 220, incline: 9 }],
    children: [],
  };
  const win = selectionWindow(frame, { Items: { Frame: FRAME_META } }, frameOutline(framePixels()));
  assert.equal(win.radius, 0);
  assert.equal(win.incline, 9);
  assert.ok(win.clipPolygon.length > 4);
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`merged and result row kinds share the metadata font and top line in ${locale}`, async () => {
    try {
      setStrings(
        locale,
        flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"))),
      );
      for (const merged of [false, true])
        for (const countIcons of [false, true]) {
          const h = await fixture({ countIcons });
          const entries = [
            entry("a"),
            { ...entry("a-memorial-lobby", "ready", "memorialLobby"), alt: "a" },
            { ...entry("a-chibi", "ready", "chibi"), alt: "a" },
          ];
          await h.analyze(entries);
          if (merged) {
            const merge = h.action("merge").querySelector("input");
            merge.checked = true;
            await merge.dispatch("change");
            await h.page.settled();
          }
          const check = (row, result = false) => {
            const { tree } = drawn(h, row),
              sender = find(tree, "Label_From");
            const kinds = sender.children.length
              ? sender.children.map((kind) => `Label_From/${kind.name}/Count`)
              : ["Label_From"];
            const paths = [
              "Label_Locale_Received",
              ...kinds,
              ...(result || merged ? [] : ["TimeLimit/Label_Locale_TimeLimit"]),
            ];
            for (const path of paths)
              assert.equal(find(tree, path).widgets[0].fontSize, find(tree, paths[0]).widgets[0].fontSize, path);
            const level = paths.filter((path) => path !== "Label_From");
            const tops = level.map(
              (path) => rectOf(row.art.children.find((el) => el.dataset.path === `${tree.name}/${path}`))[1],
            );
            if (!result) tops.push(parseFloat(row.querySelector(".import-check").style.top));
            if (sender.children.length) closeTo(tops[1], tops[0]);
            else kindOnTitle(tree);
            assert.ok(tops.every((top) => top >= tops[0] - 1e-8));
          };
          for (const row of walk(h.host).filter((el) => el.dataset.entry)) check(row);
          await h.action("start").click();
          await flush();
          h.runs[0].resolve({
            results: entries.map(({ id }) => ({ id, outcome: "imported", libraryId: `lib-${id}` })),
          });
          await flush();
          await h.page.results();
          await h.page.settled();
          const rows = walk(h.dialog).filter((el) => el.dataset.result);
          assert.equal(rows.length, merged ? 1 : 3);
          rows.forEach((row) => check(row, true));
        }
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
      );
    }
  });

for (const [locale, sep] of [
  ["en-US", ", "],
  ["zh-CN", "、"],
  ["zh-TW", "、"],
  ["ja-JP", "、"],
  ["ko-KR", ", "],
  ["th-TH", ", "],
])
  test(`a merged result row joins its outcomes with the language's list separator in ${locale}`, async () => {
    try {
      const strings = JSON.parse(
        readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
      );
      setStrings(locale, flatten(strings));
      const h = await fixture();
      const entries = [
        entry("a"),
        { ...entry("a-memorial-lobby", "ready", "memorialLobby"), alt: "a" },
        { ...entry("a-chibi", "ready", "chibi"), alt: "a" },
      ];
      await h.analyze(entries);
      const merge = h.action("merge").querySelector("input");
      merge.checked = true;
      await merge.dispatch("change");
      await h.page.settled();
      await h.action("start").click();
      await flush();
      h.runs[0].resolve({
        results: [
          { id: "a", outcome: "imported", libraryId: "lib-a" },
          { id: "a-memorial-lobby", outcome: "updated", libraryId: "lib-l" },
          { id: "a-chibi", outcome: "failed", reason: "unreadable", libraryId: null },
        ],
      });
      await flush();
      await h.page.results();
      await h.page.settled();
      const rows = walk(h.dialog).filter((el) => el.dataset.result);
      assert.equal(rows.length, 1);
      const meta = find(drawn(h, rows[0]).tree, "Label_Locale_Received").widgets[0].text;
      const { imported, updated, failed } = strings.webui.import.outcome;
      assert.equal(meta.replace(/\s+/g, ""), [imported, updated, failed].join(sep).replace(/\s+/g, ""), locale);
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
      );
    }
  });

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`source badge and result paragraphs fit in ${locale}`, async () => {
    try {
      const strings = JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url)));
      setStrings(locale, flatten(strings));
      const h = await fixture();
      await h.analyze([
        {
          ...entry("a", "blocked"),
          source: null,
          target: { server: "global", platform: "windows" },
          reason: "source_unknown",
        },
      ]);
      const badge = find(drawn(h, h.row("a")).tree, "TimeLimit/Label_Locale_TimeLimit").widgets[0];
      assert.equal(badge.text, strings.webui.import.reason.source_unknown);
      assert.ok(badge.text.length * badge.fontSize <= badge.w_);
      assert.ok(h.action("source"));
      await h.action("source").click();
      await h.page.settled();
      const titles = walk(h.dialog).filter((el) => el.style.height === "60px");
      assert.equal(titles.length, 2);
      assert.ok(
        titles.every((el) => el.style.position === "relative"),
        "each prefab label anchors to its own title row",
      );
      h.page.hide();
      const ready = await fixture();
      const mobile = {
        ...entry("mobile", "convert", "memorialLobby"),
        source: { server: "global", platform: "android" },
        target: { server: "global", platform: "windows" },
      };
      await ready.analyze([mobile, entry("same")]);
      await ready.action("start").click();
      await flush();
      ready.runs[0].resolve({
        results: ["mobile", "same"].map((id) => ({ id, outcome: "updated", libraryId: id, applied: true })),
      });
      await flush();
      await ready.page.results();
      await ready.page.settled();
      for (const row of walk(ready.dialog).filter((el) => el.dataset.result)) {
        const { tree } = drawn(ready, row),
          paths = ["Label_Locale_Received", ...(find(tree, "Platform") ? ["Platform"] : []), "Label_Locale_Limit"];
        const list = drawn(ready, ready.row(row.dataset.result));
        assert.equal(find(list.tree, "Label_Locale_Received").widgets[0].fontSize, 42);
        assert.equal(find(tree, "Label_Locale_Received").widgets[0].fontSize, 42);
        const labels = paths.map((p) => find(tree, p));
        const fs = labels[0].widgets[0].fontSize;
        for (const [i, n] of labels.entries()) {
          const w = n.widgets[0];
          assert.equal(w.fontSize, fs);
          assert.equal(w.pivot, 0);
          assert.ok(
            n.pos[1] - w.h_ >= -329 / 2 - (tree.rowHeight - 348) + 12,
            "text and descenders clear the card bottom",
          );
          if (i) assert.ok(labels[i - 1].pos[1] - n.pos[1] >= PITCH && (labels[i - 1].pos[1] - n.pos[1]) % PITCH === 0);
        }
      }
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url)))),
      );
    }
  });

test("source popup title labels occupy distinct prefab rows", async () => {
  const h = await fixture();
  await h.analyze([
    {
      ...entry("a", "blocked"),
      source: null,
      reason: "source_unknown",
      target: { server: "global", platform: "windows" },
    },
  ]);
  await h.action("source").click();
  await h.page.settled();
  const titles = walk(h.dialog).filter((el) => el.style.height === "60px");
  assert.equal(titles.length, 2);
  const bounds = titles.map((title) => {
    const [, y, , height] = rectOf(title.art.children[0]);
    const siblings = title.parentNode.children,
      index = siblings.indexOf(title);
    const offset =
      title.style.position === "relative"
        ? siblings.slice(0, index).reduce((sum, el) => sum + (parseFloat(el.style.height) || 0), 0)
        : 0;
    return { top: offset + y, bottom: offset + y + height };
  });
  assert.ok(bounds[0].bottom + 24 <= bounds[1].top, "Source Server and Source Platform never share a label canvas");
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`result paragraphs use even spacing and clear the footer in ${locale}`, async () => {
    try {
      setStrings(
        locale,
        flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url)))),
      );
      const h = await fixture();
      await h.analyze([
        {
          ...entry("a", "convert", "memorialLobby"),
          source: { server: "global", platform: "android" },
          target: { server: "global", platform: "windows" },
        },
        entry("b"),
      ]);
      await h.action("start").click();
      await flush();
      h.runs[0].resolve({
        results: ["a", "b"].map((id) => ({ id, outcome: "updated", libraryId: id, applied: true })),
      });
      await flush();
      await h.page.results();
      await h.page.settled();
      for (const row of walk(h.dialog).filter((el) => el.dataset.result)) {
        const { tree } = drawn(h, row);
        const paragraphs = [
          find(tree, "Label_Locale_Received"),
          find(tree, "Platform"),
          find(tree, "Label_Locale_Limit"),
        ].filter(Boolean);
        for (const [i, n] of paragraphs.entries()) {
          const w = n.widgets[0];
          assert.equal(w.fontSize, paragraphs[0].widgets[0].fontSize);
          assert.equal(w.pivot, 0);
          assert.ok(n.pos[1] - w.h_ >= -329 / 2 - (tree.rowHeight - 348) + 12);
          if (i)
            assert.ok(
              paragraphs[i - 1].pos[1] - n.pos[1] >= PITCH && (paragraphs[i - 1].pos[1] - n.pos[1]) % PITCH === 0,
            );
        }
      }
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url)))),
      );
    }
  });

test("nested selection widgets retain their derived picture position and draw above its edges", async () => {
  const h = await fixture({ licensed: true });
  const frame = find(h.layouts.UINonEquipmentInventoryListItem, "Card/Normal/Cover_Select"),
    w = frame.widgets[0];
  frame.widgets = [];
  frame.children = [
    {
      name: "Border",
      active: true,
      pos: [6, -3],
      scale: [0.8, 1.2],
      widgets: [{ ...w, pivot: 1, incline: 13 }],
      children: [],
    },
  ];
  await h.analyze([entry("a"), entry("b")]);
  const expected = selectionWindow(
    { ...frame, pos: [0, 0] },
    { Common: { Card_Select_Line: FRAME_META } },
    frameOutline(framePixels()),
  );
  for (const id of ["a", "b"]) {
    const row = h.row(id),
      { opts } = drawn(h, row);
    const [x, y, width, height] = rectOf(row.querySelector(".import-thumb"));
    closeTo(x + width / 2, opts.origin[0] + expected.x * opts.scale);
    closeTo(y + height / 2, opts.origin[1] - expected.y * opts.scale);
  }
  const css = readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8");
  const z = (name) => Number(new RegExp(`\\.${name} \\{[^}]*z-index: ([0-9]+)`).exec(css)?.[1]);
  assert.ok(z("import-selection") > z("import-art"), "the game frame covers the picture's border");
});

test("visible ready, conversion, unknown and failed rows keep the beta type-size floor", async () => {
  for (const state of ["ready", "convert", "blocked"]) {
    const h = await fixture();
    const item = {
      ...entry("a", state),
      ...(state === "blocked"
        ? { reason: "source_unknown", source: null, target: { server: "global", platform: "windows" } }
        : {}),
    };
    await h.analyze([item]);
    assert.equal(find(drawn(h, h.row("a")).tree, "Label_Locale_Received").widgets[0].fontSize, 42);
  }
  const h = await fixture();
  await h.analyze([{ ...entry("a"), paths: ["/fixtures/" + "long-folder/".repeat(80) + "mod.bundle"] }]);
  await h.action("start").click();
  await flush();
  h.runs[0].resolve({ results: [{ id: "a", outcome: "failed", reason: "library_io_error" }] });
  await flush();
  await h.page.results();
  await h.page.settled();
  const row = walk(h.dialog).find((el) => el.dataset.result),
    { tree } = drawn(h, row);
  assert.equal(find(tree, "Label_Locale_Received").widgets[0].fontSize, 42);
  assert.equal(find(tree, "Label_Locale_Limit").widgets[0].ellipsis, true);
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  for (const [reason, params, expected] of [
    [
      "dev_path_outside",
      { path: "/profile/library/staging/import-abc/output/mod.bundle" },
      "/profile/library/staging/import-abc/output/mod.bundle",
    ],
    ["mod_parts_missing", { files: "first.bundle, second.bundle" }, "first.bundle, second.bundle"],
  ])
    test(`result notes preserve all parameters for ${reason} in ${locale}`, async () => {
      try {
        setStrings(
          locale,
          flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"))),
        );
        const h = await fixture();
        await h.analyze([entry("a")]);
        await h.action("start").click();
        await flush();
        h.runs[0].resolve({ results: [{ id: "a", outcome: "failed", configured: true, reason, params }] });
        await flush();
        await h.page.results();
        await h.page.settled();
        const row = walk(h.dialog).find((el) => el.dataset.result),
          { tree } = drawn(h, row);
        const note = find(tree, "Label_Locale_Limit").widgets[0].text;
        assert.ok(note.includes(expected));
        assert.ok(note.includes(" - "), "saved status and error use the plain separator");
        assert.ok(!/[·•・]/u.test(note));
      } finally {
        setStrings(
          "en-US",
          flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
        );
      }
    });

// a failed row's note is its short reason and the localized error text; the code and parameters stay on
// the result and the list entry
for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`failed result notes show the localized text only, never a code or JSON, in ${locale}`, async () => {
    try {
      const strings = JSON.parse(
        readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
      );
      setStrings(locale, flatten(strings));
      const h = await fixture();
      await h.analyze([entry("a"), entry("b"), entry("c"), entry("d")]);
      await h.action("start").click();
      await flush();
      const mismatch = {
        code: "mod_platform_mismatch",
        params: { file: "airi_spr.bundle", platform: "Android", expected: "Windows" },
      };
      const results = [
        // a code with an error text: that text with its parameters
        { id: "a", outcome: "failed", reason: mismatch.code, params: mismatch.params, error: mismatch },
        // the reason alone, without an error text: the short reason as the row shows it elsewhere
        { id: "b", outcome: "failed", reason: "failed", error: { code: "failed", params: {} } },
        // a code that no locale key knows: the generic failure
        {
          id: "c",
          outcome: "failed",
          reason: "unheard_of_code",
          params: { detail: "x" },
          error: { code: "unheard_of_code", params: { detail: "x" } },
        },
        // the reason without an error object: its parameters are read from the row
        { id: "d", outcome: "failed", reason: "dev_path_outside", params: { path: "/profile/input/refused.bundle" } },
      ];
      h.runs[0].resolve({ results });
      await flush();
      await h.page.results();
      await h.page.settled();
      const note = (id) =>
        find(
          drawn(
            h,
            walk(h.dialog).find((element) => element.dataset.result === id),
          ).tree,
          "Label_Locale_Limit",
        ).widgets[0].text;
      const expected = {
        a: `${strings.webui.import.reason.mod_platform_mismatch} - ${filled(strings.webui.error.mod_platform_mismatch, mismatch.params)}`,
        b: strings.webui.import.reason.failed,
        c: strings.webui.import.failed,
        d: filled(strings.webui.error.dev_path_outside, { path: "/profile/input/refused.bundle" }),
      };
      for (const [id, text] of Object.entries(expected)) assert.equal(note(id), text, id);
      for (const id of Object.keys(expected)) {
        assert.ok(!/[{}"]/.test(note(id)), `${id}: no JSON`);
        for (const code of ["mod_platform_mismatch", "unheard_of_code", "dev_path_outside"])
          assert.ok(!note(id).includes(code), `${id}: no ${code}`);
      }
      for (const value of Object.values(mismatch.params)) assert.ok(note("a").includes(value));
      // the result keeps the code and the parameters
      assert.deepEqual(h.page.importState.state.results, results);
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
      );
    }
  });

test("a blocked result row keeps its code and parameters in the error report's list", async () => {
  let snapshot;
  globalThis.BAMTRecovery = {
    importList(read) {
      snapshot = read;
    },
  };
  try {
    const h = await fixture();
    await h.analyze([entry("a")]);
    await h.action("start").click();
    await flush();
    const error = {
      code: "mod_platform_mismatch",
      params: { file: "airi_spr.bundle", platform: "Android", expected: "Windows" },
    };
    h.runs[0].resolve({
      results: [{ id: "a", outcome: "failed", state: "blocked", reason: error.code, params: error.params, error }],
    });
    await flush();
    await h.page.results();
    await h.page.settled();
    const row = snapshot().rows.find((item) => item.id === "a");
    assert.deepEqual([row.state, row.reason, row.params, row.error], ["blocked", error.code, error.params, error]);
    const text = find(
      drawn(
        h,
        walk(h.dialog).find((element) => element.dataset.result === "a"),
      ).tree,
      "Label_Locale_Limit",
    ).widgets[0].text;
    assert.ok(!text.includes(error.code) && !/[{}"]/.test(text), "the screen shows neither");
  } finally {
    delete globalThis.BAMTRecovery;
  }
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`successful result notes count assets not transferred in ${locale}`, async () => {
    try {
      const strings = JSON.parse(
        readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
      );
      setStrings(locale, flatten(strings));
      const h = await fixture();
      await h.analyze([entry("a")]);
      await h.action("start").click();
      await flush();
      h.runs[0].resolve({
        results: [
          {
            id: "a",
            outcome: "updated",
            applied: true,
            notTransferred: ["[Texture2D] obsolete_page", "[TextAsset] removed_note"],
          },
        ],
      });
      await flush();
      await h.page.results();
      await h.page.settled();
      const row = walk(h.dialog).find((el) => el.dataset.result),
        { tree } = drawn(h, row);
      const compact = (text) => text.replace(/\s/g, "");
      const note = compact(find(tree, "Label_Locale_Limit").widgets[0].text);
      assert.ok(note.includes(compact(strings.webui.status.applied)));
      assert.ok(!note.includes("obsolete_page") && !note.includes("removed_note"));
      assert.ok(note.includes(compact(strings.webui.import.notTransferredCount.replace("{count}", "2"))));
      assert.ok(!walk(row).some((el) => el.title));
      assert.ok(compact(row.textContent).includes(compact(strings.webui.import.outcome.updated)));
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
      );
    }
  });

test("a blocked row's badge gives the short reason and its details keep the error's parameters", async () => {
  const h = await fixture(),
    path = "/profile/input/refused.bundle";
  await h.analyze([{ ...entry("a", "blocked"), reason: "dev_path_outside", params: { path } }]);
  const { tree } = drawn(h, h.row("a"));
  // a reason without a short label, whose text needs parameters: Import Check Failed on the badge, nothing under
  // the metadata
  assert.equal(
    find(tree, "TimeLimit/Label_Locale_TimeLimit").widgets[0].text.replace(/\n/g, ""),
    "Cannot Import - Import Check Failed",
  );
  assert.equal(find(tree, "Label_Locale_Limit").widgets[0].text, "");
  h.row("a").querySelector(".import-row-badge").click();
  await flush();
  assert.ok(h.messages.at(-1).lines[0].includes(path));
});

test("blocked and library rows cannot enter requests through merged or stale selection", async () => {
  const h = await fixture();
  const items = [
    entry("a"),
    { ...entry("a-chibi", "blocked", "chibi"), alt: "a" },
    { ...entry("a-memorial-lobby", "library", "memorialLobby"), alt: "a" },
  ];
  await h.analyze(items);
  const merge = h.action("merge").querySelector("input");
  merge.checked = true;
  await merge.dispatch("change");
  await h.page.settled();
  h.page.importState.checkAll(true);
  h.page.importState.toggleGroup(
    items.map((item) => item.id),
    true,
  );
  h.page.importState.state.checked.add("a-chibi");
  h.page.importState.state.checked.add("a-memorial-lobby");
  await h.action("start").click();
  await flush();
  assert.deepEqual(h.runs[0].params.ids, ["a"]);
  h.runs[0].resolve({ results: [{ id: "a", outcome: "failed", state: "blocked", reason: "mod_platform_mismatch" }] });
  await flush();
  assert.equal(h.page.importState.state.entries[0].state, "blocked");
  assert.equal(h.page.importState.state.checked.has("a"), false);
  const checking = h.page.importState.recheck();
  await flush();
  h.analyses.at(-1).resolve({ revision: 2, entries: [entry("a", "blocked"), ...items.slice(1)], skipped: 0 });
  await checking;
  await h.page.settled();
  h.page.importState.state.checked.add("a");
  assert.equal(await h.page.importState.start(), false);
  assert.equal(h.action("start").disabled, true);
  assert.equal(h.runs.length, 1);
});

test("the import request carries the analysis revision after recheck", async () => {
  const h = await fixture();
  await h.analyze([entry("a")]);
  const checking = h.page.importState.recheck();
  await flush();
  h.analyses.at(-1).resolve({ entries: [entry("a")], skipped: 0, revision: 17 });
  await checking;
  await h.page.settled();
  await h.action("start").click();
  await flush();
  assert.equal(h.runs[0].params.revision, 17);
  h.runs[0].resolve({ results: [{ id: "a", outcome: "imported" }] });
  await flush();
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"]) {
  test(`converted duplicates show the library label and disable Import in ${locale}`, async () => {
    try {
      const strings = JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url)));
      setStrings(locale, flatten(strings));
      const h = await fixture();
      await h.analyze([
        {
          ...entry("a", "library"),
          source: { server: "global", platform: "android" },
          target: { server: "global", platform: "windows" },
        },
      ]);
      assert.equal(h.action("start").disabled, true);
      assert.ok(
        h.row("a").textContent.replace(/\s/g, "").includes(strings.webui.import.state.library.replace(/\s/g, "")),
      );
      h.page.importState.state.checked.add("a");
      assert.equal(await h.page.importState.start(), false);
      assert.equal(h.runs.length, 0);
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url)))),
      );
    }
  });
}

test("report context reads the live list after removal, recheck, and clearing", async () => {
  let snapshot;
  globalThis.BAMTRecovery = {
    importList(read) {
      snapshot = read;
    },
  };
  try {
    const h = await fixture();
    await h.analyze([entry("a"), entry("b", "blocked")]);
    assert.deepEqual(
      snapshot().rows.map(({ id, state, selected }) => ({ id, state, selected })),
      [
        { id: "a", state: "ready", selected: true },
        { id: "b", state: "blocked", selected: false },
      ],
    );
    h.page.importState.remove("a");
    assert.deepEqual(
      snapshot().rows.map((row) => row.id),
      ["b"],
    );
    const checking = h.page.importState.recheck();
    await flush();
    h.analyses
      .at(-1)
      .resolve({ revision: 9, entries: [{ ...entry("b", "blocked"), reason: "mod_platform_mismatch" }], skipped: 0 });
    await checking;
    assert.equal(snapshot().rows[0].reason, "mod_platform_mismatch");
    assert.equal(snapshot().revision, 9);
    h.page.importState.clear();
    assert.deepEqual(snapshot().rows, []);
  } finally {
    delete globalThis.BAMTRecovery;
  }
});

test("merged result rows total the omitted asset counts", async () => {
  const h = await fixture();
  await h.analyze([entry("a"), { ...entry("a-memorial-lobby", "ready", "memorialLobby"), alt: "a" }]);
  const merge = h.action("merge").querySelector("input");
  merge.checked = true;
  await merge.dispatch("change");
  await h.page.settled();
  await h.action("start").click();
  await flush();
  h.runs[0].resolve({
    results: [
      { id: "a", outcome: "updated", applied: true, notTransferred: ["removed_portrait"] },
      {
        id: "a-memorial-lobby",
        outcome: "updated",
        applied: true,
        notTransferred: ["removed_memorial_lobby", "removed_note"],
      },
    ],
  });
  await flush();
  await h.page.results();
  await h.page.settled();
  const rows = walk(h.dialog).filter((el) => el.dataset.result);
  assert.equal(rows.length, 1);
  const note = find(drawn(h, rows[0]).tree, "Label_Locale_Limit").widgets[0].text.replace(/\s/g, "");
  assert.ok(note.includes("Assetsnottransferred:3"));
  assert.ok(!note.includes("removed_"));
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`merged unknown-source states keep the manual-identification wording in ${locale}`, async () => {
    try {
      const strings = JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url)));
      setStrings(locale, flatten(strings));
      const h = await fixture();
      await h.analyze([
        entry("a"),
        { ...entry("a-memorial-lobby", "blocked", "memorialLobby"), alt: "a", source: null, reason: "source_unknown" },
      ]);
      const merge = h.action("merge").querySelector("input");
      merge.checked = true;
      await merge.dispatch("change");
      await h.page.settled();
      const row = h.row("a");
      assert.ok(
        row.textContent.replace(/\s/g, "").includes(strings.webui.import.reason.source_unknown.replace(/\s/g, "")),
      );
      assert.ok(!row.textContent.includes(strings.webui.import.state.blocked));
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url)))),
      );
    }
  });

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"]) {
  test(`failure rows use distinct short labels and result notes show the localized error in ${locale}`, async () => {
    try {
      const strings = JSON.parse(
        readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
      );
      setStrings(locale, flatten(strings));
      const reasons = [
        "required_asset_extract_failed",
        "required_asset_apply_failed",
        "required_assets_unmatched",
        "mod_target_unknown",
        "mod_parts_missing",
        "mod_platform_mismatch",
        "mod_unity_version_mismatch",
        "mod_release_mismatch",
        "failed",
      ];
      const h = await fixture();
      await h.analyze(reasons.map((reason, index) => ({ ...entry(`blocked-${index}`, "blocked"), reason })));
      for (const [index, reason] of reasons.entries()) {
        // (this fixture measures every character full width, so a long badge may wrap here; import_badge_ink measures
        // it)
        const { tree } = drawn(h, h.row(`blocked-${index}`)),
          badge = find(tree, "TimeLimit/Label_Locale_TimeLimit").widgets[0].text.replace(/\n/g, "");
        assert.equal(badge, `${strings.webui.import.state.blocked} - ${strings.webui.import.reason[reason]}`);
        assert.notEqual(badge, `${strings.webui.import.state.blocked} - ${strings.webui.import.reason.no_target}`);
        assert.equal(find(tree, "Label_Locale_Limit").widgets[0].text, "", "the reason is on the badge only");
        h.row(`blocked-${index}`).querySelector(".import-row-badge").click();
        await flush();
        const suffix = strings.webui.popup.withCode
          .replace("{message}", "")
          .replace("{code}", errorRegistry[reason].code);
        assert.ok(h.messages.at(-1).lines[0].endsWith(suffix), `${locale}: ${reason} Details reference`);
      }
      await h.analyze([entry("ready")]);
      await h.action("start").click();
      await flush();
      const detail = {
        code: "required_asset_apply_failed",
        params: { file: "model.bundle", name: "Body", error: "write failed" },
      };
      h.runs[0].resolve({
        results: [{ id: "ready", outcome: "failed", reason: "required_asset_apply_failed", error: detail }],
      });
      await flush();
      await h.page.results();
      await h.page.settled();
      const row = walk(h.dialog).find((element) => element.dataset.result);
      const note = find(drawn(h, row).tree, "Label_Locale_Limit").widgets[0].text;
      // the short reason, then the localized error text with its parameters; never the code or the raw parameters
      assert.equal(
        note,
        `${strings.webui.import.reason.required_asset_apply_failed} - ${filled(strings.webui.error.required_asset_apply_failed, detail.params)}`,
      );
      for (const value of Object.values(detail.params)) assert.ok(note.includes(value));
      assert.ok(!note.includes(detail.code) && !/[{}"]/.test(note));
      // they stay on the result for the error report
      assert.deepEqual(h.page.importState.state.results[0].error, detail);
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
      );
    }
  });
}

// --- the game's scrollbar on every scrolling area (UICharacterCollection/SeletControl/List/Scroll Bar) ---
const { scrollbarTrack } = await import("../../src/bmpt/web/js/ui/scrollbar.js");
const { DIALOG_AREA } = await import("../../src/bmpt/web/js/mods/batch-import.js");
const importCss = readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8");
const cssRule = (selector) =>
  importCss.match(new RegExp(`(?:^|\\n)${selector.replace(/[.]/g, "\\.")}\\s*\\{([^}]+)\\}`))[1];
// an area that overflows: what the browser would report
const overflow = (area, visible, total, top = 0) => {
  Object.assign(area, { clientHeight: visible, scrollHeight: total, scrollTop: top });
  return area;
};

test("the native bars are hidden on the list and the dialogs' area, and the dialog area's numbers are the stylesheet's", () => {
  for (const selector of [".import-list", ".import-dialog-content"]) {
    assert.match(cssRule(selector), /overflow-y:\s*auto/);
    assert.match(cssRule(selector), /scrollbar-width:\s*none/, `${selector} hides Firefox's and WebKit's bar`);
  }
  assert.match(
    importCss,
    /\.import-list::-webkit-scrollbar,\s*\.import-dialog-content::-webkit-scrollbar\s*\{\s*display:\s*none/,
  );
  const rule = cssRule(".import-dialog-content"),
    px = (name) => Number(rule.match(new RegExp(`(?:^|[\\s;])${name}:\\s*(\\d+)px`))[1]);
  assert.deepEqual([px("left"), px("top"), px("width"), px("height")], DIALOG_AREA);
});

test("the Batch Import list draws the game's scrollbar over its right edge, follows it and moves with the search box", async () => {
  const h = await fixture();
  await h.analyze();
  const panel = h.host.querySelector(".import-panel"),
    list = h.host.querySelector(".import-list");
  const bar = () => h.drawnBars.findLast((item) => item.parentNode === panel);
  assert.ok(bar(), "bound to the list");
  assert.deepEqual(
    h.layouts.UICharacterCollection,
    h.layoutSnapshot.UICharacterCollection,
    "the game's prefab is not mutated",
  );
  assert.deepEqual(bar().track, scrollbarTrack([26, 110, 1220, 506], S));
  assert.equal(bar().options.collection, h.layouts.UICharacterCollection);
  // the track's painted edge ends on the list's right edge, clear of the rows
  closeTo(bar().track[0] + 49 * S, 26 + 1220);
  assert.ok(26 + ROW_WIDTH < 26 + 1220 - 20 * S);
  // the content grows: the bar takes the area's own numbers, at its scroll position
  overflow(list, 414, 2000, 300);
  await list.dispatch("scroll");
  assert.deepEqual(bar().syncs.at(-1), [414, 2000, 300]);
  assert.equal(bar().hidden, false);
  overflow(list, 414, 414, 0);
  await list.dispatch("scroll");
  assert.equal(bar().hidden, true, "no bar without overflow");
  // the search box shortens the list: a bar of the new length replaces the old one
  const before = bar();
  await h.action("searchToggle").click();
  await h.page.settled();
  assert.deepEqual(bar().track, scrollbarTrack([26, 202, 1220, 414], S));
  assert.notEqual(bar(), before);
  assert.equal(before.parentNode, null, "the old bar is gone");
  assert.equal(panel.children.filter((item) => item.className.startsWith("scrollbar")).length, 1);
  await h.action("searchToggle").click();
  await h.page.settled();
  assert.deepEqual(bar().track, scrollbarTrack([26, 110, 1220, 506], S));
});

test("Advanced Options, Import State, Import Results and Assign Character each draw the game's scrollbar on their area", async () => {
  const h = await fixture();
  await h.analyze();
  const areaOf = () => h.dialog.querySelector(".import-dialog-content");
  const barOf = () => h.drawnBars.findLast((item) => item.parentNode?.parentNode === h.dialog);
  // Advanced Options: the area is the L frame's container (SPACE.xl each side)
  await h.page.openOptions();
  await h.page.settled();
  let area = areaOf(),
    bar = barOf();
  const body = OPTION_WIDTH * S,
    inner = container({ w: POPUP_FRAME.L.w, h: DIALOG_H, padding: [0, SPACE.xl] }).inner;
  assert.ok(bar && bar.parentNode.contains(area));
  assert.deepEqual(
    bar.track,
    scrollbarTrack([960 + (inner.x - POPUP_FRAME.L.w / 2) * S, DIALOG_AREA[1], inner.w * S, 640], S),
  );
  assert.equal(bar.options.className, "import-bar");
  overflow(area, 640, 1700, 120);
  await area.dispatch("scroll");
  assert.deepEqual(bar.syncs.at(-1), [640, 1700, 120]);
  await h.action("close", h.dialog).click();
  // Import State: a narrower body, the area follows it
  await h.action("filter").click();
  await flush();
  await h.page.settled();
  area = areaOf();
  bar = barOf();
  assert.deepEqual(bar.track, scrollbarTrack([960 - body / 2 - 16, DIALOG_AREA[1], body + 32, 640], S));
  overflow(area, 640, 900, 0);
  await area.dispatch("scroll");
  assert.deepEqual(bar.syncs.at(-1), [640, 900, 0]);
  await h.action("close", h.dialog).click();
  // Assign Character
  const unknown = { ...entry("unidentified", "blocked", "memorialLobby"), alt: null, reason: "mod_target_unknown" };
  await h.analyze([unknown]);
  await h.action("assignCharacter").click();
  await flush();
  await h.page.settled();
  area = areaOf();
  bar = barOf();
  // the L class's content box, as Advanced Options' (no dialog wider)
  assert.deepEqual(
    bar.track,
    scrollbarTrack([960 + (inner.x - POPUP_FRAME.L.w / 2) * S, DIALOG_AREA[1], inner.w * S, 640], S),
  );
  await h.action("close", h.dialog).click();
});

test("Import Results draws the game's scrollbar on its area", async () => {
  const h = await fixture();
  await h.analyze([entry("a"), entry("b")]);
  h.page.importState.checkAll(true);
  await h.action("start").click();
  await flush();
  h.runs[0].resolve({
    results: [
      { id: "a", outcome: "imported", reason: null, libraryId: "lib-a", applied: false },
      { id: "b", outcome: "imported", reason: null, libraryId: "lib-b", applied: false },
    ],
  });
  await flush();
  await h.page.settled();
  await h.page.results();
  const area = h.dialog.querySelector(".import-results"),
    bar = h.drawnBars.findLast((item) => item.parentNode?.parentNode === h.dialog);
  assert.ok(area && bar, "bound to the results");
  // the L class's content box
  const inner = container({ w: POPUP_FRAME.L.w, h: DIALOG_H, padding: [0, SPACE.xl] }).inner;
  assert.deepEqual(
    bar.track,
    scrollbarTrack([960 + (inner.x - POPUP_FRAME.L.w / 2) * S, DIALOG_AREA[1], inner.w * S, 640], S),
  );
  overflow(area, 640, 1400, 60);
  await area.dispatch("scroll");
  assert.deepEqual(bar.syncs.at(-1), [640, 1400, 60]);
  await h.action("ok", h.dialog).click();
});

test("Assign Character scrolls in one area: no scroller inside it, paging goes back to the top, the bar follows each page", async () => {
  const h = await fixture();
  const unknown = { ...entry("unidentified", "blocked", "memorialLobby"), alt: null, reason: "mod_target_unknown" };
  await h.analyze([unknown]);
  const original = catalog.students,
    many = [];
  // 60 students: three pages of 24 at most
  for (let i = 0; i < 60; i++)
    many.push({
      key: `s${i}`,
      alts: [
        {
          key: `s${i}`,
          customAliases: [],
          fileId: `s${i}_spr`,
          names: { en: { full: `Student ${String(i).padStart(2, "0")}` } },
        },
      ],
    });
  catalog.students = many;
  try {
    await h.action("assignCharacter").click();
    await flush();
    await h.page.settled();
    const area = h.dialog.querySelector(".import-dialog-content"),
      bar = h.drawnBars.findLast((item) => item.parentNode?.parentNode === h.dialog);
    for (const element of walk(area)) {
      assert.ok(
        !/overflow/i.test(Object.keys(element.style).join(" ")),
        `no nested scroller: ${element.className || element.tagName}`,
      );
      assert.equal(element.style.maxHeight, undefined);
    }
    const syncs = bar.syncs.length;
    overflow(area, 640, 1400, 500);
    await h.action("characterNext", h.dialog).click();
    await flush();
    assert.equal(area.scrollTop, 0, "the next page starts at the top");
    assert.ok(bar.syncs.length > syncs, "the bar follows the redrawn list");
    assert.deepEqual(bar.syncs.at(-1).slice(0, 2), [640, 1400]);
    area.scrollTop = 300;
    await h.action("characterPrevious", h.dialog).click();
    await flush();
    assert.equal(area.scrollTop, 0);
    await h.action("close", h.dialog).click();
  } finally {
    catalog.students = original;
  }
});

// --- Assign Character's page arrows are named by the pages they turn, not by their painted glyphs ---
test("Assign Character's previous and next page buttons are named in every language and keep their painted arrows", async () => {
  const unknown = { ...entry("unidentified", "blocked", "memorialLobby"), alt: null, reason: "mod_target_unknown" };
  try {
    for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"]) {
      const ui = JSON.parse(
        readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
      ).webui;
      setStrings(
        locale,
        flatten(JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"))),
      );
      const h = await fixture();
      await h.analyze([unknown]);
      await h.action("assignCharacter").click();
      await flush();
      await h.page.settled();
      const previous = h.action("characterPrevious", h.dialog),
        next = h.action("characterNext", h.dialog);
      assert.equal(previous.getAttribute("aria-label"), ui.thumbnail.previous, locale);
      assert.equal(next.getAttribute("aria-label"), ui.thumbnail.next, locale);
      assert.equal(previous.caption, "‹");
      assert.equal(next.caption, "›");
      await h.action("close", h.dialog).click();
    }
  } finally {
    setStrings(
      "en-US",
      flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
    );
  }
});

for (const locale of ["en-US", "th-TH", "zh-CN", "zh-TW", "ja-JP", "ko-KR"])
  test(`missing official bases use repair wording and partial results show their status in ${locale}`, async () => {
    const strings = JSON.parse(readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"));
    try {
      setStrings(locale, flatten(strings));
      const h = await fixture();
      await h.analyze([{ ...entry("blocked", "blocked"), reason: "official_unavailable" }]);
      const { tree } = drawn(h, h.row("blocked")),
        note = find(tree, "Label_Locale_Limit").widgets[0].text;
      // the repair guidance stays under the metadata; the badge gives the short reason
      for (const key of ["overwrittenTitle", "overwrittenNone", "repairGame", "repairThen"])
        assert.ok(note.includes(strings.webui.mods[key]), key);
      assert.equal(
        find(tree, "TimeLimit/Label_Locale_TimeLimit").widgets[0].text.replace(/\n/g, ""),
        `${strings.webui.import.state.blocked} - ${strings.webui.error.official_unavailable}`,
      );
      await h.analyze([entry("ready")]);
      await h.action("start").click();
      await flush();
      h.runs[0].resolve({
        results: [{ id: "ready", outcome: "imported", applied: true, incomplete: true, kept_current: true }],
      });
      await flush();
      await h.page.results();
      await h.page.settled();
      const row = walk(h.dialog).find((element) => element.dataset.result);
      const result = find(drawn(h, row).tree, "Label_Locale_Limit").widgets[0].text;
      assert.equal(result, `${strings.webui.mods.incomplete} - ${strings.webui.mods.keptCurrent}`);
      h.page.hide();
    } finally {
      setStrings(
        "en-US",
        flatten(JSON.parse(readFileSync(new URL("../../src/bmpt/locales/en-US.json", import.meta.url), "utf8"))),
      );
    }
  });

// Missing files use the shipped page and real session state; only its RPC boundary is replaced.
const missingEntry = (id, count = 1) => ({
  ...entry(id, "incomplete"),
  reason: null,
  missing: {
    unresolved: count ? 0 : 2,
    found: Array.from({ length: count }, (_, i) => ({
      path: `/fixtures/${id}-extra-${i}.bundle`,
      name: `${id}-extra-${i}.bundle`,
      size: 128,
    })),
  },
});
const resolveAnalysis = async (h, entries, revision) => {
  await flush();
  h.analyses.at(-1).resolve({ entries, revision, skipped: 0 });
  await flush();
  await h.page.settled();
  await flush();
};
const beginAnalysis = async (h, entries, revision = 1) => {
  const work = h.page.drop(entries.flatMap((entry) => entry.paths));
  await resolveAnalysis(h, entries, revision);
  await work;
};

test("one incomplete row prompts once; unrelated additions keep the decline; Recheck asks again", async () => {
  const h = await fixture(),
    a = missingEntry("a", 3);
  await beginAnalysis(h, [a]);
  assert.equal(h.messages.length, 1);
  assert.deepEqual(h.messages[0].lines, [
    "Other files in this folder:",
    ...a.missing.found.map((f) => `- ${f.name}`),
    "Possibly part of Saved Alias, Portrait. Add to the import list?",
  ]);
  assert.equal(h.messages[0].ok, "Add");
  assert.equal(h.messages[0].cancel, "Cancel");
  assert.equal(h.action("start").disabled, true);
  assert.equal(h.action("fillAll").hidden, false);
  assert.equal(h.row("a").querySelector("input").checked, false);
  assert.match(h.host.textContent, /Missing Files \(3\)/);
  assert.match(h.host.textContent, /1 Group Missing Files/);
  const add = h.page.drop(entry("b").paths);
  await resolveAnalysis(h, [a, entry("b")], 2);
  await add;
  assert.equal(h.messages.length, 1);
  await h.action("recheck").click();
  await resolveAnalysis(h, [a, entry("b")], 3);
  assert.equal(h.messages.length, 2);
  await h.action("filter").click();
  await h.page.settled();
  const incomplete = walk(h.dialog).find((el) => el.dataset.value === "incomplete");
  assert.ok(incomplete);
  await incomplete.click();
  await h.action("ok", h.dialog).click();
  await h.page.settled();
  assert.ok(h.row("a"));
  assert.equal(h.row("b"), undefined);
});

test("several incomplete rows prompt by themselves with one list confirmation and select and reveal the completed row", async () => {
  const h = await fixture(),
    a = missingEntry("a", 2),
    b = { ...missingEntry("b", 3), resourceType: "memorialLobby" };
  const revealed = [];
  El.prototype.scrollIntoView = function () {
    revealed.push(this.dataset.entry);
  };
  h.answers.push({ button: "ok" });
  await beginAnalysis(h, [a, b]);
  assert.equal(h.messages.length, 1);
  assert.equal(h.messages[0].title, "Complete All (2 Groups)");
  assert.deepEqual(h.messages[0].lines, ["- Saved Alias, Portrait (2)", "- Student b, Memorial Lobby (3)"]);
  const requested = h.analyses.at(-1).params.paths;
  assert.deepEqual(
    new Set(requested),
    new Set([...a.paths, ...b.paths, ...a.missing.found.map((f) => f.path), ...b.missing.found.map((f) => f.path)]),
  );
  const completed = {
    ...entry("a-complete"),
    alt: "a",
    paths: [...a.paths, ...a.missing.found.map((f) => f.path)],
  };
  await resolveAnalysis(
    h,
    [completed, { ...b, state: "ready", paths: [...b.paths, ...b.missing.found.map((f) => f.path)] }],
    2,
  );
  assert.equal(h.page.importState.state.selected, completed.id);
  assert.deepEqual(revealed, [completed.id]);
  assert.equal(h.page.importState.state.checked.has(completed.id), true);
  assert.equal(h.action("fillAll").hidden, true);
  delete El.prototype.scrollIntoView;
});

test("a declined list confirmation stays on Complete All; only rows not asked about yet prompt again", async () => {
  const h = await fixture(),
    a = missingEntry("a", 2),
    b = { ...missingEntry("b", 3), resourceType: "memorialLobby" };
  await beginAnalysis(h, [a, b]);
  assert.equal(h.messages.length, 1);
  assert.equal(h.analyses.length, 1);
  assert.equal(h.action("fillAll").hidden, false);
  assert.match(h.host.textContent, /2 Groups Missing Files/);
  const add = h.page.drop(entry("c").paths);
  await resolveAnalysis(h, [a, b, entry("c")], 2);
  await add;
  assert.equal(h.messages.length, 1);
  h.answers.push({ button: "ok" });
  await h.action("fillAll").click();
  await flush();
  assert.equal(h.messages.length, 2);
  assert.equal(h.messages[1].lines.length, 2);
  const requested = h.analyses.at(-1).params.paths;
  assert.ok([...a.missing.found, ...b.missing.found].every((file) => requested.includes(file.path)));
  await resolveAnalysis(h, [a, b, entry("c"), { ...missingEntry("d", 1), resourceType: "memorialLobby" }], 3);
  assert.equal(h.messages.length, 3);
  assert.match(h.messages[2].lines.at(-1), /Student d, Memorial Lobby/);
});

test("a row with nothing found opens the native picker in its own folder and adds the paths", async () => {
  const h = await fixture(),
    a = missingEntry("a", 0);
  await beginAnalysis(h, [a]);
  assert.equal(h.messages.length, 0);
  assert.equal(h.action("fillAll").hidden, true);
  assert.match(h.host.textContent.replace(/\s+/g, " "), /Missing Files \(2\), Not Found in Selected Folders/);
  h.picker(["/elsewhere/part.bundle"]);
  await h.action("chooseFiles").click();
  await flush();
  assert.deepEqual(h.calls.findLast((call) => call.method === "import.pick").params, {
    folder: false,
    recursive: false,
    directory: "/fixtures",
  });
  assert.deepEqual(h.analyses.at(-1).params.paths, [...a.paths, "/elsewhere/part.bundle"]);
  await resolveAnalysis(h, [{ ...a, state: "ready", paths: [...a.paths, "/elsewhere/part.bundle"] }], 2);
  assert.equal(h.page.importState.selected().length, 1);
});

test("Import takes the ticked complete rows and leaves missing rows available later in the session", async () => {
  const h = await fixture(),
    a = missingEntry("a", 0),
    b = entry("b");
  await beginAnalysis(h, [a, b]);
  const work = h.page.importState.start();
  await flush();
  assert.deepEqual(h.runs.at(-1).params.ids, ["b"]);
  h.runs.at(-1).resolve({ results: [{ id: "b", outcome: "imported", libraryId: "lib-b" }] });
  await work;
  await h.page.settled();
  assert.equal(h.page.importState.state.entries.find((e) => e.id === "a").state, "incomplete");
  assert.equal(h.page.importState.state.entries.find((e) => e.id === "b").state, "done");
  const add = h.page.drop(["/elsewhere/missing.bundle"]);
  await resolveAnalysis(
    h,
    [
      { ...a, state: "ready", paths: [...a.paths, "/elsewhere/missing.bundle"] },
      { ...b, state: "done" },
    ],
    2,
  );
  await add;
  assert.equal(h.page.importState.state.selected, "a");
  assert.equal(h.page.importState.state.checked.has("a"), true);
});

const selectedParts = (row, count) => {
  const paths = Array.from({ length: count }, (_, i) => `/fixtures/${row.id}-part-${i}.bundle`);
  return {
    ...row,
    paths,
    files: paths.map((path) => ({ path, size: 1024, target: path.split("/").at(-1) })),
    size: count * 1024,
  };
};
const completedEntry = (row, added, id = row.id) => {
  const paths = [...row.paths, ...added],
    result = {
      ...row,
      id,
      state: "ready",
      paths,
      files: paths.map((path) => ({ path, size: 1024, target: path.split("/").at(-1) })),
      size: paths.length * 1024,
    };
  delete result.missing;
  return result;
};

test("scenario 1: a complete portrait stays silent beside a memorial lobby with three files found", async () => {
  const h = await fixture(),
    memorialLobby = selectedParts({ ...missingEntry("b", 3), resourceType: "memorialLobby" }, 2);
  await beginAnalysis(h, [selectedParts(entry("a"), 4), memorialLobby]);
  assert.equal(h.messages.length, 1);
  assert.equal(h.messages[0].lines.length, 5);
  assert.match(h.messages[0].lines.at(-1), /Student b, Memorial Lobby/);
  assert.deepEqual(
    h.page.importState.selected().map((entry) => entry.id),
    ["a"],
  );
});

test("scenario 2: adding the one omitted 3D part completes and reveals the chibi", async () => {
  const h = await fixture(),
    partial = selectedParts({ ...missingEntry("b", 1), resourceType: "chibi" }, 3);
  h.answers.push({ button: "ok" });
  await beginAnalysis(h, [partial]);
  assert.equal(h.messages.length, 1);
  assert.match(h.messages[0].lines.at(-1), /Chibi/);
  assert.ok(h.analyses.at(-1).params.paths.includes(partial.missing.found[0].path));
  await resolveAnalysis(h, [completedEntry(partial, [partial.missing.found[0].path], "complete")], 2);
  assert.equal(h.page.importState.state.entries[0].files.length, 4);
  assert.equal(h.page.importState.state.selected, "complete");
  assert.equal(h.page.importState.selected().length, 1);
});

test("scenario 3: a 25-row pack fills three rows, later supplies one, imports 24 and retains one", async () => {
  const h = await fixture();
  let rows = Array.from({ length: 25 }, (_, i) =>
    i < 3 ? missingEntry(`pack-${i}`, i === 2 ? 2 : 1) : i < 5 ? missingEntry(`pack-${i}`, 0) : entry(`pack-${i}`),
  );
  rows = rows.map((row) => ({
    ...row,
    paths: Array.from({ length: 5 }, (_, i) => `/pack/${row.id}-${i}.bundle`),
    files: Array.from({ length: 5 }, (_, i) => ({ path: `/pack/${row.id}-${i}.bundle`, size: 128, target: null })),
  }));
  await beginAnalysis(h, rows);
  assert.equal(h.page.importState.state.entries.length, 25);
  assert.equal(h.page.importState.selected().length, 20);
  assert.equal(h.messages.length, 1);
  assert.equal(h.messages[0].lines.length, 3);
  assert.equal(h.action("fillAll").caption, "Complete All (3 Groups)");
  h.answers.push({ button: "ok" });
  await h.action("fillAll").click();
  await flush();
  assert.equal(h.messages[1].lines.length, 3);
  rows = rows.map((row, i) =>
    i < 3 ? { ...row, state: "ready", paths: [...row.paths, ...row.missing.found.map((f) => f.path)] } : row,
  );
  await resolveAnalysis(h, rows, 2);
  assert.equal(h.page.importState.selected().length, 23);
  assert.equal(h.action("fillAll").hidden, true);
  const add = h.page.drop(["/elsewhere/missing.bundle"]);
  rows[3] = { ...rows[3], state: "ready", paths: [...rows[3].paths, "/elsewhere/missing.bundle"] };
  await resolveAnalysis(h, rows, 3);
  await add;
  assert.equal(h.page.importState.state.selected, rows[3].id);
  const importing = h.page.importState.start();
  await flush();
  assert.equal(h.runs.at(-1).params.ids.length, 24);
  h.runs.at(-1).resolve({ results: h.runs.at(-1).params.ids.map((id) => ({ id, outcome: "imported" })) });
  await importing;
  await h.page.settled();
  assert.deepEqual(
    h.page.importState.state.entries.filter((entry) => entry.state === "incomplete").map((entry) => entry.id),
    ["pack-4"],
  );
  assert.equal(h.page.importState.state.entries.filter((entry) => entry.state === "done").length, 24);
});

test("scenario 4: a later folder supplies the chibi and adds another student's portrait", async () => {
  const h = await fixture(),
    partial = selectedParts({ ...missingEntry("b", 0), resourceType: "chibi" }, 3);
  await beginAnalysis(h, [partial]);
  assert.equal(h.messages.length, 0);
  const add = h.page.drop(["/download-b"]);
  await resolveAnalysis(h, [completedEntry(partial, ["/download-b/model.bundle"]), selectedParts(entry("a"), 4)], 2);
  await add;
  assert.ok(h.page.importState.state.entries.every((entry) => entry.files.length === 4));
  assert.equal(h.page.importState.state.entries.length, 2);
  assert.equal(h.page.importState.selected().length, 2);
  assert.equal(h.page.importState.state.selected, "b");
  assert.equal(h.messages.length, 0);
});

test("row picker folders preserve POSIX and Windows drive roots", () => {
  assert.equal(sourceFolder("/part.bundle"), "/");
  assert.equal(sourceFolder("/incoming/part.bundle"), "/incoming");
  assert.equal(sourceFolder(String.raw`C:\part.bundle`), "C:\\");
  assert.equal(sourceFolder(String.raw`C:\incoming\part.bundle`), String.raw`C:\incoming`);
});

test("completing a row already present in the library still selects and reveals it", async () => {
  const h = await fixture(),
    partial = missingEntry("b", 0),
    revealed = [];
  El.prototype.scrollIntoView = function () {
    revealed.push(this.dataset.entry);
  };
  try {
    await beginAnalysis(h, [partial]);
    const add = h.page.drop(["/elsewhere/known.bundle"]);
    await resolveAnalysis(
      h,
      [{ ...completedEntry(partial, ["/elsewhere/known.bundle"], "known"), state: "library" }],
      2,
    );
    await add;
    assert.equal(h.page.importState.state.selected, "known");
    assert.deepEqual(revealed, ["known"]);
    assert.equal(h.page.importState.state.checked.size, 0);
  } finally {
    delete El.prototype.scrollIntoView;
  }
});
