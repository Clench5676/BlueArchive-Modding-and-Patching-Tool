// Text effects of NGUI labels, and the label of the loading screen, in scaled CSS pixels.
import { FONT_ASCENT, FONT_DESCENT, GLYPH_LIFT, LATIN_LIFT, isLatin } from "./page-font.js";

/**
 * The CSS text-shadow of a label's NGUI effect (shadow or outline), in scaled CSS pixels. NGUI's effect
 * distance uses screen-down y.
 * @param {number} [scale=1] Stage pixels per NGUI unit.
 * @returns {string} The text-shadow value, or "" when the label has no effect.
 */
export function labelEffect(widget, scale = 1) {
  const { effect = 0, effectColor, effectDistance } = widget;
  if (!effect || !effectColor || !effectDistance) return "";
  const [hex, alpha = "1"] = effectColor.split("/");
  const rgb = hex.match(/[a-f\d]{2}/gi)?.map((v) => parseInt(v, 16));
  if (!rgb || rgb.length !== 3) return "";
  const color = `rgba(${rgb.join(", ")}, ${Number(alpha)})`;
  const [x, y] = effectDistance.map((v) => v * scale);
  const offsets =
    effect === 1
      ? [[x, y]]
      : [
          [x, y],
          [-x, -y],
          [x, -y],
          [-x, y],
        ];
  if (effect === 3) offsets.push([x, 0], [-x, 0], [0, y], [0, -y]);
  return offsets.map(([dx, dy]) => `${dx}px ${dy}px 0 ${color}`).join(", ");
}

/**
 * The fill of a label with an NGUI gradient: the label colour multiplied by the gradient's top colour at the top of
 * each line and by its bottom colour at the bottom, clipped to the glyphs. The label's own alpha stays the
 * element's opacity.
 * @param {{gradient?: string[]}} widget The label widget; gradient is its [top, bottom] "#rrggbb/a.aa" pair.
 * @param {string} color The label colour, "#rrggbb".
 * @param {number} pitch The line pitch in CSS pixels.
 * @returns {Object<string, string>|null} The CSS of the gradient fill, or null when the label has no gradient.
 */
export function labelGradient(widget, color, pitch) {
  const stops = widget.gradient;
  if (!Array.isArray(stops) || stops.length !== 2) return null;
  const rgb = (hex) => hex.match(/[a-f\d]{2}/gi)?.map((v) => parseInt(v, 16));
  const base = rgb(color || "#ffffff");
  const [top, bottom] = stops.map((stop) => {
    const [hex, alpha = "1"] = stop.split("/");
    const tint = rgb(hex);
    if (!base || base.length !== 3 || !tint || tint.length !== 3) return null;
    return `rgba(${base.map((v, i) => Math.round((v * tint[i]) / 255)).join(", ")}, ${Number(alpha)})`;
  });
  if (!top || !bottom) return null;
  return {
    color: "transparent",
    WebkitTextFillColor: "transparent",
    backgroundImage: `linear-gradient(to bottom, ${top}, ${bottom})`,
    backgroundSize: `100% ${pitch.toFixed(2)}px`,
    backgroundRepeat: "repeat-y",
    backgroundOrigin: "content-box",
    backgroundClip: "text",
    WebkitBackgroundClip: "text",
  };
}

/**
 * The distance from the bottom of a bottom-pivot label to its font baseline in ngui.js: the descent of the 1.15
 * line box (the font's descent less half the leading it lacks) and the lift ngui.js draws the text with.
 * @param {string} text The label text; Latin-only text is lifted more.
 * @returns {number} The distance in NGUI units.
 */
export function labelBaselineInset(text, fontSize) {
  const lift = isLatin(text) ? LATIN_LIFT : GLYPH_LIFT;
  return fontSize * (FONT_DESCENT + (1.15 - FONT_ASCENT - FONT_DESCENT) / 2 + lift * 2);
}

/**
 * The room an ellipsis-clipped label needs around its box: a CSS line box is shorter than this font's ink, and
 * ellipsis clips both axes, so its canvas gets room for descenders, combining marks and the prefab's effect.
 * @param {number} fs The font size in CSS pixels.
 * @param {Partial<TextMetrics>} [metrics] A measurement of the text; font metrics are assumed when it is
 *     missing.
 * @returns {{top: number, bottom: number, left: number, right: number}} The padding in CSS pixels.
 */
export function labelClipPadding(widget, fs, metrics = {}) {
  const fontAscent = metrics.fontBoundingBoxAscent ?? fs * FONT_ASCENT,
    fontDescent = metrics.fontBoundingBoxDescent ?? fs * FONT_DESCENT;
  const ascent = Math.max(metrics.actualBoundingBoxAscent || 0, fontAscent);
  const descent = Math.max(metrics.actualBoundingBoxDescent || 0, fontDescent);
  const baseline = (fs * 1.15 + fontAscent - fontDescent) / 2;
  const [dx, dy] = widget.effect ? (widget.effectDistance || [0, 0]).map(Math.abs) : [0, 0];
  return {
    top: Math.max(0, ascent - baseline) + dy,
    bottom: Math.max(0, descent - (fs * 1.15 - baseline)) + dy,
    left: dx,
    right: dx,
  };
}

/**
 * The first and last rows that hold a visible pixel of an image.
 * @param {{width: number, height: number, data: Uint8ClampedArray}} image The image's pixels.
 * @returns {{height: number, top: number, bottom: number}|null} The row range (bottom exclusive) with the image
 *     height, or null when the image is empty.
 */
export function alphaBounds({ width, height, data }) {
  let top = height,
    bottom = 0;
  for (let y = 0; y < height; y++)
    for (let x = 0; x < width; x++)
      if (data[(y * width + x) * 4 + 3]) {
        top = Math.min(top, y);
        bottom = Math.max(bottom, y + 1);
      }
  return bottom ? { height, top, bottom } : null;
}

function labels(tree, path = "", x = 0, y = 0, sx = 1, sy = 1, result = []) {
  if (!tree || tree.active === false) return result;
  x += (tree.pos?.[0] || 0) * sx;
  y += (tree.pos?.[1] || 0) * sy;
  sx *= tree.scale?.[0] ?? 1;
  sy *= tree.scale?.[1] ?? 1;
  path += `/${tree.name}`;
  for (const w of tree.widgets || []) if ("text" in w || "sprite" in w) result.push({ w, path, x, y, sx, sy });
  for (const child of tree.children || []) labels(child, path, x, y, sx, sy, result);
  return result;
}

/**
 * The opaque rows of each loading letter sprite, by sprite name, as alphaBounds gives them.
 * @typedef {Object<string, {height: number, top: number, bottom: number}>} LetterInk
 */

/**
 * The sprites that spell the loading screen's caption.
 * @param {NguiNode} repeater The loading prefab's layout.
 * @returns {{w: object, path: string, x: number, y: number, sx: number, sy: number}[]} The letter sprite
 *     widgets with their paths and placement.
 */
export function loadingLetterSprites(repeater) {
  return labels(repeater).filter((item) => /\/Loading\//i.test(item.path) && item.w.sprite && !/\/g$/i.test(item.path));
}

/**
 * The baseline the loading letters' ink sits on.
 * @param {NguiNode} repeater The loading prefab's layout.
 * @param {number} scale Stage pixels per NGUI unit.
 * @param {LetterInk} ink The opaque rows of the letter sprites.
 * @returns {number|null} The baseline in stage pixels, or null when no letter has ink.
 */
export function loadingInkLine(repeater, scale, ink) {
  const letters = loadingLetterSprites(repeater).filter(({ w }) => ink[w.sprite]);
  return letters.length
    ? Math.max(
        ...letters.map(({ w, y, sy }) => {
          const rect = ink[w.sprite];
          return (
            1080 -
            (720 + y) * scale +
            (rect.bottom / rect.height - Math.floor((w.pivot ?? 4) / 3) / 2) * w.h_ * sy * scale
          );
        }),
      )
    : null;
}

/**
 * Build the loading screen's progress label node, set on the baseline of the loading letters.
 * The sprite ink supplies the target; the label's position is only an initial placement, loading.js corrects
 * the rendered DOM baseline before publication.
 * @param {NguiNode} repeater The loading prefab's layout.
 * @param {NguiNode|null} loading The layout that supplies the label effect when the repeater's label has none.
 * @param {number} scale Stage pixels per NGUI unit.
 * @param {LetterInk} [ink] The opaque rows of the letter sprites.
 * @returns {NguiNode|null} The label node, with `inkLine` (its baseline); null when there is nothing to take
 *     the style from.
 */
export function loadingLabel(repeater, loading, text, scale, ink = {}) {
  const candidates = labels(repeater);
  const anchor =
    candidates.find((item) => "text" in item.w && /\/Loading\//i.test(item.path)) ||
    candidates.find((item) => "text" in item.w);
  const source = anchor?.w.effect
    ? anchor
    : labels(loading).find((item) => item.w.effect && item.w.effectColor && item.w.effectDistance);
  if (!source) return null;
  const letters = loadingLetterSprites(repeater).filter(({ w }) => ink[w.sprite]);
  if (!anchor && !letters.length) return null;
  const w = structuredClone(source.w),
    fs = anchor ? anchor.w.fontSize * anchor.sy : source.w.fontSize * source.sy;
  const bottom =
    anchor &&
    1080 - (720 + anchor.y) * scale + (1 - Math.floor((anchor.w.pivot ?? 4) / 3) / 2) * anchor.w.h_ * anchor.sy * scale;
  const baseline = anchor
    ? bottom - labelBaselineInset(anchor.w.text, fs) * scale
    : Math.max(
        ...letters.map(({ w, y, sy }) => {
          const rect = ink[w.sprite];
          // upgrade() shifts the 1440-high prefab to the stage bottom. The PNG is the atlas's cropped rectangle,
          // stretched to the prefab widget by NGUI.
          return (
            1080 -
            (720 + y) * scale +
            (rect.bottom / rect.height - Math.floor((w.pivot ?? 4) / 3) / 2) * w.h_ * sy * scale
          );
        }),
      );
  // the label at the progress line's place sets how its text is drawn (weight, spacing, gradient), as it sets the
  // size; the effect may come from another label
  if (anchor && anchor !== source)
    for (const key of ["bold", "spacingX", "gradient"]) {
      if (key in anchor.w) w[key] = structuredClone(anchor.w[key]);
      else delete w[key];
    }
  Object.assign(w, { text, fontSize: fs, w_: 1000 / scale, h_: fs * 1.4, pivot: 6, align: 1, ellipsis: true });
  return {
    name: "Progress",
    active: true,
    pos: [84 / scale, -(baseline + labelBaselineInset(text, fs) * scale) / scale],
    scale: [1, 1],
    widgets: [w],
    children: [],
    inkLine: baseline,
  };
}
