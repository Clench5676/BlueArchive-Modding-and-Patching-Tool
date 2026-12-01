import { alignBaseline, publishAligned } from "../../src/bmpt/web/js/app/loading-baseline.js";
import { fitLine, modLine } from "../../src/bmpt/web/js/core/job-progress.js";
import {
  loadingLabel,
  loadingLetterSprites,
  loadingInkLine,
  alphaBounds,
} from "../../src/bmpt/web/js/ui/ngui-label.js";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { flat } from "./helpers/source-text.mjs";
import { test } from "node:test";

const source = readFileSync(new URL("../../src/bmpt/web/js/app/loading.js", import.meta.url), "utf8");
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  return { promise, resolve, reject };
};
const flush = async () => {
  for (let i = 0; i < 20; i++) await Promise.resolve();
};
let seq = 0;

class El {
  constructor() {
    this.children = [];
    this.parentNode = null;
    this.attrs = {};
    this.style = {};
    this.className = "";
    this.classList = {
      add: (...names) => {
        this.className = [...new Set([...this.className.split(" "), ...names])].join(" ").trim();
      },
      remove: (...names) => {
        this.className = this.className
          .split(" ")
          .filter((n) => !names.includes(n))
          .join(" ");
      },
      replace: (a, b) => {
        this.classList.remove(a);
        this.classList.add(b);
      },
      contains: (name) => this.className.split(" ").includes(name),
    };
  }
  get childNodes() {
    return [...this.children];
  }
  get textContent() {
    return (this._text || "") + this.children.map((el) => el.textContent).join("");
  }
  set textContent(value) {
    this.replaceChildren();
    this._text = String(value);
  }
  get isConnected() {
    return !!this.parentNode;
  }
  get firstChild() {
    return this.children[0];
  }
  appendChild(el) {
    el.remove();
    this.children.push(el);
    el.parentNode = this;
    return el;
  }
  remove() {
    if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((el) => el !== this);
    this.parentNode = null;
  }
  replaceChildren(...children) {
    this._text = "";
    for (const el of [...this.children]) el.remove();
    for (const el of children) this.appendChild(el);
  }
  set innerHTML(html) {
    this.replaceChildren();
    if (html.includes('class="loading-back"')) {
      for (const name of ["loading-back", "loading-ind"]) {
        const el = new El();
        el.className = name;
        this.appendChild(el);
      }
    } else if (html.includes('class="loading-fallback"') || html.includes('class="loading-plain"')) {
      const fallback = new El();
      fallback.className = html.includes('class="loading-plain"') ? "loading-plain" : "loading-fallback";
      this.appendChild(fallback);
      const span = new El();
      span.tagName = "span";
      fallback.appendChild(span);
      for (let i = 0; i < (fallback.className === "loading-plain" ? 0 : 3); i++) {
        const dot = new El();
        dot.tagName = "i";
        fallback.appendChild(dot);
      }
    }
  }
  querySelectorAll(selector) {
    return this.children.flatMap((el) => [
      ...(selector === ".ngui" && el.classList.contains("ngui") ? [el] : []),
      ...el.querySelectorAll(selector),
    ]);
  }
  addEventListener() {}
  setAttribute(k, v) {
    this.attrs[k] = v;
  }
  removeAttribute(k) {
    delete this.attrs[k];
  }
  querySelector(selector) {
    const [first, ...rest] = selector.split(" ");
    for (const el of this.children) {
      if (first.startsWith(".") ? el.classList.contains(first.slice(1)) : el.tagName === first) {
        if (!rest.length) return el;
        const found = el.querySelector(rest.join(" "));
        if (found) return found;
      }
      const found = el.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
}

async function harness({
  labelFailure = null,
  labelGate = null,
  locale = "en-US",
  translated = true,
  render = "ready",
  decoded = true,
  boot = false,
  consent = true,
  uiCached = false,
  infoReady = true,
  edges = false,
  prefabLabels = false,
} = {}) {
  const stage = new El(),
    sprites = deferred(),
    timers = new Map(),
    assets = [],
    drawn = [];
  const gradient = {
    name: "Bg",
    pos: [234, -180],
    scale: [1, 1],
    children: [],
    widgets: [{ sprite: "Common_Bg_Gradation_5px", color: "#032650/0.90", w_: 348, h_: 540, pivot: 1 }],
  };
  stage.getBoundingClientRect = () => ({ top: 0, width: 1920 });
  let now = 0,
    timerId = 0;
  let localized = translated;
  const strings = JSON.parse(
    readFileSync(new URL(`../../src/bmpt/locales/${locale}.json`, import.meta.url), "utf8"),
  ).webui;
  const T = (key, vars = {}) =>
    localized
      ? (key.split(".").reduce((o, k) => o?.[k], strings) || key).replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "")
      : key;
  const initial = boot ? stage.appendChild(new El()) : null;
  if (initial) {
    initial.id = "loading-boot";
    initial.className = `loading full on${consent && uiCached ? "" : " neutral"}`;
    initial.innerHTML = '<div class="loading-back"></div><div class="loading-ind"></div>';
    initial.querySelector(".loading-ind").innerHTML =
      consent && uiCached ? "" : '<div class="loading-plain"><span></span></div>';
  }
  const d = {
    document: {
      createElement: () => new El(),
      getElementById: (id) =>
        id === "stage" ? stage : id === "loading-boot" && initial?.isConnected && initial.id ? initial : null,
    },
    performance: { now: () => now },
    getComputedStyle: () => ({ opacity: "1" }),
    setTimeout: (fn, ms) => {
      const id = ++timerId;
      timers.set(id, { at: now + ms, fn });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
    requestAnimationFrame: (fn) => fn(),
    Popup: { allowsInput: () => false, deferWhile: () => {} },
    T,
    S: 1,
    loadingLabel,
    loadingLetterSprites,
    loadingInkLine,
    alphaBounds,
    modLine,
    fitLine,
    domBaseline: () => 1028.75,
    alignBaseline: (el, line) => alignBaseline(el, line, stage, () => 1028.75 + (el.baselineShift || 0)),
    publishAligned: (host, next, line) =>
      labelFailure !== "alignment" &&
      publishAligned(host, next, line, stage, () => 1028.75 + (next.baselineShift || 0)),
    NGUI: {
      find: (_tree, path) => (edges && path.endsWith("CharCombatStyleAniwidget/Bg") ? gradient : null),
      init: () => {
        assets.push("indexes");
        return sprites.promise;
      },
      layout: async (name) => {
        assets.push(name);
        if (name === "UICharacterDetail" && labelFailure === "layout") throw new Error("Missing label style");
        return prefabLabels && name === "UIRepeater"
          ? {
              name: "UIRepeater",
              active: true,
              pos: [0, 0],
              scale: [1, 1],
              widgets: [],
              children: [
                {
                  name: "Loading",
                  active: true,
                  pos: [900, -600],
                  scale: [1, 1],
                  children: [],
                  widgets: [
                    {
                      text: "Now Loading",
                      fontSize: 46,
                      w_: 300,
                      h_: 70,
                      pivot: 4,
                      effect: 2,
                      color: "#ffffff/1.00",
                      effectColor: "#123456/0.90",
                      effectDistance: [2, -3],
                    },
                  ],
                },
              ],
            }
          : {};
      },
      decoded: async () => decoded,
      render: async (tree, host) => {
        drawn.push(tree);
        if (tree.name === "Progress" && labelFailure === "render") throw new Error("Label rendering failed");
        if (tree.name === "Progress" && labelGate) await labelGate.promise;
        if (render === "reject") throw new Error("Missing atlas");
        if (render === "empty") return;
        const el = new El();
        el.className = "ngui";
        if (tree.name === "Progress") el.textContent = tree.widgets[0].text;
        if (render === "ready") el.style.backgroundImage = 'url("sprite.png")';
        host.appendChild(el);
      },
    },
  };
  globalThis.loadingDeps = d;
  const code = `const {document,performance,setTimeout,clearTimeout,requestAnimationFrame,getComputedStyle,NGUI,Popup,T,S,loadingLabel,loadingLetterSprites,loadingInkLine,alphaBounds,alignBaseline,domBaseline,publishAligned,modLine,fitLine,freezeShown = () => {}} = globalThis.loadingDeps;\n${source.replace(/^import [^;]*;$/gm, "")}\n// ${seq++}`;
  const loading = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
  if (infoReady) loading.init({ consent, uiCached, gameFound: true });
  const advance = async (ms) => {
    now += ms;
    for (const [id, timer] of [...timers])
      if (timer.at <= now) {
        timers.delete(id);
        timer.fn();
      }
    await flush();
  };
  return {
    loading,
    stage,
    sprites,
    advance,
    initial,
    assets,
    drawn,
    gradient,
    T,
    translate: () => {
      localized = true;
      loading.relabel();
    },
  };
}

for (const mode of ["wait", "scene"])
  test(`writer progress survives ${mode} navigation and the sprite upgrade`, async () => {
    const h = await harness(),
      writer = deferred(),
      page = deferred();
    let progress;
    const job = h.loading.task(async (update) => {
      progress = update;
      await writer.promise;
    });
    const indicator = h.stage.children[0],
      detail = indicator.querySelector(".loading-progress");
    progress({ label: "Applying: first.bundle", current: 1, total: 3 });
    const navigation =
      mode === "wait"
        ? h.loading.wait(page.promise)
        : h.loading.scene(async (covered) => {
            await covered;
            return page.promise;
          });
    await h.advance(300);
    assert.equal(h.stage.children.length, 2);
    page.resolve();
    await flush();
    await h.advance(500);
    await h.advance(300);
    await navigation;
    assert.equal(indicator.isConnected, true);
    assert.equal(indicator.classList.contains("out"), false);
    progress({ label: "Applying: second.bundle", current: 2, total: 3 });
    assert.equal(detail.textContent, "Applying: second.bundle (2/3)");
    h.sprites.resolve();
    await flush();
    assert.ok(indicator.querySelector(".loading-repeater"));
    assert.equal(detail.textContent, "Applying: second.bundle (2/3)");
    writer.resolve();
    await flush();
    await h.advance(300);
    await job;
    assert.equal(h.stage.children.length, 0);
  });

test("automatic popup readiness includes independent writer progress and navigation", async () => {
  const h = await harness(),
    writer = deferred(),
    page = deferred();
  assert.equal(h.loading.busy(), false);
  const job = h.loading.task(() => writer.promise);
  assert.equal(h.loading.active(), false, "writer progress has a separate lifetime");
  assert.equal(h.loading.busy(), true);
  const navigation = h.loading.scene(() => page.promise);
  page.resolve();
  await flush();
  await h.advance(300);
  await navigation;
  assert.equal(h.loading.busy(), true, "navigation cannot release the writer's blocker");
  writer.resolve();
  await flush();
  await h.advance(300);
  await job;
  assert.equal(h.loading.busy(), false);
});

test("automatic popups wait for work before its indicator appears and after its display cap", async () => {
  const h = await harness(),
    work = deferred();
  const waiting = h.loading.wait(work.promise, { cap: 1000 });
  assert.equal(h.loading.active(), false, "the indicator's initial delay");
  assert.equal(h.loading.busy(), true);
  await h.advance(300);
  assert.equal(h.loading.active(), true);
  await h.advance(1000);
  await waiting;
  await h.advance(300);
  assert.equal(h.loading.active(), false, "the indicator has reached its display cap");
  assert.equal(h.loading.busy(), true, "the job continues past that cap");
  work.resolve();
  await flush();
  assert.equal(h.loading.busy(), false);
});

test("a newer writer finishing does not release an older job's automatic popup blocker", async () => {
  const h = await harness(),
    first = deferred(),
    second = deferred();
  const older = h.loading.task(() => first.promise);
  const newer = h.loading.task(() => second.promise);
  second.resolve();
  await flush();
  await h.advance(300);
  await newer;
  assert.equal(h.loading.active(), false);
  assert.equal(h.loading.busy(), true);
  first.resolve();
  await older;
  assert.equal(h.loading.busy(), false);
});

test("a writer finishing cannot close a running scene, and its late progress is ignored", async () => {
  const h = await harness(),
    writer = deferred(),
    page = deferred();
  let progress;
  const job = h.loading.task(async (update) => {
    progress = update;
    await writer.promise;
  });
  const indicator = h.stage.children[0];
  const navigation = h.loading.scene(async (covered) => {
    await covered;
    return page.promise;
  });
  await flush();
  writer.resolve();
  await flush();
  await h.advance(300);
  await job;
  progress({ label: "late.bundle", current: 3, total: 3 });
  assert.equal(indicator.isConnected, false);
  assert.equal(h.loading.covering(), false);
  page.resolve();
  await flush();
  await h.advance(300);
  await navigation;
  assert.equal(h.stage.children.length, 0);
});

test("a slow scene stays covered and cannot end writer progress", async () => {
  const h = await harness(),
    writer = deferred();
  let progress;
  const job = h.loading.task(async (update) => {
    progress = update;
    await writer.promise;
  });
  const rejected = assert.rejects(job, /upload refused/);
  const indicator = h.stage.children[0];
  const page = deferred();
  const navigation = h.loading.scene(() => page.promise);
  await flush();
  await h.advance(15000);
  await h.advance(300);
  assert.equal(h.loading.covering(), false, "a slow scene never reveals partial content");
  progress({ label: "Applying: third.bundle", current: 3, total: 3 });
  assert.equal(indicator.querySelector(".loading-progress").textContent, "Applying: third.bundle (3/3)");
  assert.equal(indicator.classList.contains("out"), false);
  writer.reject(new Error("upload refused"));
  await flush();
  await h.advance(300);
  await rejected;
  assert.equal(h.loading.covering(), false);
  page.resolve();
  await flush();
  await h.advance(300);
  await navigation;
  assert.equal(h.stage.children.length, 0);
});

test("a cancelled scene hands its cover to the newer navigation", async () => {
  const h = await harness(),
    cancelled = deferred(),
    next = deferred();
  const first = h.loading.scene(() => new Promise(() => {}), { until: cancelled.promise });
  await flush();
  const second = h.loading.scene(() => next.promise);
  cancelled.resolve();
  await flush();
  await first;
  assert.equal(h.loading.covering(), false);
  assert.equal(h.stage.children.length, 1);
  next.resolve();
  await flush();
  await h.advance(300);
  await second;
  assert.equal(h.stage.children.length, 0);
});

test("writer progress keeps Loading in the right corner", () => {
  const css = flat(readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8"));
  assert.match(css, /\.loading-fallback \{[^}]*right: 84px/);
  assert.doesNotMatch(css, /with-progress \.loading-(?:fallback|ind)\s*\{/);
  assert.match(css, /\.loading-progress \{[^}]*left: 84px/);
});

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR"])
  test(`action labels and counts in ${locale}`, async () => {
    const h = await harness({ locale, consent: false }),
      work = deferred();
    let update;
    const label = h.T("progress.repair", { name: "portrait.bundle" });
    const pending = h.loading.task(
      (report) => {
        update = report;
        return work.promise;
      },
      { label },
    );
    const indicator = h.stage.children[0],
      detail = indicator.querySelector(".loading-progress");
    assert.equal(detail.textContent, label, "the initial label names the action before any callback");
    assert.equal(indicator.attrs["aria-label"], label);
    update({ label: "", current: 0, total: 2 });
    assert.equal(detail.textContent, h.T("progress.count", { label, current: 0, total: 2 }));
    for (const action of [
      "add",
      "process",
      "apply",
      "restore",
      "repair",
      "remap",
      "delete",
      "extract",
      "compatibility",
      "download",
    ]) {
      const named = h.T(`progress.${action}`, { name: "portrait.bundle" });
      assert.ok(named.includes("portrait.bundle") && !named.includes("progress."));
      update({ label: named, current: 1, total: 2 });
      const counted = h.T("progress.count", { label: named, current: 1, total: 2 });
      assert.equal(detail.textContent, counted);
      assert.equal(indicator.attrs["aria-label"], counted);
      update({ label: named, current: 7, total: 0 });
      assert.equal(detail.textContent, named, "unknown totals have no fraction");
    }
    for (const action of ["check", "clear"]) {
      const text = h.T(`progress.${action}`);
      assert.equal(h.loading.progressText({}, text), text);
      assert.equal(
        h.loading.progressText({ current: 1, total: 2 }, text),
        h.T("progress.count", { label: text, current: 1, total: 2 }),
      );
    }
    const generic = h.T("progress.process", { name: h.T("progress.mods") });
    assert.equal(h.loading.progressText(), generic);
    assert.equal(h.loading.progressText({ label: "", total: 0 }), generic);
    work.resolve();
    await flush();
    await h.advance(300);
    await pending;
  });

for (const locale of ["en-US", "zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH"])
  test(`a task's percentage follows its count, grows and starts again per item in ${locale}`, async () => {
    const h = await harness({ locale, consent: false }),
      work = deferred();
    let update;
    const pending = h.loading.task((report) => {
      update = report;
      return work.promise;
    });
    const detail = h.stage.children[0].querySelector(".loading-progress");
    const count = (current, total) => h.loading.progressText({ current, total });
    const percent = (n) => h.T("progress.percent", { percent: n });
    update({ current: 0, total: 2 });
    assert.equal(detail.textContent, count(0, 2), "no fraction, no percentage");
    update({ current: 0, total: 2, fraction: 0.375 });
    assert.equal(detail.textContent, `${count(0, 2)} ${percent(37)}`);
    update({ current: 0, total: 2, fraction: 0.2 });
    assert.equal(detail.textContent, `${count(0, 2)} ${percent(37)}`, "it never goes back within an item");
    update({ current: 0, total: 2, fraction: 1 });
    assert.equal(detail.textContent, `${count(0, 2)} ${percent(99)}`, "never 100 % while the item runs");
    update({ current: 1, total: 2 });
    assert.equal(detail.textContent, count(1, 2), "the next item starts without one");
    update({ current: 1, total: 2, fraction: 0.05 });
    assert.equal(detail.textContent, `${count(1, 2)} ${percent(5)}`);
    assert.equal(h.loading.progressText({ label: "x", fraction: 0.5 }), `x ${percent(50)}`);
    work.resolve();
    await flush();
    await h.advance(300);
    await pending;
  });

test("locale arrival relabels task progress and its accessible label", async () => {
  const h = await harness({ translated: false, consent: false }),
    work = deferred();
  const pending = h.loading.task(() => work.promise);
  h.translate();
  const indicator = h.stage.children[0];
  assert.equal(indicator.querySelector(".loading-progress").textContent, "Processing: Mods");
  assert.equal(indicator.attrs["aria-label"], "Processing: Mods");
  work.resolve();
  await flush();
  await h.advance(300);
  await pending;
});

test("the initial cover measures the fallback and sprite portions through reveal", async () => {
  const h = await harness(),
    page = deferred();
  const boot = h.loading.scene(() => page.promise, { opaque: true });
  await flush();
  await h.advance(200);
  h.sprites.resolve();
  await flush();
  await h.advance(700);
  page.resolve();
  await flush();
  await h.advance(300);
  await boot;
  assert.deepEqual(h.loading.timings(), { "fallback-loading": 200, "sprite-loading": 1000 });
});

test("the stage stays hidden at its default scale until the first fit, so the start screen is black", async () => {
  const css = flat(readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8"));
  assert.match(css, /\.stage \{[^}]*scale\(var\(--scale, 0?\.5\)\)[^}]*visibility: hidden;/);
  const old = Object.fromEntries(
    ["document", "innerWidth", "innerHeight", "bamtHeaderGeometry"].map((k) => [k, globalThis[k]]),
  );
  globalThis.document = { createElement: () => ({ getContext: () => ({}) }) };
  const { fitStage } = await import("../../src/bmpt/web/js/core/util.js");
  const style = {
    setProperty(key, value) {
      this[key] = value;
    },
    removeProperty(key) {
      delete this[key];
    },
  };
  const stage = { style, getBoundingClientRect: () => ({ left: 0, top: 0, width: 1600, height: 900 }) };
  try {
    Object.assign(globalThis, {
      innerWidth: 1600,
      innerHeight: 900,
      bamtHeaderGeometry: null,
      document: { getElementById: () => stage, querySelector: () => null },
    });
    assert.equal(style.visibility, undefined);
    fitStage();
    assert.equal(style.visibility, "visible");
  } finally {
    Object.assign(globalThis, old);
  }
});

for (const mode of ["scene", "wait", "task"])
  test(`${mode} waits for the real prefab without a substitute after consent`, async () => {
    const h = await harness(),
      work = deferred();
    const pending =
      mode === "scene"
        ? h.loading.scene(() => work.promise)
        : mode === "wait"
          ? h.loading.wait(work.promise)
          : h.loading.task(() => work.promise);
    await h.advance(300);
    const indicator = h.stage.children[0];
    assert.equal(indicator.querySelector(".loading-plain"), null);
    assert.equal(indicator.querySelector(".loading-fallback"), null);
    assert.equal(indicator.classList.contains("neutral"), false);
    assert.equal(indicator.attrs["aria-label"], mode === "task" ? "Processing: Mods" : "Reading game files");
    h.sprites.resolve();
    await flush();
    assert.ok(indicator.querySelector(".loading-repeater"));
    assert.equal(indicator.querySelector(".loading-plain"), null);
    assert.equal(indicator.classList.contains("neutral"), false);
    work.resolve();
    await flush();
    await h.advance(500);
    await h.advance(300);
    await pending;
  });

for (const failure of ["indexes", "reject", "empty", "blank", "decode"])
  test(`consented ${failure} failures never revive a substitute loading style`, async () => {
    const h = await harness({
        render: ["indexes", "decode"].includes(failure) ? "ready" : failure,
        decoded: failure !== "decode",
      }),
      work = deferred();
    const pending = h.loading.scene(() => work.promise);
    await flush();
    if (failure === "indexes") h.sprites.reject(new Error("No game assets"));
    else h.sprites.resolve();
    await flush();
    assert.equal(h.stage.children[0].querySelector(".loading-plain"), null);
    assert.equal(h.stage.children[0].querySelector(".loading-fallback"), null);
    assert.equal(h.stage.children[0].querySelector(".loading-repeater"), null);
    work.resolve();
    await flush();
    await h.advance(300);
    await pending;
  });

test("boot adopts the neutral indicator and relabels it when locale strings arrive", async () => {
  const h = await harness({ boot: true, translated: false, consent: false }),
    work = deferred();
  const fallback = h.initial.querySelector(".loading-plain");
  const pending = h.loading.scene(() => work.promise, { opaque: true });
  await flush();
  assert.equal(h.stage.children.length, 1);
  assert.equal(h.initial.querySelector(".loading-plain"), fallback, "adoption keeps the neutral indicator");
  assert.equal(fallback.querySelector("span").textContent, "");
  h.translate();
  assert.equal(fallback.querySelector("span").textContent, "Loading");
  assert.equal(h.initial.attrs["aria-label"], "Reading game files");
  work.resolve();
  await flush();
  await h.advance(300);
  await pending;
});

test("the initial document uses a neutral system style before modules and locale strings arrive", () => {
  const html = readFileSync(new URL("../../src/bmpt/web/index.html", import.meta.url), "utf8");
  const css = flat(readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8"));
  assert.match(html, /class="loading full on neutral" id="loading-boot"/);
  assert.match(html, /id="loading-boot"[\s\S]*?class="loading-plain"><span><\/span>/);
  const fallback = flat(readFileSync(new URL("../../src/bmpt/web/css/fallback.css", import.meta.url), "utf8"));
  assert.match(fallback, /\.loading-plain \{[^}]*system-ui, sans-serif/);
  assert.match(
    fallback,
    /\.loading\.neutral \.loading-back \{ background: #000 !important; \}/,
    "the boot cover is black, never a light backdrop",
  );
  assert.match(
    css,
    /\.loading-fallback \{[^}]*bottom: 44px[^}]*color: #8de4ff[^}]*italic var\(--w\) 44px \/ 1 var\(--font\)[^}]*text-stroke: 1px #fff/,
  );
});

for (const mode of ["scene", "wait", "task"])
  test(`${mode} reads no loading game assets without consent, then upgrades when consent is granted`, async () => {
    const h = await harness({ consent: false }),
      work = deferred();
    h.sprites.resolve();
    const pending =
      mode === "scene"
        ? h.loading.scene(() => work.promise)
        : mode === "wait"
          ? h.loading.wait(work.promise)
          : h.loading.task(() => work.promise);
    await h.advance(300);
    const indicator = h.stage.children[0];
    assert.ok(indicator.querySelector(".loading-plain"));
    assert.deepEqual(h.assets, [], "no game layout, indexes or sprites requested");
    assert.equal(indicator.querySelector(".loading-fallback"), null);
    assert.equal(indicator.querySelector(".loading-repeater"), null);
    work.resolve();
    await flush();
    await h.advance(500);
    await h.advance(300);
    await pending;
  });

for (const mode of ["scene", "wait", "task"])
  test(`${mode} uses the stylized indicator on every cover after assets are cached`, async () => {
    const h = await harness({ consent: false }),
      first = deferred();
    const boot = h.loading.scene(() => first.promise);
    await flush();
    h.sprites.resolve();
    await flush();
    assert.ok(h.stage.children[0].querySelector(".loading-plain"), "in-memory UI alone is not consent");
    h.loading.init({ consent: true, gameFound: true });
    await flush();
    assert.ok(h.stage.children[0].querySelector(".loading-repeater"), "consent upgrades the existing cover");
    first.resolve();
    await flush();
    await h.advance(300);
    await boot;
    const work = deferred();
    const pending =
      mode === "scene"
        ? h.loading.scene(() => work.promise)
        : mode === "wait"
          ? h.loading.wait(work.promise)
          : h.loading.task(() => work.promise);
    await h.advance(300);
    const indicator = h.stage.children[0];
    assert.equal(indicator.querySelector(".loading-plain"), null);
    assert.equal(indicator.classList.contains("neutral"), false);
    assert.ok(indicator.querySelector(".loading-repeater"));
    work.resolve();
    await flush();
    await h.advance(500);
    await h.advance(300);
    await pending;
  });

for (const mode of ["scene", "wait", "task"])
  test(`${mode} starts stylized with an existing consented cache`, async () => {
    const h = await harness({ uiCached: true }),
      work = deferred();
    const pending =
      mode === "scene"
        ? h.loading.scene(() => work.promise)
        : mode === "wait"
          ? h.loading.wait(work.promise)
          : h.loading.task(() => work.promise);
    await h.advance(300);
    const indicator = h.stage.children[0];
    assert.equal(
      indicator.querySelector(".loading-fallback"),
      null,
      "cached sprites never show a substitute while decoding",
    );
    assert.equal(indicator.classList.contains("neutral"), false);
    h.sprites.resolve();
    await flush();
    assert.ok(indicator.querySelector(".loading-repeater"));
    work.resolve();
    await flush();
    await h.advance(500);
    await h.advance(300);
    await pending;
  });

test("withdrawn consent keeps a late sprite reply out of the neutral cover", async () => {
  const h = await harness({ uiCached: true }),
    work = deferred();
  const pending = h.loading.scene(() => work.promise);
  await flush();
  h.loading.init({ consent: false, gameFound: true, uiCached: true });
  h.sprites.resolve();
  await flush();
  const indicator = h.stage.children[0];
  assert.ok(indicator.querySelector(".loading-plain"));
  assert.ok(indicator.classList.contains("neutral"));
  assert.equal(indicator.querySelector(".loading-repeater"), null);
  work.resolve();
  await flush();
  await h.advance(300);
  await pending;
});

test("a cached boot stays stylized before app.info arrives", async () => {
  const h = await harness({ boot: true, uiCached: true, infoReady: false }),
    work = deferred();
  const pending = h.loading.scene(() => work.promise, { opaque: true });
  await flush();
  assert.equal(h.initial.querySelector(".loading-fallback"), null);
  assert.equal(h.initial.classList.contains("neutral"), false);
  h.sprites.resolve();
  await flush();
  assert.ok(h.initial.querySelector(".loading-repeater"));
  work.resolve();
  await flush();
  await h.advance(300);
  await pending;
});

test("in-page holds use the prefab gradient on every edge, Now Loading and live left progress", async () => {
  const h = await harness({ edges: true, uiCached: true }),
    job = deferred(),
    left = deferred();
  let text = "Analyzing 3 / 12";
  const done = h.loading.hold(() => job.promise, { until: left.promise, all: true, progress: () => text });
  await flush();
  const overlay = h.stage.children[0];
  assert.equal(h.loading.covering(), false);
  assert.equal(h.loading.held(), true);
  assert.ok(overlay.classList.contains("indicator"));
  assert.equal(overlay.querySelector(".loading-progress").textContent, text);
  assert.equal(overlay.querySelector(".loading-fallback"), null);
  const snapshot = structuredClone(h.gradient);
  h.sprites.resolve();
  await flush();
  await flush();
  const edges = h.drawn.filter((tree) => ["Bottom", "Top", "Left", "Right"].includes(tree.name));
  assert.equal(edges.length, 4);
  assert.ok(
    edges.every(
      (tree) => tree.widgets[0].sprite === h.gradient.widgets[0].sprite && tree.widgets[0].color === "#032650/0.54",
    ),
  );
  assert.ok(
    edges.every((tree) => tree.widgets[0].flip === 2),
    "the dark side faces the window edge",
  );
  assert.deepEqual(
    edges.map((tree) => tree.widgets[0].h_),
    [260, 260, 150, 150],
  );
  const bands = overlay.children.filter((el) => el.className === "loading-edge");
  assert.ok(
    bands.every((band) => !band.children[0].style.clipPath),
    "full edge gradients have no diagonal polygon cuts",
  );
  assert.deepEqual(h.gradient, snapshot, "the runtime prefab remains immutable");
  assert.ok(overlay.querySelector(".loading-repeater"));
  text = "Applying Mods 1 / 2";
  h.loading.refresh();
  assert.equal(overlay.querySelector(".loading-progress").textContent, text);
  left.resolve();
  await flush();
  assert.equal(h.loading.held(), false);
  assert.equal(h.loading.active(), false);
  job.resolve();
  await done;
});

test("overlapping holds retain one indicator until the last task and accept action progress", async () => {
  const h = await harness({ consent: false }),
    first = deferred(),
    second = deferred();
  let update;
  const older = h.loading.hold((report) => {
    update = report;
    return first.promise;
  });
  await flush();
  const newer = h.loading.hold(() => second.promise);
  await flush();
  assert.equal(h.stage.children.length, 1);
  second.resolve();
  await newer;
  await flush();
  assert.equal(h.loading.held(), true);
  assert.equal(h.loading.active(), true);
  update({ label: "Updating", current: 2, total: 4 });
  assert.equal(h.stage.children[0].querySelector(".loading-progress").textContent, "Updating (2/4)");
  first.resolve();
  await older;
  await flush();
  assert.equal(h.loading.held(), false);
  assert.equal(h.loading.active(), false);
});

test("a newer hold without progress keeps an older job's line instead of the generic text", async () => {
  const h = await harness({ consent: false }),
    job = deferred(),
    screen = deferred();
  let update;
  const older = h.loading.hold(
    (report) => {
      update = report;
      return job.promise;
    },
    { all: true },
  );
  await flush();
  update({ label: "Updating", current: 2, total: 40 });
  const line = () => h.stage.children[0].querySelector(".loading-progress").textContent;
  assert.equal(line(), "Updating (2/40)");
  // a screen reloading beneath the job (the Student Hall's scene) holds input with no line of its own
  const newer = h.loading.hold(() => screen.promise);
  await flush();
  assert.equal(line(), "Updating (2/40)");
  update({ label: "Updating", current: 3, total: 40 });
  assert.equal(line(), "Updating (3/40)");
  screen.resolve();
  await newer;
  job.resolve();
  await older;
  await flush();
  assert.equal(h.loading.held(), false);
});

test("a writer under the start cover shows its progress only, and its own indicator once the cover is gone", async () => {
  const h = await harness({ boot: true }),
    boot = deferred(),
    writer = deferred();
  const booting = h.loading.scene(() => boot.promise, { opaque: true });
  await flush();
  const writing = h.loading.task(() => writer.promise, { label: "Updating" });
  const indicator = h.stage.children.find((el) => el.classList.contains("with-progress"));
  assert.equal(h.loading.covering(), true);
  assert.equal(indicator.classList.contains("over-cover"), true, "one Now Loading over the start cover");
  assert.equal(indicator.querySelector(".loading-progress").textContent, "Updating");
  boot.resolve();
  await flush();
  assert.equal(indicator.classList.contains("over-cover"), false, "the writer's indicator returns as the cover leaves");
  await h.advance(300);
  await booting;
  writer.resolve();
  await flush();
  await h.advance(300);
  await writing;
  assert.equal(h.stage.children.length, 0);
});

test("the stylesheets hide the writer's indicator over a cover and an empty neutral box", () => {
  const css = flat(readFileSync(new URL("../../src/bmpt/web/css/app.css", import.meta.url), "utf8"));
  const fallback = flat(readFileSync(new URL("../../src/bmpt/web/css/fallback.css", import.meta.url), "utf8"));
  assert.match(
    css,
    /\.loading\.over-cover \.loading-ind, \.loading\.over-cover \.loading-edge \{ visibility: hidden; \}/,
  );
  assert.match(fallback, /\.loading-plain:has\(> span:empty\) \{ visibility: hidden; \}/);
});

test("page changes keep the current screen visible and writer progress suppresses duplicate indicators", async () => {
  const h = await harness({ consent: false }),
    page = deferred(),
    writer = deferred();
  const changing = h.loading.page(async (ready) => {
    await ready;
    await page.promise;
  });
  await flush();
  assert.equal(h.loading.covering(), false);
  assert.equal(h.loading.held(), true);
  const overlay = h.stage.children[0];
  const writing = h.loading.task(() => writer.promise, { label: "Updating" });
  assert.equal(overlay.style.visibility, "hidden");
  writer.resolve();
  await flush();
  await h.advance(300);
  await writing;
  assert.equal(overlay.style.visibility, "");
  assert.equal(h.loading.active(), true);
  page.resolve();
  await changing;
  await flush();
  assert.equal(h.loading.active(), false);
});

test("a route taking over a suppressed page indicator remains visible during an independent writer", async () => {
  const h = await harness({ consent: false }),
    work = deferred(),
    writer = deferred(),
    route = deferred();
  const held = h.loading.hold(() => work.promise);
  await flush();
  const indicator = h.stage.children[0];
  const writing = h.loading.task(() => writer.promise);
  assert.equal(indicator.style.visibility, "hidden");
  const navigating = h.loading.scene(() => route.promise);
  await flush();
  assert.equal(h.loading.covering(), false);
  assert.equal(indicator.style.visibility, "hidden");
  route.resolve();
  work.resolve();
  writer.resolve();
  await flush();
  await h.advance(300);
  await Promise.all([held, writing, navigating]);
});

test("live in-page progress upgrades to the actual NGUI loading label and retains its effect on updates", async () => {
  const h = await harness({ prefabLabels: true }),
    work = deferred();
  let value = "Adding Mods 1 / 2";
  const done = h.loading.hold(() => work.promise, { progress: () => value });
  await flush();
  h.sprites.resolve();
  await flush();
  await flush();
  const label = h.stage.children[0].querySelector(".loading-progress");
  assert.ok(label.classList.contains("prefab-label"));
  assert.equal(label.textContent, value);
  const first = h.drawn.find((tree) => tree.name === "Progress").widgets[0];
  assert.equal(first.effectColor, "#123456/0.90");
  assert.deepEqual(first.effectDistance, [2, -3]);
  value = "Adding Mods 2 / 2";
  h.loading.refresh();
  await flush();
  assert.equal(label.textContent, value);
  work.resolve();
  await done;
});

test("ordinary navigation uses the shared inner shade without a strict writer hold", async () => {
  const h = await harness({ consent: false }),
    work = deferred();
  const done = h.loading.scene(() => work.promise);
  await flush();
  assert.equal(h.loading.covering(), false);
  assert.equal(h.loading.held(), true);
  assert.ok(h.stage.children[0].classList.contains("indicator"));
  assert.equal(h.stage.classList.contains("input-held"), false, "Back remains available during read-only loading");
  work.resolve();
  await flush();
  await h.advance(300);
  await done;
  assert.equal(h.loading.held(), false);
});

test("the first sprite frame waits for a connected, measured progress label", async () => {
  const gate = deferred(),
    h = await harness({ prefabLabels: true, labelGate: gate }),
    work = deferred();
  const pending = h.loading.hold(() => work.promise);
  await flush();
  h.sprites.resolve();
  await flush();
  assert.equal(h.stage.children[0].querySelector(".loading-repeater"), null);
  gate.resolve();
  await flush();
  await flush();
  const progress = h.stage.children[0].querySelector(".loading-progress");
  assert.ok(progress.firstChild.style.transform.startsWith("translateY("));
  assert.equal(progress.firstChild.style.visibility, "");
  assert.ok(h.stage.children[0].querySelector(".loading-repeater"));
  work.resolve();
  await pending;
});

test("closing an overlay while its measured label waits cannot publish a late sprite frame", async () => {
  const gate = deferred(),
    h = await harness({ prefabLabels: true, labelGate: gate }),
    work = deferred();
  const pending = h.loading.hold(() => work.promise);
  await flush();
  h.sprites.resolve();
  await flush();
  const old = h.stage.children[0];
  work.resolve();
  await pending;
  gate.resolve();
  await flush();
  await flush();
  assert.equal(old.querySelector(".loading-repeater"), null);
});

for (const labelFailure of ["layout", "render", "alignment"])
  test(`progress stays visible when label ${labelFailure} fails`, async () => {
    const h = await harness({ prefabLabels: true, labelFailure }),
      work = deferred();
    let text = "Reading game files";
    const done = h.loading.hold(() => work.promise, { progress: () => text });
    await flush();
    h.sprites.resolve();
    await flush();
    await flush();
    const progress = h.stage.children[0].querySelector(".loading-progress");
    assert.equal(progress.textContent, text);
    assert.notEqual(progress.style.visibility, "hidden");
    text = "Applying Mods";
    h.loading.refresh();
    await flush();
    assert.equal(progress.textContent, text);
    assert.notEqual(progress.style.visibility, "hidden");
    work.resolve();
    await done;
  });

test("a failed progress refresh replaces the previous label with current fallback text", async () => {
  const gate = deferred(),
    h = await harness({ prefabLabels: true, labelGate: gate }),
    work = deferred();
  let text = "Reading game files";
  const done = h.loading.hold(() => work.promise, { progress: () => text });
  await flush();
  h.sprites.resolve();
  await flush();
  gate.resolve();
  await flush();
  await flush();
  const progress = h.stage.children[0].querySelector(".loading-progress");
  assert.ok(progress.classList.contains("prefab-label"));
  gate.promise = Promise.reject(new Error("Label rendering failed"));
  text = "Applying Mods";
  h.loading.refresh();
  await flush();
  assert.equal(progress.textContent, text);
  assert.notEqual(progress.style.visibility, "hidden");
  work.resolve();
  await done;
});

test("concurrent progress updates coalesce to the latest prefab draw", async () => {
  const gate = deferred(),
    h = await harness({ prefabLabels: true, labelGate: gate }),
    work = deferred();
  let text = "Completed 0 / 47";
  const done = h.loading.hold(() => work.promise, { progress: () => text });
  await flush();
  h.sprites.resolve();
  await flush();
  const progressDraws = () => h.drawn.filter((tree) => tree.name === "Progress");
  assert.equal(progressDraws().length, 1);
  for (let i = 1; i <= 47; i++) {
    text = `Completed ${i} / 47`;
    h.loading.refresh();
    await flush();
  }
  assert.equal(progressDraws().length, 1, "only one label renderer may run while its assets are pending");
  gate.resolve();
  await flush();
  await flush();
  assert.equal(progressDraws().length, 2, "intermediate phases do not each allocate a prefab");
  assert.equal(h.stage.children[0].querySelector(".loading-progress").textContent, text);
  for (let i = 0; i < 10; i++) h.loading.refresh();
  await flush();
  assert.equal(progressDraws().length, 2, "unchanged progress needs no extra draw");
  work.resolve();
  await done;
});

test("a replacement writer with the same initial label still fills its new progress element", async () => {
  const h = await harness({ consent: false }),
    first = deferred(),
    second = deferred();
  const before = h.loading.task(() => first.promise, { label: "Adding Mods" });
  const after = h.loading.task(() => second.promise, { label: "Adding Mods" });
  assert.equal(h.stage.children[0].querySelector(".loading-progress").textContent, "Adding Mods");
  first.resolve();
  await before;
  second.resolve();
  await flush();
  await h.advance(300);
  await after;
});
