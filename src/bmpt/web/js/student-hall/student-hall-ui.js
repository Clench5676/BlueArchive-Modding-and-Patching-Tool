// Modal shells, controls and cards of the Student Hall, built on UIPopup_Sort, UICharacterCollection and the
// switch-card renderer.
import * as NGUI from "../ui/ngui.js";
import * as Popup from "../ui/popup.js";
import * as Loading from "../app/loading.js";
import { withTimeout } from "../core/async.js";
import * as Buttons from "../ui/game-buttons.js";
import { searchTree, orderBody, toolbarLayout, toolbarTree } from "../student-list/student-list-widgets.js";
import { clone, S, hitButton } from "../core/util.js";
import { T } from "../core/i18n.js";
import { spriteUrl } from "../core/api.js";
import { bindScale } from "./student-hall-scale.js";
import { POPUP, POPUP_FRAME, XS_BUTTON, CONTROL, TYPE, SPACE, captionMinimum } from "../ui/ui-tokens.js";
import { stack as layoutStack } from "../ui/ui-grid.js";
// A Student Hall small button is a buttonS control (docs/design-system/controls.md): its height, minimum width and
// caption size are the system's, the caption's floor the body role's. Its fit insets are the Common_Btn_BG
// body's (XS_BUTTON), not a scale value. the compact bodies (half an XS body high) hold one line at TYPE.micro's
// size, down to its floor
const BUTTON = CONTROL.buttonXS,
  BUTTON_FLOOR = XS_BUTTON.fsMin,
  COMPACT_FLOOR = TYPE.micro.min;
let assets;
const visibleReadiness = new WeakMap(),
  virtualControls = new WeakMap();
function pictureReadiness(host, picture, view) {
  visibleReadiness.set(host, async (signal) => {
    picture?.bump?.();
    picture?.start?.();
    await withTimeout(Promise.all(view.thumbnails || []), Infinity, "StudentHall thumbnail", { signal });
    const decoded = await NGUI.decoded(host, Infinity, null, { signal });
    if (!decoded && !signal?.aborted) throw new Error("StudentHall thumbnail decode failed");
  });
}
/**
 * Wait for the visible cells of a modal's layer to finish their captures. Detached IntersectionObservers cannot
 * start a capture, so only visible cells (including nested strips) enter this barrier; the overscan neighbours
 * keep their lazy captures.
 * @returns {Promise<void>} Settles when it has finished.
 */
export async function prepareVisible(host, signal) {
  if (signal?.aborted) return;
  const own = visibleReadiness.get(host);
  if (own) await own(signal);
  else await Promise.all([...host.children].map((child) => prepareVisible(child, signal)));
}
function settleDrag(host, signal) {
  const pointerOwned = () =>
    host.querySelector('[data-reordering="true"]') || host.querySelector('[data-pointer-owned="true"]');
  if (!pointerOwned()) return Promise.resolve();
  return new Promise((resolve) => {
    const surface = host.ownerDocument || host,
      window = surface.defaultView || globalThis;
    const listeners = [
      [surface, "pointerup"],
      [surface, "pointercancel"],
      [surface, "lostpointercapture"],
      [surface, "visibilitychange"],
      [window, "blur"],
    ];
    const done = () => {
      for (const [target, event] of listeners) target.removeEventListener?.(event, check, true);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const check = () =>
      queueMicrotask(() => {
        if (!pointerOwned()) done();
      });
    for (const [target, event] of listeners) target.addEventListener?.(event, check, true);
    signal.addEventListener("abort", done, { once: true });
    if (signal.aborted) done();
  });
}

/**
 * Load the prefabs the Student Hall's modals and controls are drawn from.
 * @returns {Promise<object>}
 */
export async function ready() {
  if (!assets) {
    await Promise.all([Popup.ready(), Buttons.ready()]);
    const [sort, collection, checkbox, formation] = await Promise.all([
      NGUI.layout("UIPopup_Sort"),
      NGUI.layout("UICharacterCollection"),
      NGUI.layout("UIPopup_GachaCharList.Btn_Checkbox"),
      NGUI.layout("UIPopup_Formation_CharEdit"),
    ]);
    assets = { sort, collection, checkbox, formation };
  }
  return assets;
}
/**
 * Open a modal on the stage, over the Student Hall.
 * @param {() => void} onClose Called when the modal closes by itself (Escape, the backdrop).
 * @param {object} [options]
 * @param {number} [options.level] How many modals are under it; its z-index follows.
 * @returns {object} The modal: its host, signal, live(), close() and the drawing controls.
 */
export function createModal(title, onClose, { level = 0 } = {}) {
  const host = document.createElement("div"),
    stage = document.getElementById("stage"),
    previous = document.activeElement;
  host.className = "popup-host stage-host";
  host.style.zIndex = String(1250 + level * 50);
  host.tabIndex = -1;
  host.setAttribute("role", "dialog");
  host.setAttribute("aria-modal", "true");
  host.setAttribute("aria-label", title);
  const excluded = new Set(["prompt", "dialog", "display", "consent", "settings", "loading-boot"]);
  const held = [...stage.children].filter((el) => !excluded.has(el.id)).map((el) => [el, el.inert]);
  held.forEach(([el]) => {
    el.inert = true;
  });
  stage.append(host);
  host.focus();
  // Tab stays in the modal through the shared trap of the popup stack (popup.js), which Popup.opened below joins
  const controller = new AbortController();
  let revision = 0,
    closed = false,
    drawing = null,
    visibleDrawing = null;
  const api = {
    host,
    signal: controller.signal,
    live: () => !closed,
    close() {
      if (closed) return;
      closed = true;
      revision++;
      controller.abort();
      drawing?.abort();
      visibleDrawing?.abort();
      Popup.closed(host);
      host.remove();
      held.forEach(([el, inert]) => {
        if (el.isConnected) el.inert = inert;
      });
      if (previous?.isConnected && !previous.inert) previous.focus?.();
    },
    async draw(
      build,
      actions = [],
      {
        width = POPUP_FRAME.L.w,
        height = POPUP_FRAME.panelH,
        retainedFooter = false,
        compactFooter = false,
        titleCentre = null,
        captionSite = "studentHall.modal",
        align = "center",
      } = {},
    ) {
      drawing?.abort();
      const nextDrawing = new AbortController();
      drawing = nextDrawing;
      const drawSignal = nextDrawing.signal,
        token = ++revision;
      const cancelled = new Promise((resolve) => drawSignal.addEventListener("abort", resolve, { once: true }));
      const live = () => !closed && token === revision && !drawSignal.aborted;
      try {
        await Loading.hold(
          async () => {
            await ready();
            if (!live()) return;
            const layer = document.createElement("div");
            layer.className = "popup-layer";
            const tree = modalFrame(
              title,
              width,
              height,
              retainedFooter || compactFooter ? [] : actions,
              captionSite,
              titleCentre,
              align,
            );
            const frame = await NGUI.render(tree, layer, { scale: S, origin: [960, 540], signal: drawSignal });
            if (!live()) return;
            Popup.closable(frame, host, onClose);
            Popup.hit(layer, frame, "Center/Popup/Base/BG/Btn_Close", onClose, { name: T("display.close") });
            await build(layer, live, drawSignal);
            if (retainedFooter) {
              // The memorial editor keeps its own footer under its queue panel: XS buttons at its bottom right, their
              // right edge on the panels' (WIDE), each as wide as its caption needs
              const bodyH = CONTROL.buttonXS.h * S,
                captions = actions.map((action) => action.label);
              const footerSize = retainedButtonSize(captions, XS_BUTTON.w * 2 * S, bodyH) ?? XS_BUTTON.fs;
              const widths = captions.map(
                (caption) =>
                  Math.max(CONTROL.buttonXS.minW, NGUI.glyphWidth(caption, footerSize) + 2 * CONTROL.buttonXS.pad) * S,
              );
              const gap = SPACE.m * S,
                bottom = 540 + (height / 2 - 120) * S;
              let x = WIDE.left + WIDE.width - widths.reduce((n, w) => n + w, 0) - gap * (widths.length - 1);
              const boxes = widths.map((w) => {
                const box = [x, bottom, w, bodyH];
                x += w + gap;
                return box;
              });
              await Promise.all(
                actions.map((action, index) =>
                  retainedButton(layer, `Footer${index}`, action.label, boxes[index], action.fn, {
                    enabled: action.enabled !== false,
                    semantic: action.semantic,
                    size: footerSize,
                  }),
                ),
              );
            } else if (compactFooter) {
              const labels = actions.map((action) => action.label),
                bodyW = compactFooterWidth(labels),
                size = compactButtonSize(labels, bodyW);
              await Promise.all(
                compactFooterBoxes(
                  height,
                  labels.map(() => bodyW),
                ).map((box, index) =>
                  button(layer, `Footer${index}`, actions[index].label, box, actions[index].fn, {
                    enabled: actions[index].enabled !== false,
                    semantic: actions[index].semantic,
                    height: COMPACT_BUTTON_H * S,
                    size,
                    floor: COMPACT_FLOOR,
                  }),
                ),
              );
            } else
              actions.forEach((action, index) => {
                const hit = Popup.hit(layer, frame, `Center/Popup/Btn/Footer${index}/BG (1)`, action.fn, {
                  name: action.label,
                  action: `Footer${index}`,
                });
                if (hit) {
                  hit.disabled = action.enabled === false;
                  hit.dataset.focusKey = `Footer${index}`;
                }
              });
            await document.fonts?.ready;
            const scrollSnapshot = () =>
              new Map(
                [...host.querySelectorAll("[data-scroll]")].map((el) => [
                  el.dataset.scroll,
                  [el.scrollLeft, el.scrollTop],
                ]),
              );
            let oldScroll;
            do {
              oldScroll = scrollSnapshot();
              for (const el of layer.querySelectorAll("[data-scroll]")) {
                virtualControls.get(el)?.sync();
              }
              // Detached IntersectionObservers cannot start capture. Only visible cells (including nested strips)
              // enter this barrier; the overscan neighbours retain their lazy captures.
              await prepareVisible(layer, drawSignal);
              const decoded = await NGUI.decoded(layer, Infinity, host, { signal: drawSignal });
              if (!live()) return;
              if (!decoded) throw new Error("StudentHall modal decode failed");
              await settleDrag(host, drawSignal);
              if (!live()) return;
            } while (JSON.stringify([...oldScroll]) !== JSON.stringify([...scrollSnapshot()]));
            const focusedElement = document.activeElement,
              focused = focusedElement?.dataset?.focusKey;
            const cursor = focusedElement?.selectionStart,
              value = focusedElement?.value;
            visibleDrawing?.abort();
            visibleDrawing = nextDrawing;
            if (drawing === nextDrawing) drawing = null;
            host.replaceChildren(layer);
            for (const el of host.querySelectorAll("[data-scroll]")) {
              virtualControls.get(el)?.commit();
            }
            const nextFocus =
              focused && [...host.querySelectorAll("[data-focus-key]")].find((el) => el.dataset.focusKey === focused);
            if (nextFocus) {
              if (value != null && "value" in nextFocus) nextFocus.value = value;
              nextFocus.focus();
              if (typeof cursor === "number") nextFocus.setSelectionRange?.(cursor, cursor);
            }
            Popup.opened(host, onClose);
          },
          { until: cancelled },
        );
      } catch (error) {
        if (!drawSignal.aborted) throw error;
      } finally {
        if (visibleDrawing !== nextDrawing) {
          nextDrawing.abort();
          if (drawing === nextDrawing) drawing = null;
        }
      }
    },
  };
  Popup.opened(host, onClose);
  return api;
}
/**
 * Build the frame of a Student Hall modal: title, close button and a footer of actions.
 * @param {number} width The frame's width in units.
 * @param {number} height The frame's height in units.
 * @param {object[]} actions The footer's actions: label and primary.
 * @param {number|null} [titleCentre] The title's centre under the frame's top.
 * @param {"center"|"right"} [align]
 * @returns {NguiNode} The popup's node tree.
 */
export function modalFrame(
  title,
  width,
  height,
  actions,
  captionSite = "studentHall.modal",
  titleCentre = null,
  align = "center",
) {
  const tree = Popup.popupFrame(title, width, height, {
    buttons: actions.map((action, index) => ({
      ...action,
      name: `Footer${index}`,
      semantic: action.semantic || (action.primary ? "confirm" : "secondary"),
    })),
    captionSite,
    titleCentre,
    align,
  });
  if (actions.length) {
    const row = NGUI.find(tree, "Popup/Btn");
    row.children = row.children.map((child, index) =>
      actions[index].enabled === false ? Buttons.disable(child) : child,
    );
  }
  return tree;
}
/**
 * The stage y of a modal's content bottom.
 * @param {number} height The frame's height in units.
 * @returns {number} The y in stage pixels.
 */
export const modalContentBottom = (height, actions = 1) =>
  540 - (Popup.footerTop(height, actions) + POPUP.clearance) * S;
// The portrait picker's Add buttons and its Done are compact: half a buttonS body, the caption the largest
// size that fits one line there. The Done is COMPACT_FOOTER_W wide and stands SPACE.xl above the frame's foot, centred.
export const COMPACT_BUTTON_H = BUTTON.h / 2;
export const COMPACT_FOOTER_W = BUTTON.minW + SPACE.xxl;
// UIPopup_Sort's header band (Popup_Img_Deco_2 is 132 high): the title's ink is centred in it, where the prefab has it.
const HEADER_H = 132;
// The L frame (UIPopup_Option_PC, 2098 wide) keeps SPACE.xl at each side of the picker's panels, in place of the
// XL frame's roughly 260 stage px of empty frame on each side.
export const PORTRAIT_FRAME = Object.freeze({
  width: POPUP_FRAME.L.w,
  height: 1300,
  compactFooter: true,
  titleCentre: HEADER_H / 2,
});
const frameTop = (height) => 540 - (POPUP.frameY + height / 2) * S;
/**
 * The footer's bodies, one per width given (stage px), in a row centred on the frame.
 * @param {number} height The frame's height in units.
 * @param {number[]} widths The bodies' widths in stage pixels.
 * @returns {number[][]} The bodies' boxes [x, y, w, h] in stage pixels.
 */
export function compactFooterBoxes(height, widths) {
  const gap = SPACE.m * S,
    left = 960 - (widths.reduce((sum, w) => sum + w, 0) + (widths.length - 1) * gap) / 2;
  const y = frameTop(height) + (height - SPACE.xl - COMPACT_BUTTON_H) * S;
  let x = left;
  return widths.map((w) => {
    const box = [x, y, w, COMPACT_BUTTON_H * S];
    x += w + gap;
    return box;
  });
}
/**
 * The portrait picker's layout: under the header band it is a column with SPACE.l between its parts: the
 * header, the head panel (the toolbar's bar and, when it is open, the search field, one panel with no gap
 * between them), the list and the footer's Done.
 * @returns {object} The boxes of the parts.
 */
export function portraitPickerLayout(view, searching) {
  const width = (PORTRAIT_FRAME.width - 2 * SPACE.xl) * S,
    left = 960 - width / 2,
    gap = SPACE.l * S,
    lay = toolbarLayout(view, { title: "", collection: assets?.collection });
  const scale = Math.min(1660 / 2840, width / (1412 - lay.cbLeft + SPACE.l));
  const headerBottom = frameTop(PORTRAIT_FRAME.height) + HEADER_H * S;
  const head = layoutStack([{ w: width, h: 140 * scale }, ...(searching ? [{ w: width, h: 60 }] : [])], {
    x: left,
    y: headerBottom + gap,
    w: width,
  });
  const [bar, field] = head.boxes,
    top = headerBottom + gap + head.h + gap,
    footer = compactFooterBoxes(PORTRAIT_FRAME.height, [COMPACT_FOOTER_W * S])[0];
  return {
    headerBottom,
    scale,
    toolbar: { x: left, y: bar.y + bar.h / 2, width },
    search: field ? [field.x, field.y, field.w] : [left, top, width],
    list: [left, top, width, footer[1] - gap - top],
    footer,
  };
}
// The Student Hall's wide modals (Adjust Memorial Lobby, Background) are the L class (no popup wider): their content
// between these stage x positions (px), SPACE.xl in from the frame's sides.
export const WIDE = Object.freeze({
  left: 960 - (POPUP_FRAME.L.w * S) / 2 + SPACE.xl * S,
  width: (POPUP_FRAME.L.w - 2 * SPACE.xl) * S,
});
// The background picker: the preview and its caption on the left, as wide as the room the list leaves after
// SPACE.l, centred down the list's height; the list on the right (two cards a row, .32 of their size, 296 px
// apart, rows 186 px: SPACE.xl px between them).
export const BACKGROUND = Object.freeze({ list: 600, scale: 0.32, pitch: [296, 186], first: [152, 88], caption: 46 });
// the list from SPACE.l under the header band down to SPACE.xl over the footer (the footer's clearance); the
// preview level with its top
const backgroundTop = () => frameTop(POPUP_FRAME.panelH) + HEADER_H * S + SPACE.l * S;
const backgroundBottom = () => 540 - (Popup.footerTop(POPUP_FRAME.panelH, 2) + SPACE.xl) * S;
/**
 * The box of the background picker's list.
 * @returns {number[]} [x, y, w, h] in stage pixels.
 */
export const backgroundPickerBox = () => [
  WIDE.left + WIDE.width - BACKGROUND.list,
  backgroundTop(),
  BACKGROUND.list,
  backgroundBottom() - backgroundTop(),
];
/**
 * The box of the background picker's preview.
 * @returns {{left: number, top: number, width: number, height: number, scale: number}} The box in stage pixels
 *     and the scale of the 1920 x 1080 scene in it.
 */
export function backgroundPreviewBox() {
  const left = WIDE.left,
    width = WIDE.width - BACKGROUND.list - SPACE.l * S,
    height = (1080 * width) / 1920;
  // the picture and its caption (40 high) centred down the list's height
  const block = height + BACKGROUND.caption + 40 * S * 1.3,
    top = backgroundTop() + (backgroundBottom() - backgroundTop() - block) / 2;
  return { left, top, width, scale: width / 1920, height };
}
// the preview's rhombus (the memorial lobby card's 10 degree incline): the clip of the 1920 x 1080 scene it
// shows, and the card body and line drawn round it (Popup.listCard's), in stage px
export const PREVIEW_SLANT = 1080 * Math.tan(Math.PI / 18);
/**
 * Draw the preview's rhombus frame (the memorial lobby card's 10 degree incline) into an element.
 * @returns {Promise<RenderView>}
 * @param {{left: number, top: number, width: number, height: number}} box
 */
export async function previewFrame(host, { left, top, width, height }) {
  await ready();
  const k = width / 1920,
    w = (width - PREVIEW_SLANT * k) / S,
    h = height / S;
  const tree = NGUI.node(
    "PreviewFrame",
    [0, 0],
    [NGUI.sprite("Common_Btn_BG", w + 16, h + 16, { incline: 10, depth: 4, color: "#ffffff/1.00" })],
    [
      NGUI.node(
        "Line",
        [0, 0],
        [NGUI.sprite("Common_Line_Raius20px", w + 4, h + 4, { incline: 10, depth: 30, color: "#ffffff/1.00" })],
      ),
    ],
  );
  return NGUI.render(tree, host, { scale: S, origin: [left + width / 2, top + height / 2], z: 20 });
}
// Adjust Memorial Lobby: the students (four heads a row) and the candidates (two cards a row) side by side, the queue
// across under them.
// (the heads and cards clear of their panels' scrollbars, the toolbar one size down)
export const MEMORIAL = Object.freeze({
  students: 650,
  gap: 20,
  heads: 4,
  headX: 74,
  headPitch: 145,
  cardScale: 0.34,
  cardPitch: 278,
  cardX: 145,
  toolbar: 0.8,
});
/**
 * The layout of a portrait row in the picker: the artwork, the action's body and the scrollbar's band, as a
 * stack.
 * @returns {object} The boxes of the parts.
 */
export function portraitRowLayout() {
  const name = Popup.LIST_CARD_NAME,
    bar = Math.max(88, name.padY + name.lines * name.fs * name.pitch);
  // The row uses its 16 free pixels above the artwork before growing; the native horizontal scrollbar's painted
  // 20-unit band (SPACE.m, scrollbarTrack) is reserved below the button. Its viewport gains the card's 12px hit
  // outset on the left, keeping the artwork and action's stage x unchanged while admitting the wider body.
  // The row is a stack: the artwork down to the foot of its name strip, 8 px (the card's gap) and the action's
  // body (a compact button), then the scrollbar's band.
  const cardY = (600 * 0.46) / 2;
  const column = layoutStack(
    [
      { w: 0, h: cardY + (600 / 2 + 10 + bar) * 0.46 },
      { w: 0, h: COMPACT_BUTTON_H * S },
    ],
    { gap: 8 },
  );
  const height = column.h + SPACE.m * S,
    cardX = 105 + 12,
    stripX = 240 - 12;
  // The student's name starts SPACE.xxl (a card's padding) in from the plate's inclined left edge, 32 px at its
  // foot and the incline's overhang more at its top, and ends SPACE.m before the first card's edge.
  const edge = (y) => 32 + height * Math.tan(Math.PI / 18) * (1 - y / height),
    nameY = 170,
    nameX = edge(nameY) + SPACE.xxl * S;
  return {
    height,
    pitch: height + 4,
    width: (PORTRAIT_FRAME.width - 2 * SPACE.xl) * S,
    cardX,
    cardY,
    stripX,
    stripW: 960 + 12,
    name: [nameX, nameY, cardX + stripX - (320 * 0.46) / 2 - SPACE.m * S - nameX],
  };
}
/**
 * Fit a button's body into a box: the caller's centre and width are kept; only the minimum width and the shared
 * small-button height constrain the body.
 * @param {number[]} box [x, y, w, h] of the box in stage pixels.
 * @param {number} [bodyHeight] The body height, for a site whose neighbour sets it (the portrait toolbar's
 *     Reset beside its slider).
 * @returns {number[]} The body's box [x, y, w, h].
 */
export function buttonBox([x, y, width, height], bodyHeight = BUTTON.h * S) {
  const w = Math.max(BUTTON.minW * S, width),
    h = bodyHeight;
  return [x + (width - w) / 2, y + (height - h) / 2, w, h];
}
/**
 * The shared caption size and body width of a row of buttons.
 * @param {number} width The room for the widest body in stage pixels.
 * @param {number} [bodyHeight] The body height in units.
 * @returns {object[]} The fit of each caption, as fitGroup gives it.
 */
export const buttonSize = (captions, width, bodyHeight = BUTTON.h, floor = BUTTON_FLOOR) =>
  NGUI.fitGroup(captions, BUTTON.fs, floor, Math.max(BUTTON.minW, width / S) - XS_BUTTON.fitInset, 2, {
    maxH: bodyHeight - XS_BUTTON.boxInsetH,
  })[0]?.fs;
/**
 * The shared caption size of a row of compact buttons (half a buttonS body high).
 * @returns {object[]} The fit of each caption.
 */
export const compactButtonSize = (captions, width) => buttonSize(captions, width, COMPACT_BUTTON_H, COMPACT_FLOOR);
/**
 * The width every body of the compact footer shares: COMPACT_FOOTER_W, or what the widest caption needs on its
 * one line at the body role's floor (a caption of a longer language widens its body, never shrinks below the
 * floor).
 * @param {string[]} captions
 * @returns {number} The width in stage pixels.
 */
export const compactFooterWidth = (captions) =>
  Math.max(
    COMPACT_FOOTER_W,
    ...captions.map((caption) => NGUI.glyphWidth(caption, COMPACT_FLOOR) + XS_BUTTON.fitInset),
  ) * S;

/**
 * The caption fit of a button that keeps the full-row body: the memorial editor's footer, candidate Add and
 * queue Remove hit the full-row stop rule, so their bodies and captions stay until their containing layout can
 * change.
 * @param {number} width The body's width in stage pixels.
 * @param {number} height The body's height in stage pixels.
 * @returns {object[]} The fit of each caption.
 */
export const retainedButtonSize = (captions, width, height) =>
  NGUI.fitGroup(captions, 40, 26, width / S - 60, 2, { maxH: height / S - 20 })[0]?.fs;
/**
 * Draw a button that keeps the full-row body.
 * @param {number[]} box The body's box [x, y, w, h].
 * @param {object} [opts] As for button().
 */
export const retainedButton = (host, name, caption, box, action, opts = {}) =>
  drawButton(host, name, caption, box, action, { ...opts, fs: opts.size ?? 40, min: opts.size ?? 26, retained: true });

/**
 * Draw a Student Hall button. size: a row's shared caption size (buttonSize). Fit first with the body's height as well
 * as its width. height: the body height in stage pixels where the site sets it (buttonBox); the token's
 * otherwise.
 * @param {number[]} box The body's box [x, y, w, h].
 * @param {object} [opts]
 * @param {string} [opts.captionSite] The wording site, which makes a caption that cannot fit throw.
 * @param {number} [opts.height] The body height in stage pixels where the site sets it (buttonBox); the token's
 *     otherwise.
 * @param {number} [opts.size] A row's shared caption size (buttonSize).
 */
export async function button(host, name, caption, box, action, opts = {}) {
  await ready();
  const floor = opts.floor ?? BUTTON_FLOOR;
  const placed = buttonBox(box, opts.height),
    fit = NGUI.fitGroup([caption], opts.size ?? BUTTON.fs, opts.size ?? floor, placed[2] / S - XS_BUTTON.fitInset, 2, {
      maxH: placed[3] / S - XS_BUTTON.boxInsetH,
    })[0];
  if (fit.overflow || fit.fs < captionMinimum(opts.captionSite, document.documentElement.lang, floor))
    throw new RangeError(`StudentHall small button cannot fit: ${name}`);
  return drawButton(host, name, caption, placed, action, { ...opts, fs: fit.fs, min: fit.fs, fit });
}
async function drawButton(
  host,
  name,
  caption,
  [x, y, width, height],
  action,
  { enabled = true, semantic = "secondary", fs, min, fit = null, retained = false } = {},
) {
  await ready();
  const tree = Buttons.smallButton(name, 0, 0, caption, {
    w: width / S,
    h: height / S,
    fs,
    min,
    enabled,
    semantic,
    depth: 65,
  });
  if (fit) Object.assign(NGUI.find(tree, "Label_Locale").widgets[0], { text: fit.text, fontSize: fit.fs });
  const view = await NGUI.render(tree, host, { scale: S, origin: [x + width / 2, y + height / 2] });
  const path = NGUI.find(tree, "BG (1)") ? `${name}/BG (1)` : name;
  const hit = Popup.hit(host, view, path, action, { name: caption, action: name, z: 90 });
  if (hit) {
    hit.disabled = !enabled;
    hit.dataset.focusKey = name;
    hit.dataset.retainedButton = String(retained);
  }
  return hit;
}
/**
 * Draw a caption.
 * @param {string|object} value The text, or a prepared caption.
 * @param {number[]} box [x, y, w] of the caption in stage pixels.
 * @param {object} [options]
 * @returns {Promise<RenderView>}
 */
export async function caption(host, value, [x, y, width], { size = 40, align = 1 } = {}) {
  await ready();
  const template = clone(NGUI.find(assets.sort, "Center/Popup/Base/BG/Label_Title_Locale"));
  template.children = [];
  template.pos = [0, 0];
  template.name = "Caption";
  const widget = template.widgets.find((w) => "text" in w);
  const fit = NGUI.fitText(value, size, 26, width / S, 3);
  Object.assign(widget, {
    text: fit.text,
    fontSize: fit.fs,
    w_: width / S,
    h_: fit.fs * 1.25 * fit.lines,
    pivot: 3,
    align,
    depth: 40,
  });
  return NGUI.render(template, host, { scale: S, origin: [x, y] });
}
/**
 * Add a scrolling area.
 * @param {number[]} box The area's box [x, y, w, h].
 * @param {string} key A key that keeps the scroll position between drawings.
 * @param {object} [options]
 * @returns {HTMLElement} The inner element to draw into.
 */
export function area(host, box, height, key, { width = box[2], horizontal = false } = {}) {
  const inner = Popup.scrollArea(host, box, height, { horizontal, contentW: width });
  inner.parentElement.dataset.scroll = key;
  return inner;
}
/**
 * Draw the search box and wire it. onEscape: Escape in the box closes the search first, as the student list's does
 * (not the key that ends a conversion)
 * @param {(query: string) => void} onChange
 * @param {number[]} [box] [x, y, w] of the box in stage pixels.
 * @param {object} [options]
 * @param {(() => void)|null} [options.onEscape] Called on Escape in the box, which closes the search first as
 *     the student list's does (not the key that ends a conversion).
 */
export async function search(host, query, onChange, [x, y, width] = [130, 172, 560], { onEscape = null } = {}) {
  await ready();
  const tree = searchTree(assets.collection);
  tree.name = "StudentHallSearch";
  tree.pos = [0, 0];
  const name = NGUI.find(tree, "SearchName");
  name.pos = [0, 0];
  const area = NGUI.find(name, "SearchNameArea");
  area.pos = [0, 0];
  const body = area.widgets.find((w) => "sprite" in w);
  if (body) {
    body.w_ = width / S;
    body.h_ = 90;
    body.pivot = 3;
  }
  area.children = area.children.filter((child) => child.name === "InputField");
  const inputTree = NGUI.find(area, "InputField");
  if (inputTree) inputTree.children = [];
  await NGUI.render(tree, host, { scale: S, origin: [x, y + 30] });
  const input = document.createElement("input");
  input.className = "student-list-search";
  input.type = "search";
  Object.assign(input.style, {
    left: `${x + 16}px`,
    top: `${y + 7}px`,
    width: `${width - 32}px`,
    height: "48px",
    fontSize: "26px",
    zIndex: "85",
  });
  input.value = query;
  input.placeholder = T("studentList.searchHint");
  input.setAttribute("aria-label", T("studentList.searchHint"));
  input.dataset.focusKey = "student-hall-search";
  input.addEventListener("input", (e) => {
    if (!e.isComposing) onChange(input.value);
  });
  input.addEventListener("compositionend", () => onChange(input.value));
  if (onEscape)
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        onEscape();
      }
    });
  host.append(input);
  return input;
}
/**
 * Draw a checkbox.
 * @param {(checked: boolean) => void} change
 * @param {number[]} box [x, y, w] of the checkbox in stage pixels.
 * @returns {Promise<void>} Settles when it has finished.
 */
export async function checkbox(host, caption, checked, change, [x, y, width]) {
  await ready();
  const item = Popup.checkbox("Merged", 0, 0, caption, checked, width / S);
  const view = await NGUI.render(item.tree, host, { scale: S, origin: [x, y + 30] });
  Popup.wireCheck(host, view, "Merged", { checked, label: caption }, change);
}
/**
 * Draw the scale slider control. UILobby's inclined rounded button contains UIPopup_Option_PC's native sound
 * slider.
 * @param {(value: number) => void} change
 * @param {object} [options]
 * @param {() => boolean} [options.enabled]
 * @param {number[]} [options.box] [x, y, w] of the control in stage pixels.
 * @param {{min: number, max: number, default: number}} [options.limits]
 * @param {string} [options.focusKey] A key that gives the focus back after a redraw.
 * @returns {Promise<object>} The control: the scale's bindings.
 */
export async function scaleControl(
  host,
  value,
  change,
  {
    enabled = () => true,
    box = [1875 - (3 * 156 * S + 40), 315, 3 * 156 * S + 40],
    limits,
    focusKey = "student-hall-scale-range",
  } = {},
) {
  const [popup, home, { buttonCenter }] = await Promise.all([
    NGUI.layout("UIPopup_Option_PC"),
    NGUI.layout("UILobby"),
    import("./student-hall-icons.js"),
  ]);
  const [x, y, width] = box,
    middle = x + width / 2,
    scale = (width - 44) / (689 * S);
  const tree = clone(NGUI.find(home, "Front/Right/Btn_RotateSpine/ConditionRoot/Able_Count"));
  tree.name = "StudentHallScale";
  tree.pos = [0, 0];
  tree.children = tree.children.filter((node) => node.name === "Bg");
  NGUI.find(tree, "Bg").widgets.find((widget) => "sprite" in widget).w_ = width / S;
  const slide = clone(
    NGUI.find(popup, "Center/Popup/List/Sound_Setting/Sound_Scroll View/Grid_2/Master/Type_3/SlideBg"),
  );
  slide.pos = [0, 0];
  slide.scale = [scale, scale];
  NGUI.find(slide, "Thumb").pos = [-316, 0];
  tree.children.push(slide);
  const view = await NGUI.render(tree, host, { scale: S, origin: [middle, y] });
  const center = await buttonCenter(view.nodes.get("StudentHallScale/Bg").els[0]);
  for (const [path, node] of view.nodes)
    if (path.startsWith("StudentHallScale/SlideBg"))
      for (const element of node.els) {
        element.style.left = `${parseFloat(element.style.left) + center.x - middle}px`;
        element.style.top = `${parseFloat(element.style.top) + center.y - y}px`;
      }
  const thumb = view.nodes.get("StudentHallScale/SlideBg/Thumb").els[0],
    start = parseFloat(thumb.style.left);
  const range = document.createElement("input");
  range.type = "range";
  range.className = "hit";
  range.setAttribute("aria-label", T(limits ? "studentHall.portraitScalePercent" : "studentHall.portraitScale"));
  range.dataset.focusKey = focusKey;
  Object.assign(range.style, {
    position: "absolute",
    left: `${center.x - 346 * S * scale}px`,
    top: `${center.y - 24}px`,
    width: `${692 * S * scale}px`,
    height: "48px",
    opacity: "0",
    margin: "0",
    zIndex: "90",
  });
  host.append(range);
  range.disabled = !enabled();
  return {
    range,
    ...bindScale(range, null, null, {
      value,
      change,
      enabled,
      limits,
      paint: (fraction) => {
        thumb.style.left = `${start + 632 * S * scale * fraction}px`;
      },
    }),
  };
}

function observePicture(element, picture) {
  if (!picture?.start) return;
  if (typeof IntersectionObserver === "undefined") {
    picture.start();
    return;
  }
  const observer = new IntersectionObserver(
    (entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        picture.bump?.();
        picture.start();
        observer.disconnect();
      }
    },
    { rootMargin: "80px" },
  );
  observer.observe(element);
  picture.signal?.addEventListener("abort", () => observer.disconnect(), { once: true });
}
/**
 * Draw a candidate card of the picker.
 * @param {object} options
 * @param {string} [options.kind] The resource type of the card, "memorialLobby" by default.
 * @param {(item: object) => void} [options.onPreview]
 * @param {(item: object) => void} [options.onAdd]
 * @param {string} [options.addLabel] The Add button's caption.
 * @param {object} [options.addSize] The Add button's caption fit, when a row shares one.
 * @param {boolean} [options.fitAdd] Fit the Add button's caption to its body.
 * @returns
 *     {Promise<{view: RenderView, visual: HTMLElement, hit: HTMLElement, width: number, height: number, actionBox:
 * number[]}>}
 *     The drawn card.
 */
export async function card(
  host,
  item,
  {
    x,
    y,
    kind = "memorialLobby",
    scale = 0.48,
    selected = false,
    onPreview,
    onAdd,
    addLabel = T("studentHall.add"),
    addEnabled = true,
    addSize,
    fitAdd = false,
    label = true,
    interactive = !!onPreview,
  },
) {
  const geometry = kind === "portrait" ? { w: 320, h: 600, bar: 88 } : { w: 720, h: 405, bar: 88 };
  if (typeof item.applied === "boolean") await Popup.selectionReady();
  const tree = Popup.listCard(item, 0, 0, selected, geometry, kind);
  NGUI.find(tree, "Thumb").widgets.find((widget) => "clipImage" in widget).placeholderOnFailure = true;
  const bar = NGUI.find(tree, "Bar"),
    barWidget = bar.widgets.find((w) => "sprite" in w);
  if (!label) tree.children = tree.children.filter((child) => child !== bar);
  const visual = document.createElement("div");
  Object.assign(visual.style, { position: "absolute", inset: "0", pointerEvents: "none" });
  host.append(visual);
  const view = await NGUI.render(tree, visual, { scale, origin: [x, y] });
  pictureReadiness(visual, item.thumb, view);
  const width = geometry.w * scale,
    height = geometry.h * scale;
  const hit = hitButton(
    host,
    [x - width / 2 - 12, y - height / 2, width + 24, height],
    onPreview || (() => {}),
    item.full,
    70,
  );
  hit.dataset.action = interactive ? "student-hall-preview" : "student-hall-card";
  hit.dataset.focusKey = `card:${item.key}`;
  if (!interactive) {
    hit.tabIndex = -1;
    hit.style.cursor = "var(--cursor)";
  }
  observePicture(hit, item.thumb);
  // The name strip is inclined: its visual centre is left of the artwork centre.
  const actionWidth = barWidget.w_ * scale,
    actionX = x + bar.pos[0] * scale - actionWidth / 2;
  if (onAdd) {
    const draw = kind === "portrait" ? button : retainedButton,
      height = kind === "portrait" ? COMPACT_BUTTON_H * S : 40;
    const size =
      kind === "portrait" ? compactButtonSize : (captions, width) => retainedButtonSize(captions, width, height);
    await draw(
      host,
      `Add${item.key}`,
      addLabel,
      [actionX, y - bar.pos[1] * scale + (barWidget.h_ * scale) / 2 + 8, actionWidth, height],
      onAdd,
      {
        enabled: addEnabled,
        ...(kind === "portrait" ? { height, captionSite: "studentHall.add", floor: COMPACT_FLOOR } : {}),
        ...(addSize != null ? { size: addSize } : fitAdd ? { size: size([addLabel], actionWidth) } : {}),
      },
    );
  }
  return { view, visual, hit, width, height, actionBox: [actionX, y + height / 2 + 8, actionWidth, 36] };
}
// the queue's cards (no Remove button under them): .32 of the card, centred in the 175 px row, SPACE.l apart
export const QUEUE = Object.freeze({ scale: 0.32, y: 84 });
export const MEMORIAL_QUEUE_PITCH = (720 + 405 * Math.tan(Math.PI / 18)) * QUEUE.scale + SPACE.l;
/**
 * The box of the trash button over a queue card's top right corner (a 40 px square inside the inclined art).
 * @param {number} pitch The distance between two queue cards.
 * @returns {number[]} [x, y, w, h].
 */
export const queueTrashBox = (pitch) => [
  pitch / 2 + 360 * QUEUE.scale + (405 * QUEUE.scale * Math.tan(Math.PI / 18)) / 2 - 52,
  QUEUE.y - (405 * QUEUE.scale) / 2 + 8,
  40,
  40,
];
// A trash button: shown while the pointer is over its host, grey, red while the pointer is over it; a click asks
// the caller . The icon is the Student Hall's own Remove (CCG_Icon_Dump), its shape a mask over the colour.
export const TRASH = Object.freeze({ grey: "#8a96a3", red: "#e0474c", atlas: "CardGame", sprite: "CCG_Icon_Dump" });
/**
 * Draw a trash button. A trash button is shown while the pointer is over its host: grey, red while the pointer
 * is over it; a click asks the caller to remove the item. The icon is the Student Hall's own Remove (CCG_Icon_Dump),
 * its shape a mask over the colour.
 * @param {number[]} box [x, y, w, h] of the button.
 */
export async function trashButton(host, name, label, [x, y, width, height], action) {
  const hit = hitButton(host, [x, y, width, height], action, label, 96);
  hit.dataset.action = "student-hall-trash";
  Object.assign(hit.style, {
    visibility: "hidden",
    background: "rgba(255,255,255,.9)",
    borderRadius: `${8 * S}px`,
    padding: `${6 * S}px`,
    boxSizing: "border-box",
  });
  const icon = document.createElement("span");
  const mask = `url("${spriteUrl(TRASH.atlas, TRASH.sprite)}") center / contain no-repeat`;
  Object.assign(icon.style, {
    display: "block",
    width: "100%",
    height: "100%",
    background: TRASH.grey,
    mask,
    webkitMask: mask,
  });
  icon.setAttribute("aria-hidden", "true");
  hit.replaceChildren(icon);
  const show = (on) => {
    hit.style.visibility = on ? "visible" : "hidden";
  };
  host.addEventListener("pointerenter", () => show(true));
  host.addEventListener("pointerleave", () => show(false));
  hit.addEventListener("pointerenter", () => {
    icon.style.background = TRASH.red;
  });
  hit.addEventListener("pointerleave", () => {
    icon.style.background = TRASH.grey;
  });
  hit.addEventListener("focus", () => show(true));
  hit.addEventListener("blur", () => show(false));
  return hit;
}
/**
 * Draw the queue's panel.
 * @param {number[]} box The panel's box [x, y, w, h].
 * @returns {Promise<RenderView>}
 */
export async function queuePanel(host, [x, y, width, height]) {
  await ready();
  const tree = clone(NGUI.find(assets.collection, "ListBG/PaperBG"));
  tree.name = "MemorialQueuePanel";
  tree.pos = [0, 0];
  tree.children = [];
  Object.assign(
    tree.widgets.find((widget) => "sprite" in widget),
    { w_: width / S, h_: height / S, depth: 15 },
  );
  return NGUI.render(tree, host, { scale: S, origin: [x + width / 2, y + height / 2] });
}
/**
 * Draw the marker that shows where a dragged queue card would land.
 * @param {number} pitch The distance between two queue cards.
 */
export async function queueMarker(host, pitch) {
  await ready();
  const tree = clone(NGUI.find(assets.formation, "Center/Popup/BG/Label_Title/DecoLine"));
  const blue = NGUI.find(
    assets.formation,
    "Center/Popup/RightBg/Inbox/Scroll View/Grid/UIFormationCharSlotGroup/UIPopupFormationCharSlot/UICharacterCard/Normal/Mulligan_Sub",
  ).widgets.find((widget) => "sprite" in widget).color;
  tree.name = "MemorialInsertionLine";
  tree.active = true;
  tree.pos = [0, 0];
  tree.children = [];
  // The game's solid line artwork and the formation-selection blue palette.
  Object.assign(
    tree.widgets.find((widget) => "sprite" in widget),
    { sprite: "Common_Line_Dot", type: 0, w_: 2 / S, h_: 155 / S, incline: 0, color: blue },
  );
  const marker = document.createElement("div");
  marker.hidden = true;
  marker.setAttribute("aria-hidden", "true");
  Object.assign(marker.style, {
    position: "absolute",
    left: "0",
    top: "0",
    width: "2px",
    height: "175px",
    pointerEvents: "none",
    zIndex: "100",
  });
  host.append(marker);
  await NGUI.render(tree, marker, { scale: S, origin: [1, 82.5] });
  return marker;
}
/**
 * The tree of a student card, as the formation screen draws it.
 * @param {{key: string, name: string, portrait?: string, thumb?: string}} item
 * @returns {NguiNode}
 */
export function formationCardTree(formation, item, selected) {
  const tree = clone(
    NGUI.find(
      formation,
      "Center/Popup/RightBg/Inbox/Scroll View/Grid/UIFormationCharSlotGroup/UIPopupFormationCharSlot",
    ),
  );
  tree.name = `Student_${item.key}`;
  tree.pos = [0, 0];
  tree.children = tree.children.filter((n) =>
    ["Bg", "UICharacterCard", "Sprite", "Cover_Sell_Select"].includes(n.name),
  );
  const card = NGUI.find(tree, "UICharacterCard");
  card.children = card.children.filter((n) => n.name === "Normal");
  const normal = NGUI.find(card, "Normal");
  normal.active = true;
  normal.children = normal.children.filter((n) =>
    ["Card_Char", "Active", "Card_Bg_Line", "Card_Bg_Line (1)"].includes(n.name),
  );
  const image = NGUI.find(normal, "Card_Char").widgets.find((w) => "texture" in w);
  delete image.texture;
  Object.assign(image, {
    clipImage: item.thumb || item.officialThumbnail,
    imgSize: "cover",
    w_: 220,
    h_: 202,
    incline: 10,
    radius: 18,
    imgLeft: "-9%",
    imgWidth: "118%",
  });
  const bar = NGUI.find(tree, "Sprite");
  bar.children = bar.children.filter((n) => n.name === "Type_2 (1)");
  const type = NGUI.find(bar, "Type_2 (1)");
  type.active = true;
  const label = NGUI.find(type, "Text").widgets.find((w) => "text" in w);
  NGUI.fitLabel(label, item.name, 36, 24, 190, 2);
  label.h_ = 77;
  const mark = NGUI.find(tree, "Cover_Sell_Select");
  mark.active = selected;
  mark.children = [];
  return tree;
}
/**
 * Draw a student card.
 * @param {{key: string, name: string, thumb?: string}} item
 * @param {number[]} box [x, y] of the card.
 * @returns {Promise<HTMLButtonElement>} The card's hit element.
 */
export async function studentCard(host, item, [x, y], selected, click) {
  await ready();
  const tree = formationCardTree(assets.formation, item, selected);
  const visual = document.createElement("div");
  Object.assign(visual.style, { position: "absolute", inset: "0", pointerEvents: "none" });
  host.append(visual);
  const view = await NGUI.render(tree, visual, { scale: 0.52, origin: [x, y] });
  pictureReadiness(visual, item.thumb, view);
  const hit = hitButton(host, [x - 67, y, 134, 181], click, item.name, 75);
  hit.dataset.focusKey = `student:${item.key}`;
  hit.setAttribute("aria-pressed", String(selected));
  observePicture(hit, item.thumb);
  return hit;
}

/**
 * Draw a panel with a title tab. UIPopup_Formation_CharEdit's panel and its tab label keep the header's bounds.
 * @param {number[]} box [x, y, w, h] of the panel.
 * @returns {Promise<void>} Settles when it has finished.
 */
export async function panel(host, name, [x, y, width, height], title) {
  await ready();
  const tree = clone(NGUI.find(assets.formation, "Center/Popup/RightBg"));
  tree.name = name;
  tree.pos = [0, 0];
  tree.children = tree.children.filter((node) => node.name === "Bg_W");
  const body = tree.widgets.find((w) => "sprite" in w);
  Object.assign(body, { w_: width / S, h_: height / S, depth: 15 });
  const inset = NGUI.find(tree, "Bg_W");
  inset.pos = [0, -36];
  Object.assign(
    inset.widgets.find((w) => "sprite" in w),
    { w_: width / S - 20, h_: height / S - 92, depth: 16 },
  );
  const label = clone(NGUI.find(assets.formation, "Center/Popup/RightBg/AssistTab/Tab_My/Tab_OFF/Label_Locale"));
  label.name = "Title";
  label.pos = [0, height / S / 2 - 37];
  const text = label.widgets.find((w) => "text" in w);
  NGUI.fitLabel(text, title, 42, 28, width / S - 64, 1);
  Object.assign(text, { h_: 56, depth: 40, pivot: 4, align: 0 });
  tree.children.push(label);
  await NGUI.render(tree, host, { scale: S, origin: [x + width / 2, y + height / 2] });
}

/**
 * Draw the student list toolbar over a list: segment filters, search, sort and order.
 * @param {{change: Function, display: Function, search: Function}} actions
 * @param {object} [options]
 * @param {number} [options.x] The toolbar's left edge.
 * @param {number} [options.scale] The toolbar's size under the width's fit (the memorial editor's one size
 *     down).
 */
export async function studentListToolbar(
  host,
  view,
  searching,
  actions,
  { x = 115, y = 206, width = 1685, scale: k = 1 } = {},
) {
  await ready();
  const lay = toolbarLayout(view, { title: "", collection: assets?.collection }),
    tree = toolbarTree(assets.collection, assets.checkbox, view, searching, lay);
  tree.pos = [0, 0];
  tree.children = tree.children.filter((n) =>
    ["Menubar", "ModFilter", "RecruitFilter", "SearchBtn", "SortBtn", "OrderBtn"].includes(n.name),
  );
  const menu = NGUI.find(tree, "Menubar");
  menu.children = menu.children.filter((child) => child.name === "Merge");
  const span = 1412 - lay.cbLeft,
    scale = Math.min(1660 / 2840, width / (span + 28)) * k;
  const origin = [x + (width - span * scale) / 2 - lay.cbLeft * scale, y - 273.5 * scale];
  const frame = clone(NGUI.find(assets.collection, "ListBG"));
  frame.name = "StudentHallToolbarBG";
  frame.pos = [0, 0];
  frame.children = [];
  Object.assign(
    frame.widgets.find((w) => "sprite" in w),
    { w_: width / scale, h_: 140 },
  );
  await NGUI.render(frame, host, { scale, origin: [x + width / 2, y], z: 55 });
  await NGUI.render(tree, host, { scale, origin, z: 65 });
  const hit = (x, width, action, name, key, pressed) => {
    const button = hitButton(
      host,
      [origin[0] + (x - width / 2) * scale, y - 58 * scale, width * scale, 116 * scale],
      action,
      name,
      90,
    );
    button.dataset.focusKey = key;
    if (pressed != null) button.setAttribute("aria-pressed", String(pressed));
    return button;
  };
  ["all", "mods", "none"].forEach((value, i) =>
    hit(
      lay.seg1 - (2.5 - i) * lay.segW,
      lay.segW,
      () => actions.change({ mods: value }),
      T(["seg.all", "seg.mods", "seg.noMods"][i]),
      `mods:${value}`,
      view.mods === value,
    ),
  );
  ["all", "yes", "no"].forEach((value, i) =>
    hit(
      lay.seg2 - (2.5 - i) * lay.segW,
      lay.segW,
      () => actions.change({ releaseStatus: value }),
      T(["seg.all", "seg.recruit", "seg.noRecruit"][i]),
      `releaseStatus:${value}`,
      view.releaseStatus === value,
    ),
  );
  hit(
    lay.cbLeft + lay.cbW / 2,
    lay.cbW,
    () => actions.change({ groupAlts: !view.groupAlts }),
    T("studentList.merge"),
    "student-hall-merge",
    view.groupAlts,
  );
  hit(lay.search, 150, actions.search, T("studentList.search"), "student-hall-search-toggle", searching);
  hit(lay.sort, lay.sortW, actions.display, T("display.title"), "student-hall-display");
  hit(
    lay.order,
    243,
    () => actions.change({ order: view.order === "desc" ? "asc" : "desc" }),
    T(view.order === "desc" ? "studentList.desc" : "studentList.asc"),
    "student-hall-order",
  );
}

/**
 * The tree of a row's plate: the collection sort plate supplies its white sliced body, native incline and
 * shadow.
 * @param {number[]} box [w, h] of the plate.
 * @returns {NguiNode}
 */
export function rowPlateTree(collection, [width, height], margin = 32) {
  const tree = clone(NGUI.find(collection, "SeletControl/TopMenu/SortBtn/Btn_Normal"));
  tree.name = "PortraitRow";
  tree.pos = [0, 0];
  tree.children = [];
  const body = tree.widgets.find((widget) => "sprite" in widget);
  const overhang = height * Math.abs(Math.tan(((body.incline || 0) * Math.PI) / 180));
  Object.assign(body, { w_: (width - margin * 2 - overhang) / S, h_: height / S, depth: 1 });
  return tree;
}
/**
 * Draw a row's plate.
 * @param {number[]} box [w, h] of the plate.
 * @returns {Promise<RenderView>}
 */
export async function rowPlate(host, [width, height]) {
  await ready();
  return NGUI.render(rowPlateTree(assets.collection, [width, height]), host, {
    scale: S,
    origin: [width / 2, height / 2],
  });
}

/**
 * Make a virtual list: it constructs only the visible rows or columns and one overscan neighbour. virtualArea
 * builds only visible rows or columns and one overscan neighbour; nested portrait strips keep their own
 * offsets.
 * @param {number[]} box
 * @param {number} pitch The distance between two items.
 * @param {(index: number, signal: AbortSignal) => Promise<void>|void} render Draws item `index`.
 * @param {object} [options]
 * @param {string} [options.key] A key that keeps the scroll position between drawings.
 * @param {Map<string, number>} [options.positions]
 * @param {(error: Error) => void} [options.onError]
 * @returns {Promise<void>[]}
 */
export function virtualArea(
  host,
  box,
  count,
  pitch,
  render,
  { key, horizontal = false, signal, positions = new Map(), onError = console.error } = {},
) {
  const inner = area(host, box, horizontal ? box[3] : Math.max(box[3], count * pitch), key, {
    horizontal,
    width: horizontal ? Math.max(box[2], count * pitch) : box[2],
  });
  const scroll = inner.parentElement,
    mounted = new Map();
  let timer,
    disposed = false;
  const clamp = (value) =>
    horizontal
      ? [Math.max(0, Math.min(Math.max(0, count * pitch - box[2]), value[0])), 0]
      : [0, Math.max(0, Math.min(Math.max(0, count * pitch - box[3]), value[1]))];
  let logical = clamp(positions.get(key) || [0, 0]);
  if (scroll.isConnected) [scroll.scrollLeft, scroll.scrollTop] = logical;
  const remember = () => {
    if (scroll.isConnected) logical = [scroll.scrollLeft, scroll.scrollTop];
    positions.set(key, [...logical]);
  };
  const offsetOf = () =>
    scroll.isConnected ? (horizontal ? scroll.scrollLeft : scroll.scrollTop) : logical[horizontal ? 0 : 1];
  virtualControls.set(scroll, {
    sync() {
      logical = clamp(positions.get(key) || logical);
      if (scroll.isConnected) [scroll.scrollLeft, scroll.scrollTop] = logical;
    },
    commit() {
      positions.set(key, [...logical]);
      [scroll.scrollLeft, scroll.scrollTop] = logical;
    },
  });
  const update = () => {
    if (disposed) return [];
    const offset = offsetOf(),
      extent = horizontal ? box[2] : box[3];
    const first = Math.max(0, Math.floor(offset / pitch) - 1),
      last = Math.min(count, Math.ceil((offset + extent) / pitch) + 1);
    for (const [index, cell] of mounted)
      if (
        (index < first || index >= last) &&
        !cell.host.querySelector?.('[data-reordering="true"]') &&
        !cell.host.querySelector?.('[data-pointer-owned="true"]')
      ) {
        cell.controller.abort();
        cell.host.remove();
        mounted.delete(index);
      }
    const pending = [];
    for (let index = first; index < last; index++)
      if (!mounted.has(index)) {
        const cell = document.createElement("div"),
          controller = new AbortController();
        Object.assign(cell.style, {
          position: "absolute",
          left: `${horizontal ? index * pitch : 0}px`,
          top: `${horizontal ? 0 : index * pitch}px`,
          width: `${horizontal ? pitch : box[2]}px`,
          height: `${horizontal ? box[3] : pitch}px`,
        });
        inner.append(cell);
        const item = { host: cell, controller, pending: null };
        mounted.set(index, item);
        item.pending = Promise.resolve(render(cell, index, controller.signal)).catch((error) => {
          if (!controller.signal.aborted) {
            onError(error);
            throw error;
          }
        });
        pending.push(item.pending);
      }
    return pending;
  };
  visibleReadiness.set(scroll, async (prepareSignal) => {
    if (disposed) return;
    await Promise.all([inner.ready, ...update()]);
    const offset = offsetOf(),
      extent = horizontal ? box[2] : box[3];
    const visible = [...mounted].filter(([index]) => index * pitch < offset + extent && (index + 1) * pitch > offset);
    await Promise.all(
      visible.map(async ([, cell]) => {
        await cell.pending;
        await prepareVisible(cell.host, prepareSignal);
      }),
    );
  });
  const onScroll = () => {
    remember();
    clearTimeout(timer);
    timer = setTimeout(
      () =>
        prepareVisible(scroll, signal).catch((error) => {
          if (!signal?.aborted) onError(error);
        }),
      24,
    );
  };
  scroll.addEventListener("scroll", onScroll);
  const dispose = () => {
    if (disposed) return;
    remember();
    disposed = true;
    clearTimeout(timer);
    scroll.removeEventListener("scroll", onScroll);
    for (const cell of mounted.values()) cell.controller.abort();
    mounted.clear();
    signal?.removeEventListener("abort", dispose);
  };
  signal?.addEventListener("abort", dispose, { once: true });
  if (signal?.aborted) dispose();
  return { inner, ready: Promise.all([inner.ready, ...update()]), dispose };
}

/**
 * Draw the order button of a toolbar.
 * @param {boolean} ascending Whether the order is ascending (the up arrow shows).
 * @param {number[]} box [x, y, w, h] of the button.
 */
export async function orderButton(host, ascending, action, [x, y, width, height]) {
  await ready();
  const tree = orderBody(assets.collection, ascending);
  tree.name = "StudentHallOrder";
  tree.pos = [0, 0];
  const body = tree.widgets.find((widget) => "sprite" in widget);
  const ratio = Math.min(width / (body.w_ * S), height / (body.h_ * S));
  tree.scale = [ratio, ratio];
  const view = await NGUI.render(tree, host, { scale: S, origin: [x + width / 2, y + height / 2], z: 65 });
  return Popup.hit(host, view, "StudentHallOrder", action, {
    name: T(ascending ? "studentList.asc" : "studentList.desc"),
    action: "student-hall-order",
    z: 90,
  });
}

/**
 * Update a modal's footer action: its label, handler and whether it is enabled.
 * @returns {Promise<void>} Settles when it has finished.
 */
export async function updateAction(host, name, label, action, enabled) {
  const hit = [...host.querySelectorAll("button[data-action]")].find((button) => button.dataset.action === name);
  if (!hit) return;
  const box = [hit.style.left, hit.style.top, hit.style.width, hit.style.height].map(parseFloat),
    owner = hit.parentElement;
  const next = document.createElement("div");
  const draw = hit.dataset.retainedButton === "true" ? retainedButton : button;
  await draw(next, name, label, box, action, { enabled });
  if (!hit.isConnected) return;
  for (const element of owner.querySelectorAll("[data-path]"))
    if (element.dataset.path === name || element.dataset.path.startsWith(name + "/")) element.remove();
  hit.remove();
  owner.append(...next.childNodes);
}

// Prefabs and derived UI values belong to the selected installation.
NGUI.onResourceChange?.(() => {
  assets = null;
});
