// Prefab labels draw with the UILabel's bold flag, letter spacing (spacingX) and gradient: the renderer's styles and
// layers, and the measurement fitLabel and fitLabels use, against a stand-in canvas and DOM (no browser).
import assert from "node:assert/strict";
import { test } from "node:test";

// a canvas that measures every character half an em wide, 10 % wider in bold, and records the fonts it was given
const fonts = [];
const ctx = {
  font: "",
  measureText(s) {
    fonts.push(this.font);
    const fs = parseFloat(/([\d.]+)px/.exec(this.font)[1]),
      bold = /^700 /.test(this.font) ? 1.1 : 1;
    return {
      width: [...s].length * (fs / 2) * bold,
      actualBoundingBoxAscent: 0.72 * fs,
      actualBoundingBoxDescent: 0,
      fontBoundingBoxAscent: 1.16 * fs,
      fontBoundingBoxDescent: 0.29 * fs,
    };
  },
};
class Element {
  style = {};
  dataset = {};
  children = [];
  attributes = {};
  className = "";
  #text = "";
  appendChild(el) {
    this.children.push(el);
  }
  setAttribute(name, value) {
    this.attributes[name] = value;
  }
  getContext() {
    return ctx;
  }
  set textContent(value) {
    this.#text = String(value);
    this.children = [];
  }
  get textContent() {
    return this.#text + this.children.map((c) => c.textContent).join("");
  }
}
globalThis.document = {
  createElement: () => new Element(),
  documentElement: { lang: "en-US", appendChild() {} },
};
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.fetch = async (url) => ({
  ok: true,
  json: async () => (url.includes("atlases") ? { Common: { Common_Empty: { width: 1, height: 1 } } } : {}),
});
const NGUI = await import("../../src/bmpt/web/js/ui/ngui.js");
const { labelEffect, labelGradient, loadingLabel } = await import("../../src/bmpt/web/js/ui/ngui-label.js");

const label = (extra = {}) => ({
  text: "Library",
  fontSize: 40,
  w_: 400,
  h_: 60,
  pivot: 4,
  color: "#336699/1.00",
  ...extra,
});
const node = (widget) => ({ name: "Label", pos: [0, 0], scale: [1, 1], active: true, widgets: [widget], children: [] });
async function draw(widget, scale = 1) {
  const view = await NGUI.render(node(widget), new Element(), { scale, origin: [0, 0] });
  return view.nodes.get("Label").els[0];
}
const EFFECT = { effect: 3, effectColor: "#ffffff/0.86", effectDistance: [2, 2] };
const GRADIENT = { gradient: ["#ffffff/1.00", "#b2b2b2/1.00"] };

test("a label without bold, spacing or gradient renders as before", async () => {
  const el = await draw(label(EFFECT), 0.5);
  assert.equal(el.textContent, "Library");
  assert.equal(el.children.length, 0);
  assert.equal(el.style.fontWeight, "");
  assert.equal("letterSpacing" in el.style, false);
  assert.equal(el.style.textShadow, labelEffect(EFFECT, 0.5));
  assert.equal(el.style.color, "#336699");
  assert.equal(el.style.backgroundImage, undefined);
});

test("bold and letter spacing reach the element in stage pixels", async () => {
  for (const scale of [0.5, 1920 / 2960, 1]) {
    const el = await draw(label({ bold: true, spacingX: -2 }), scale);
    assert.equal(el.style.fontWeight, "700");
    assert.equal(el.style.letterSpacing, `${(-2 * scale).toFixed(2)}px`);
  }
});

test("a gradient fills the glyphs with the label colour times the top and bottom colours, per line", () => {
  const fill = labelGradient(GRADIENT, "#336699", 46);
  assert.equal(fill.backgroundImage, "linear-gradient(to bottom, rgba(51, 102, 153, 1), rgba(36, 71, 107, 1))");
  assert.equal(fill.backgroundSize, "100% 46.00px");
  assert.equal(fill.backgroundRepeat, "repeat-y");
  assert.equal(fill.backgroundClip, "text");
  assert.equal(fill.WebkitBackgroundClip, "text");
  assert.equal(fill.WebkitTextFillColor, "transparent");
  assert.equal(labelGradient({}, "#336699", 46), null);
});

test("gradient and effect draw as two layers, the effect behind, the text once", async () => {
  const el = await draw(label({ ...EFFECT, ...GRADIENT, bold: true }), 0.5);
  assert.equal(el.style.textShadow, "", "the effect is not drawn under the transparent fill");
  assert.equal(el.textContent, "Library");
  const [stack] = el.children;
  assert.equal(stack.style.display, "grid");
  const [back, front] = stack.children;
  assert.equal(back.className, "ngui-label-effect");
  assert.equal(back.attributes["aria-hidden"], "true");
  assert.equal(back.dataset.text, "Library");
  assert.equal(back.textContent, "");
  assert.equal(back.style.textShadow, labelEffect(EFFECT, 0.5));
  assert.equal(back.style.color, "transparent");
  assert.equal(front.textContent, "Library");
  assert.equal(front.style.backgroundClip, "text");
  assert.equal(back.style.gridArea, front.style.gridArea);
  const css = (await import("node:fs")).readFileSync(
    new URL("../../src/bmpt/web/css/app.css", import.meta.url),
    "utf8",
  );
  assert.match(css, /\.ngui-label-effect::before \{\s*content: attr\(data-text\);/);
});

test("a gradient without an effect draws one layer", async () => {
  const el = await draw(label(GRADIENT), 1);
  const [stack] = el.children;
  assert.equal(stack.children.length, 1);
  assert.equal(stack.children[0].style.backgroundClip, "text");
});

test("ellipsis labels keep their clip on both layers and measure with the label's weight", async () => {
  fonts.length = 0;
  const el = await draw(label({ ...EFFECT, ...GRADIENT, bold: true, ellipsis: true }), 1);
  assert.ok(fonts.some((f) => f.startsWith("700 ")));
  const layers = el.children[0].children;
  assert.equal(layers.length, 2);
  for (const layer of layers) {
    assert.equal(layer.style.textOverflow, "ellipsis");
    assert.equal(layer.style.overflow, "hidden");
  }
  fonts.length = 0;
  const plain = await draw(label({ ellipsis: true }), 1);
  assert.equal(plain.children[0].textContent, "Library");
  // the page is English: its plain weight is Regular
  assert.ok(fonts.every((f) => f.startsWith("400 ")));
});

test("textWidth adds spacing after every character and measures bold in its weight", () => {
  const plain = NGUI.textWidth("Library", 40);
  assert.equal(plain, 7 * 20);
  assert.equal(NGUI.textWidth("Library", 40, { weight: 400, spacing: -2 }), plain - 14);
  assert.equal(NGUI.textWidth("Library", 40, { weight: 700, spacing: 0 }), plain * 1.1);
  // user-perceived characters: a base letter with its combining mark takes one spacing
  assert.equal(NGUI.textWidth("é", 40, { weight: 400, spacing: -2 }) + 2, NGUI.textWidth("é", 40));
  assert.equal(NGUI.labelStyle({}), null);
  assert.deepEqual(NGUI.labelStyle({ bold: true }), { weight: 700, spacing: 0 });
  assert.deepEqual(NGUI.labelStyle({ spacingX: -1 }), { weight: 400, spacing: -1 });
  // a label in another language takes that language's plain weight
  assert.deepEqual(NGUI.labelStyle({ spacingX: -1, lang: "zh-CN" }), { weight: 500, spacing: -1 });
});

test("fitLabel measures a label in its weight and spacing; a plain label fits as fitText", () => {
  const text = "Mods to Update";
  const plain = NGUI.fitLabel(label(), text, 40, 30, 250, 1);
  assert.deepEqual(plain, NGUI.fitText(text, 40, 30, 250, 1));
  const bold = NGUI.fitLabel(label({ bold: true }), text, 40, 30, 250, 1);
  assert.ok(bold.fs < plain.fs, `${bold.fs} < ${plain.fs}`);
  const tight = NGUI.fitLabel(label({ spacingX: -3 }), text, 40, 30, 250, 1);
  assert.ok(tight.fs > plain.fs, `${tight.fs} > ${plain.fs}`);
  // the measured width matches what the element draws: glyphs plus spacing per character
  assert.ok(NGUI.textWidth(text, tight.fs, { weight: 400, spacing: -3 }) <= 250);
});

test("fitLabels measures each label in its own style and leaves plain groups unchanged", () => {
  const texts = ["Portrait", "Memorial Lobby"];
  const plain = NGUI.fitLabels([label(), label()], texts, 40, 30, 300, 1);
  assert.deepEqual(plain, NGUI.fitGroup(texts, 40, 30, 300, 1));
  const mixed = NGUI.fitLabels([label(), label({ bold: true })], texts, 40, 30, 300, 1);
  assert.ok(mixed[0].fs < plain[0].fs, "the bold label's width sets the shared size");
  assert.equal(mixed[0].fs, mixed[1].fs);
  // the style holds only while the group is fitted
  assert.equal(NGUI.textWidth("Library", 40), 7 * 20);
});

test("the loading progress label takes its weight, spacing and gradient from the label at its place", () => {
  const n = (name, widgets = [], children = []) => ({
    name,
    pos: [0, 0],
    scale: [1, 1],
    active: true,
    widgets,
    children,
  });
  const anchor = {
    text: "Now Loading",
    fontSize: 46,
    w_: 300,
    h_: 70,
    pivot: 4,
    bold: true,
    spacingX: -2,
    ...GRADIENT,
  };
  const repeater = n("UIRepeater", [], [n("Loading", [], [n("Label", [anchor])])]);
  const tip = n("UILoading", [], [n("Tip", [{ ...label(EFFECT), spacingX: -1 }])]);
  const w = loadingLabel(repeater, tip, "Applying Mods", 1).widgets[0];
  assert.equal(w.bold, true);
  assert.equal(w.spacingX, -2);
  assert.deepEqual(w.gradient, GRADIENT.gradient);
  assert.equal(w.effectColor, EFFECT.effectColor);
  const plainAnchor = n("UIRepeater", [], [n("Loading", [], [n("Label", [{ ...anchor, bold: undefined }])])]);
  delete plainAnchor.children[0].children[0].widgets[0].bold;
  delete plainAnchor.children[0].children[0].widgets[0].gradient;
  const plain = loadingLabel(
    plainAnchor,
    n("UILoading", [], [n("Tip", [{ ...label(EFFECT), bold: true, ...GRADIENT }])]),
    "x",
    1,
  ).widgets[0];
  assert.equal("bold" in plain, false);
  assert.equal("gradient" in plain, false);
});
