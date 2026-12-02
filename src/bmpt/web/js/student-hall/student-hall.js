// Student Hall: UILobby controls, independent drafts, and modal resource editors built from native game prefabs.
import * as NGUI from "../ui/ngui.js";
import { bindCorner } from "../window/corner-layout.js";
import * as Loading from "../app/loading.js";
import * as Popup from "../ui/popup.js";
import * as UI from "./student-hall-ui.js";
import * as Backgrounds from "./student-hall-backgrounds.js";
import {
  createDraft,
  sourceKey,
  contentBounds,
  portraitSelection,
  portraitReplacements,
} from "./student-hall-chibi.js";
import { openPicker } from "./student-hall-picker.js";
import { createDialogue } from "./student-hall-dialogue.js";
import { createPortraits } from "./student-hall-portraits.js";
import { alignIcon } from "./student-hall-icons.js";
import { createMemorialPool } from "./student-hall-memorial.js";
import { createFullscreen } from "./student-hall-fullscreen.js";
import { createSceneCamera, sceneRect, sceneViewport } from "./student-hall-camera.js";
import { dialogueText } from "../detail/dialogue-text.js";
import { bindPortraitPointer, portraitRect } from "./student-hall-framing.js";
import { rpc } from "../core/api.js";
import { T, L, errorText, language } from "../core/i18n.js";
import { clone, S, hitButton, text } from "../core/util.js";
import { lazyThumbnail } from "../ui/lazy-thumbnail.js";
import { thumbnailScope } from "../detail/thumbs.js";
import { CONTROL, XS_BUTTON, SPACE } from "../ui/ui-tokens.js";
import { row } from "../ui/ui-grid.js";
import { toolbarBox, renderPortraitActions, createHoverOwner } from "./student-hall-portrait-toolbar.js";

let ctx, store, options, root, art, chrome, hits, subtitle, layouts, dialogue, fullscreen, sceneCamera;
let optionsRead = null,
  optionsAgain = false;
let page = 0,
  scene = 0,
  toolbar = 0,
  hitGeneration = 0,
  abort,
  portraits,
  selected = null,
  editor = null,
  leavePrompt = null;
let saving = Promise.resolve(),
  leavePending = null,
  leaveResolve = null,
  pendingWrites = 0,
  needsSettlement = false;
let sceneMode = null,
  backgroundHost = null,
  portraitHost = null,
  backgroundName = null,
  actorHover = null,
  portraitSceneHost = null,
  memorials = null,
  sceneCover = null;
// The portraits' own controller: a scene's end ends them, unless they were parked (kept for the way back).
let portraitControl = null,
  parked = null;
const backgroundCache = new Map(),
  revisions = new WeakMap();
const memorialCaptions = new WeakMap();
const lineLanguage = () =>
  ({ "en-US": "en", "zh-CN": "zh-CN", "zh-TW": "zh-TW", "ja-JP": "ja", "ko-KR": "ko", "th-TH": "th" })[language()] ||
  "en";
// User-selected Common atlas icons; dimensions are the authored sprite sizes.
const ACTION_ICONS = {
  Layout: ["Cafe_Icon_NameEdit", 50, 50],
  Background: ["Cafe_Icon_Photo", 120, 104],
  Adjust: null,
  Add: null,
};
// The stacked icons include translucent backplates; their full visible outline supplies the visual center.
const ACTION_OPTICS = {
  Layout: { center: "bounds", alphaCutoff: 32 },
  Background: { center: "bounds", alphaCutoff: 32, height: 48 * S * 1.08 },
  Add: { center: "bounds", alphaCutoff: 32 },
  Adjust: { center: "bounds", alphaCutoff: 32 },
  Fullscreen: { center: "bounds", alphaCutoff: 32 },
};
// UILobby Able_Count/Bg keeps its own 156 x 104-unit body; ACTION_ICONS keeps the authored sprite sizes above.
// The toolbar's icon buttons (Layout, Background, Mode, Fullscreen; Add and Adjust) are drawn at this opacity.
export const ICON_OPACITY = 0.9;
/** Whether a toolbar action is an icon button (the text buttons are Cancel and Save). */
export const isIconAction = (name) => name === "Mode" || name === "Fullscreen" || Object.hasOwn(ACTION_ICONS, name);
/** Move a button's drawn elements into one layer at ICON_OPACITY, so the button fades as a whole. */
function fadeButton(host, view, name) {
  const prefix = `StudentHall/${name}`,
    layer = document.createElement("div");
  Object.assign(layer.style, {
    position: "absolute",
    inset: "0",
    opacity: String(ICON_OPACITY),
    pointerEvents: "none",
  });
  layer.dataset.fade = name;
  for (const [path, entry] of view.nodes)
    if (path === prefix || path.startsWith(`${prefix}/`)) layer.append(...entry.els);
  host.append(layer);
}
const TOOLBAR = Object.freeze({
  right: 1875,
  gap: SPACE.m * S,
  iconWidth: 156 * S,
  width: (4 * 156 + 2 * SPACE.m + SPACE.l) * S,
});
const current = () => store.current();
const editing = () => store?.kind() === "layout";
const arranging = () => editing() && !fullscreen?.active();
const choiceOf = (entry, kind = "portrait") =>
  options.choices.find((choice) => choice.resourceType === kind && sourceKey(choice) === sourceKey(entry));
const titleOf = (choice) =>
  choice ? [L(choice.names)?.full || choice.alt, choice.name].filter(Boolean).join(" - ") : T("studentHall.missing");
const fail = (error) => {
  if (root && error?.name !== "AbortError") Popup.notify(errorText(error), { kind: "error", error });
};
function layer(parent, className = "layer-host", z = null) {
  const element = document.createElement("div");
  element.className = className;
  Object.assign(element.style, { position: "absolute", inset: "0", ...(z === null ? {} : { zIndex: String(z) }) });
  parent.append(element);
  return element;
}
function closeEditor() {
  editor?.close();
  editor = null;
}
// Ends the portraits with the scene unless they are the parked ones by then.
function bindPortraits(signal, control) {
  signal.addEventListener(
    "abort",
    () => {
      if (parked?.control !== control) control.abort();
    },
    { once: true },
  );
}
function releaseParked() {
  const kept = parked;
  parked = null;
  if (!kept) return;
  kept.portraits.dispose();
  kept.control.abort();
  kept.sceneHost.remove?.();
}
// Leaving the Student Hall for another screen keeps its loaded portraits, stopped and detached, so the way back
// draws them at once instead of building every player again (a second or more per portrait with large mods). Only
// a settled portrait scene is kept, and none with Free Memory Automatically on; anything else is freed as before.
function parkPortraits() {
  if (ctx?.prefs?.freeMemory === true) return;
  if (sceneMode !== "portraits" || !portraits?.allowed || portraits.busy?.() || !portraitSceneHost || !portraitControl)
    return;
  releaseParked();
  portraits.setActive?.(false);
  portraitSceneHost.remove();
  const kept = backgroundName !== null && backgroundCache.get(backgroundName);
  parked = {
    portraits,
    control: portraitControl,
    sceneHost: portraitSceneHost,
    backgroundHost,
    portraitHost,
    backgroundName,
    background: kept || null,
  };
  portraits = null;
  portraitControl = null;
  portraitSceneHost = backgroundHost = portraitHost = null;
  backgroundName = null;
  backgroundCache.clear();
}
// Takes the parked portraits back when their sources are unchanged; otherwise frees them for a fresh load.
async function adoptParked(signal) {
  const kept = parked;
  parked = null;
  let valid = false;
  try {
    valid = await kept.portraits.revalidate({ signal });
  } catch (error) {
    console.warn("Student Hall portraits not kept", error);
  }
  if (!valid || signal.aborted || !root || portraits) {
    kept.portraits.dispose();
    kept.control.abort();
    kept.sceneHost.remove?.();
    return false;
  }
  portraits = kept.portraits;
  portraitControl = kept.control;
  bindPortraits(signal, kept.control);
  portraitSceneHost = kept.sceneHost;
  backgroundHost = kept.backgroundHost;
  portraitHost = kept.portraitHost;
  backgroundName = kept.backgroundName;
  if (kept.background) backgroundCache.set(kept.backgroundName, kept.background);
  portraitSceneHost.style.visibility = "hidden";
  art.append(portraitSceneHost);
  dialogue = makeDialogue(signal);
  return true;
}
function makeDialogue(signal) {
  return createDialogue({
    host: subtitle,
    actorOf: (item) => ({ actor: portraits?.actors.get(item.id), rect: rectOf(item) }),
    choiceOf,
    info: () => ctx.info,
    prefs: () => ctx.prefs,
    onError: fail,
    signal,
    bounds: contentBounds(
      root.getBoundingClientRect(),
      [...chrome.querySelectorAll("button")].map((button) => button.getBoundingClientRect()),
      document.querySelector(".nav")?.getBoundingClientRect(),
    ),
  });
}
function clearPortraitScene() {
  dialogue?.dispose();
  dialogue = null;
  portraits?.dispose();
  portraits = null;
  portraitControl?.abort();
  portraitControl = null;
  portraitSceneHost?.remove();
  portraitSceneHost = null;
  backgroundHost = portraitHost = null;
  backgroundName = null;
  backgroundCache.clear();
}
function stopScene() {
  ++scene;
  abort?.abort();
  abort = null;
  clearPortraitScene();
  memorials?.dispose();
  memorials = null;
  sceneCover?.remove();
  sceneCover = null;
  sceneMode = null;
}
function freezeScene() {
  if (sceneCover || !sceneMode) return;
  const cover = layer(root, "", 3);
  cover.inert = true;
  cover.style.pointerEvents = "none";
  for (const source of [art, hits, subtitle]) {
    const copy = source.cloneNode(true),
      originals = source.querySelectorAll("canvas"),
      copies = copy.querySelectorAll("canvas");
    copies.forEach((canvas, index) => {
      canvas.width = originals[index].width;
      canvas.height = originals[index].height;
      if (canvas.width && canvas.height) canvas.getContext("2d").drawImage(originals[index], 0, 0);
    });
    copy.style.pointerEvents = "none";
    cover.append(copy);
  }
  sceneCover = cover;
}

async function persist(value, owner = store) {
  const snapshot = clone(value),
    editorHost = editor?.modal?.host,
    wasInert = editorHost?.inert;
  pendingWrites++;
  if (editorHost) editorHost.inert = true;
  renderChrome().catch(fail);
  const pending = saving
    .catch(() => {})
    .then(async () => {
      const revision = revisions.get(owner) ?? owner.saved().revision;
      const result = await rpc("studentHall.update", { value: snapshot, revision });
      revisions.set(owner, result.revision);
      return result;
    });
  saving = pending;
  try {
    return await pending;
  } finally {
    pendingWrites--;
    if (editorHost?.isConnected) editorHost.inert = wasInert;
    if (root) renderChrome().catch(fail);
  }
}
async function saveDraft({ render = true } = {}) {
  if (pendingWrites) return;
  const gen = page,
    owner = store;
  const result = await persist(owner.current(), owner);
  if (gen !== page || owner !== store || !root) return;
  owner.accept(result);
  selected = null;
  closeEditor();
  if (render) await renderScene();
}
async function cancelDraft() {
  if (!root || pendingWrites) return;
  store.cancel();
  selected = null;
  closeEditor();
  await renderScene();
}
function controls() {
  const portraitMode = current().mode === "portraits",
    actions = [];
  if (editing())
    actions.push(
      ["Add", "studentHall.addPortraits", 0, 0, () => addPortraits()],
      ["Background", "studentHall.background", 0, 0, () => chooseBackground()],
    );
  else if (portraitMode)
    actions.push(
      [
        "Layout",
        "studentHall.changeLayout",
        0,
        0,
        async () => {
          store.begin("layout");
          await renderScene();
        },
      ],
      ["Background", "studentHall.background", 0, 0, () => chooseBackground()],
    );
  else actions.push(["Adjust", "studentHall.adjust", 0, 0, () => adjustMemorials()]);
  const width = TOOLBAR.iconWidth,
    h = CONTROL.toolbar.h * S;
  const local = row(
    actions.map(() => ({ w: width, h })),
    { gap: TOOLBAR.gap },
  );
  const navigation = row(
    [
      { w: width, h },
      { w: width, h },
    ],
    { gap: TOOLBAR.gap },
  );
  const groups = row([local, navigation], {
    x: TOOLBAR.right - TOOLBAR.width,
    w: TOOLBAR.width,
    gap: SPACE.l * S,
    justify: "end",
  });
  local.boxes.forEach((box, i) => {
    actions[i][2] = groups.boxes[0].x + box.x;
    actions[i][3] = box.w;
  });
  const [modeBox, fullBox] = navigation.boxes.map((box) => ({ ...box, x: groups.boxes[1].x + box.x }));
  actions.push([
    "Mode",
    portraitMode ? "studentHall.memorial" : "studentHall.portraits",
    modeBox.x,
    width,
    () => setMode(portraitMode ? "memorialLobby" : "portraits"),
  ]);
  actions.push(["Fullscreen", "memorialLobby.fullscreen", fullBox.x, width, () => fullscreen?.enter()]);
  if (editing()) {
    const width = (TOOLBAR.width - TOOLBAR.gap) / 2,
      left = TOOLBAR.right - TOOLBAR.width;
    const pair = row(
      [
        { w: width, h: CONTROL.buttonXS.h * S },
        { w: width, h: CONTROL.buttonXS.h * S },
      ],
      { x: left, gap: TOOLBAR.gap },
    );
    actions.push(
      ["Cancel", "popup.cancel", pair.boxes[0].x, width, () => cancelDraft(), true, 230],
      ["Save", "popup.save", pair.boxes[1].x, width, () => saveDraft(), true, 230],
    );
  }
  return actions;
}

function homeControl(name, caption, x, width, enabled = true, y = 145, fit = null) {
  const tree = clone(
    NGUI.find(
      layouts.home,
      name === "Fullscreen" ? "Front/Right/Btn_Screen_On" : "Front/Right/Btn_RotateSpine/ConditionRoot/Able_Count",
    ),
  );
  const iconAction = Object.hasOwn(ACTION_ICONS, name),
    iconOnly = isIconAction(name);
  tree.name = name;
  tree.pos = [(x + width / 2 - 960) / S, (540 - y) / S];
  tree.children = tree.children.filter((node) =>
    (iconOnly ? ["Bg", "Icon"] : ["Bg", "Label_SpineCount"]).includes(node.name),
  );
  Object.assign(
    NGUI.find(tree, "Bg").widgets.find((w) => "sprite" in w),
    { w_: width / S, h_: iconOnly ? CONTROL.toolbar.h : CONTROL.buttonXS.h },
  );
  const dutyIcon = NGUI.find(
    layouts.home,
    `Front/NUITop/Top/Right/Btn_LobbyCharacter/${enabled ? "Able" : "Disable"}/Icon`,
  );
  const tint = dutyIcon.widgets.find((widget) => "sprite" in widget).color;
  if (iconAction) {
    const chosen = ACTION_ICONS[name];
    if (chosen) {
      const icon = NGUI.find(tree, "Icon").widgets.find((widget) => "sprite" in widget);
      [icon.sprite, icon.w_, icon.h_] = chosen;
      icon.color = tint;
    } else tree.children = tree.children.map((node) => (node.name === "Icon" ? clone(dutyIcon) : node));
  }
  if (iconOnly) {
    const node = NGUI.find(tree, "Icon"),
      widget = node.widgets.find((item) => "sprite" in item);
    const size = 76 / Math.max(widget.w_, widget.h_);
    widget.w_ *= size;
    widget.h_ *= size;
    widget.color = tint;
    node.pos = [0, 0];
    node.scale = [1, 1];
  } else {
    const fitted =
      fit ||
      NGUI.fitGroup([caption], CONTROL.buttonXS.fs, XS_BUTTON.fsMin, width / S - 2 * CONTROL.buttonXS.pad, 2, {
        maxH: CONTROL.buttonXS.h - XS_BUTTON.boxInsetH,
      })[0];
    const label = NGUI.find(tree, "Label_SpineCount");
    // Bg carries a drop shadow under its body: keep the prefab's lift so the caption centres on the body
    label.pos = [0, label.pos?.[1] ?? 0];
    label.scale = [1, 1];
    text(tree, "Label_SpineCount", fitted.text, {
      w_: width / S - XS_BUTTON.boxInsetW,
      h_: CONTROL.buttonXS.h - XS_BUTTON.boxInsetH,
      fontSize: fitted.fs,
      pivot: 4,
      align: 2,
    });
  }
  if (!enabled)
    for (const node of tree.children)
      if (node.name !== "Bg") for (const widget of node.widgets) if (widget.color) widget.color = tint;
  return tree;
}
async function renderChrome({ publish = true } = {}) {
  if (!root || !layouts) return;
  const gen = page,
    version = ++toolbar,
    mode = current().mode,
    destination = document.createElement("div");
  Object.assign(destination.style, { position: "absolute", inset: "0" });
  const actionHost = document.createElement("div");
  Object.assign(actionHost.style, { position: "absolute", inset: "0" });
  destination.append(actionHost);
  const actions = controls(),
    textActions = actions.filter((action) => action[6]);
  const fits = textActions.length
    ? NGUI.fitGroup(
        textActions.map(([, key]) => T(key)),
        CONTROL.buttonXS.fs,
        XS_BUTTON.fsMin,
        textActions[0][3] / S - 2 * CONTROL.buttonXS.pad,
        2,
        { maxH: CONTROL.buttonXS.h - XS_BUTTON.boxInsetH },
      )
    : [];
  const nodes = actions.map(([name, key, x, width, , enabled, y]) =>
    homeControl(
      name,
      T(key),
      x,
      width,
      enabled !== false && pendingWrites === 0,
      y,
      fits[textActions.findIndex((action) => action[0] === name)],
    ),
  );
  const view = await NGUI.render(NGUI.node("StudentHall", [0, 0], [], nodes), actionHost, {
    scale: S,
    origin: [960, 540],
  });
  bindCorner(
    actionHost,
    [TOOLBAR.right - TOOLBAR.width, 145 - (CONTROL.toolbar.h * S) / 2, TOOLBAR.width, CONTROL.toolbar.h * S],
    { corner: "top-right", immersive: false },
  );
  await Promise.all(
    actions
      .filter(([name]) => isIconAction(name))
      .map(([name, , , , , enabled]) =>
        alignIcon(view, `StudentHall/${name}/Icon`, `StudentHall/${name}/Bg`, {
          height: 48 * S,
          maxWidth: 104 * S,
          enabled: enabled !== false && !pendingWrites,
          ...ACTION_OPTICS[name],
        }),
      ),
  );
  // the icon buttons stand over the scene at ICON_OPACITY, each faded as one so its icon does not show its body
  for (const [name] of actions.filter(([name]) => isIconAction(name))) fadeButton(actionHost, view, name);
  const run = (action) => () => {
    if (gen === page && version === toolbar && root && pendingWrites === 0) Promise.resolve(action()).catch(fail);
  };
  for (const [name, key, , , action, enabled] of actions) {
    const button = Popup.hit(actionHost, view, `StudentHall/${name}/Bg`, run(action), {
      name: T(key),
      action: `studentHall-${name.toLowerCase()}`,
    });
    if (button) button.disabled = enabled === false || pendingWrites > 0;
  }
  if (mode === "memorialLobby" && current().memorialLobbies.length) {
    const arrows = await NGUI.render(
      NGUI.node("StudentHall", [0, 0], [], [clone(NGUI.find(layouts.home, "Front/Btn_Arrow"))]),
      destination,
      { scale: S, origin: [960, 540] },
    );
    Popup.hit(
      destination,
      arrows,
      "StudentHall/Btn_Arrow/Pos_prev/Btn_prev/Btn_prev",
      run(() => step(-1)),
      { name: T("studentHall.previous"), action: "student-hall-previous" },
    );
    Popup.hit(
      destination,
      arrows,
      "StudentHall/Btn_Arrow/Pos_Next/Btn_Next/Btn_Next",
      run(() => step(1)),
      { name: T("studentHall.next"), action: "student-hall-next" },
    );
  }
  if (editing())
    await UI.scaleControl(
      actionHost,
      current().portraitScale,
      (value) => {
        if (gen !== page || version !== toolbar || !root || !editing() || pendingWrites) return;
        current().portraitScale = value;
        portraits?.setScale?.(value);
        renderHits();
      },
      {
        enabled: () => gen === page && version === toolbar && !!root && pendingWrites === 0,
        box: [TOOLBAR.right - TOOLBAR.width, 315, TOOLBAR.width],
      },
    );
  if (gen === page && version === toolbar && root) {
    if (publish) chrome.replaceChildren(destination);
    return destination;
  }
  return null;
}
async function setMode(mode) {
  const gen = page;
  if (mode === current().mode || !(await canLeave()) || gen !== page || !root) return;
  const next = clone(store.saved());
  next.mode = mode;
  const result = await persist(next);
  if (gen !== page || !root) return;
  store.accept(result);
  await renderScene();
}
async function step(delta) {
  if (!root || pendingWrites || store.kind()) return;
  const gen = page,
    next = clone(store.saved()),
    list = next.memorialLobbies;
  if (!list.length) return;
  const at = Math.max(
    0,
    list.findIndex((entry) => entry.id === next.active),
  );
  next.active = list[(at + delta + list.length) % list.length].id;
  const result = await persist(next);
  if (gen !== page || !root) return;
  store.accept(result);
  await renderScene();
}
function rectOf(entry) {
  const rect = portraitRect(entry, portraits?.actors.get(entry.id)?.bounds, current().portraitScale);
  return sceneCamera && current().mode === "portraits" && !editing() ? sceneRect(rect, sceneCamera.view()) : rect;
}
function paintSceneView(view, immediate = false) {
  portraits?.setView?.(sceneViewport(view), { draw: immediate });
  if (backgroundHost)
    Object.assign(backgroundHost.style, {
      transformOrigin: "0 0",
      transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`,
    });
  if (!root || !store || current().mode !== "portraits") return;
  for (const button of hits.querySelectorAll("[data-entry]")) {
    const entry = current().portraits.find((item) => item.id === button.dataset.entry);
    if (!entry) continue;
    const rect = rectOf(entry);
    Object.assign(button.style, {
      left: `${rect.x}px`,
      top: `${rect.y}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
    });
  }
  dialogue?.reposition?.();
}
function selectPortrait(type, id = null) {
  selected = portraitSelection(selected, { type, id, ids: current().portraits.map((entry) => entry.id) });
  portraits?.setSelection?.(arranging() ? selected : null);
  actorHover?.pin(selected);
  for (const button of hits?.querySelectorAll?.("[data-entry]") || [])
    button.setAttribute("aria-pressed", String(arranging() && selected === button.dataset.entry));
}
function renderHits(host = hits) {
  if (!editing()) selected = null;
  else selected = portraitSelection(selected, { type: "redraw", ids: current().portraits.map((entry) => entry.id) });
  portraits?.setSelection?.(arranging() ? selected : null);
  const previousHover = actorHover?.snapshot(),
    focused = document.activeElement;
  const focusedKey = focused?.dataset?.focusKey,
    focusedAction = focused?.dataset?.entryAction && focused.dataset.action,
    focusedActor = focused?.dataset?.entry;
  const hitVersion = ++hitGeneration;
  actorHover = null;
  host.replaceChildren();
  if (current().mode !== "portraits") return Promise.resolve();
  let ready = Promise.resolve();
  const alive = () => hitVersion === hitGeneration && !!root;
  let palette = null,
    paletteVersion = 0,
    owner = null;
  const buttons = new Map();
  if (arranging()) {
    palette = document.createElement("div");
    palette.dataset.actorToolbar = "";
    Object.assign(palette.style, { position: "absolute", visibility: "hidden", pointerEvents: "auto", zIndex: "1000" });
    const hover = (actorHover = createHoverOwner((id) => {
      if (!alive()) return;
      const entry = current().portraits.find((item) => item.id === id),
        version = ++paletteVersion;
      owner = entry?.id || null;
      palette.style.visibility = entry ? "" : "hidden";
      palette.dataset.actorToolbar = owner || "";
      if (!entry) return;
      renderPortraitActions(palette, entry, rectOf(entry), hitVersion, () => alive() && version === paletteVersion)
        .then(() => {
          if (!alive() || version !== paletteVersion || (!focusedAction && !focusedKey) || previousHover?.owner !== id)
            return;
          palette
            .querySelector(focusedKey ? `[data-focus-key="${focusedKey}"]` : `[data-action="${focusedAction}"]`)
            ?.focus({ preventScroll: true });
        })
        .catch(fail);
    }));
    const targetActor = (target) => target?.closest?.("[data-entry]")?.dataset.entry || null;
    const updateFocus = () => {
      if (!alive()) return;
      const element = document.activeElement;
      hover.focus(palette.contains(element) ? owner : host.contains(element) ? targetActor(element) : null);
    };
    palette.addEventListener("pointerenter", () => hover.paletteEnter());
    // Capture precedes the focused actor's blur when a pointer clicks an action after keyboard selection.
    palette.addEventListener("pointerdown", () => hover.paletteEnter(), true);
    palette.addEventListener("pointerleave", (event) => {
      updateFocus();
      hover.paletteLeave(targetActor(event.relatedTarget));
    });
    palette.addEventListener("focusin", () => hover.focus(owner));
    palette.addEventListener("focusout", () => queueMicrotask(updateFocus));
  }
  if (!current().portraits.length) {
    ready = UI.button(
      host,
      "StudentHallFirstPortrait",
      T("studentHall.addPortraits"),
      [730, 560, 460, 70],
      async () => {
        if (pendingWrites) return;
        const gen = page;
        store.begin("layout");
        await renderScene();
        if (gen === page && root) addPortraits();
      },
    ).catch(fail);
  }
  for (const entry of current().portraits) {
    const rect = rectOf(entry),
      button = hitButton(
        host,
        [rect.x, rect.y, rect.width, rect.height],
        () => {
          if (arranging()) {
            if (!pendingWrites) selectPortrait("click", entry.id);
          } else dialogue?.play(entry).catch(fail);
        },
        titleOf(choiceOf(entry)),
      );
    buttons.set(entry.id, button);
    button.dataset.entry = entry.id;
    button.style.touchAction = "none";
    if (arranging()) button.style.pointerEvents = "none";
    button.setAttribute("aria-pressed", String(arranging() && selected === entry.id));
    const hover = actorHover;
    if (hover) {
      button.addEventListener("pointerenter", () => hover.actorEnter(entry.id));
      button.addEventListener("pointerleave", (event) =>
        hover.actorLeave(entry.id, palette.contains(event.relatedTarget)),
      );
      button.addEventListener("focusin", () => hover.focus(entry.id));
      button.addEventListener("focusout", () =>
        queueMicrotask(() => {
          if (!alive()) return;
          const focused = document.activeElement;
          hover.focus(
            palette.contains(focused) ? owner : host.contains(focused) ? focused?.dataset?.entry || null : null,
          );
        }),
      );
    }
  }
  if (arranging()) {
    portraits?.preparePick?.();
    const surface = document.createElement("div");
    surface.dataset.portraitSurface = "";
    Object.assign(surface.style, { position: "absolute", inset: "0", pointerEvents: "auto", touchAction: "none" });
    host.append(surface);
    bindPortraitPointer(surface, {
      root,
      pick: (x, y) => portraits?.pick?.(x, y) || null,
      enabled: () => alive() && arranging() && !pendingWrites,
      hover: (id, target, point) => {
        if (id) {
          actorHover.actorEnter(id);
          return;
        }
        // Transparent parts of the hovered portrait's box, such as the way up to its toolbar, keep its toolbar.
        const entry = owner && current().portraits.find((item) => item.id === owner),
          rect = entry && point && rectOf(entry);
        if (
          rect &&
          point.x >= rect.x &&
          point.x <= rect.x + rect.width &&
          point.y >= rect.y &&
          point.y <= rect.y + rect.height
        )
          return;
        actorHover.actorLeave(owner, palette?.contains(target));
      },
      // Selection happens on press: the release may arrive late or only as a click (WebKit). Pressing the selected
      // portrait again clears it on release, unless the press becomes a drag.
      down: (held) => {
        const entry = current().portraits.find((item) => item.id === held.id);
        if (entry) {
          held.x = entry.x;
          held.y = entry.y;
        }
        if (held.id && held.id === selected) held.toggle = true;
        else selectPortrait("click", held.id);
      },
      move: (held, point) => {
        const entry = current().portraits.find((item) => item.id === held.id);
        if (!entry) return;
        if (!held.dragged && Math.hypot(point.x - held.start.x, point.y - held.start.y) <= 4) return;
        if (!held.dragged) {
          held.dragged = true;
          selectPortrait("drag", held.id);
        }
        entry.x = Math.max(0, Math.min(1920, held.x + point.x - held.start.x));
        entry.y = Math.max(200, Math.min(1800, held.y + point.y - held.start.y));
        portraits?.setScale?.(current().portraitScale);
        const rect = rectOf(entry),
          button = buttons.get(entry.id);
        Object.assign(button.style, { left: `${rect.x}px`, top: `${rect.y}px` });
        if (palette && owner === entry.id) {
          const box = toolbarBox(entry, rect);
          Object.assign(palette.style, { left: `${box.x}px`, top: `${box.y}px` });
        }
      },
      end: (held, point) => {
        if (held.toggle && !held.dragged && point) selectPortrait("click", held.id);
        if (alive()) renderHits();
      },
    });
  }
  if (palette) {
    host.append(palette);
    if (previousHover?.owner && buttons.has(previousHover.owner)) actorHover.restore(previousHover);
    actorHover.pin(selected);
    if (focusedActor && buttons.has(focusedActor)) buttons.get(focusedActor).focus({ preventScroll: true });
  }
  return ready;
}

function viewed(choice) {
  if (!choice || choice.resourceType !== "memorialLobby") return;
  rpc("studentHall.viewed", { alt: choice.alt, source: choice.source })
    .then((keys) => {
      if (!options || !Array.isArray(keys)) return;
      for (const source of options.choices) {
        const index = keys.indexOf(sourceKey(source));
        source.viewed = index < 0 ? null : index;
      }
    })
    .catch((error) => console.warn("StudentHall view history unavailable", error));
}
function configureMemorial(player, prefs = ctx?.prefs) {
  player.setDialogueFullscreen(!!fullscreen?.active());
  player.setVolume((prefs?.voiceVolume ?? 80) / 100, ctx?.info?.mute || prefs?.voiceMuted);
  player.setZoomLimit(prefs?.memorialLobbyZoomOut);
  player.setPostProcessing(prefs?.memorialLobbyPostProcessing !== false);
  player.setIntro(prefs?.memorialLobbyIntro !== false);
}
function refreshMemorialCaptions(player, source = memorialCaptions.get(player)) {
  if (!source || source.signal.aborted) return Promise.resolve();
  memorialCaptions.set(player, source);
  const request = (source.request = (source.request || 0) + 1),
    lang = lineLanguage();
  const pick = (line) => dialogueText(line, lineLanguage())?.text || "";
  player.setLines(undefined, pick);
  // Chinese requests also load the official Chinese script while Kivo's preferred text is being retrieved.
  return rpc(
    "memorialLobby.lines",
    { alt: source.alt, talks: source.talks, lang: lang === "zh-CN" ? "zh-TW" : lang },
    { signal: source.signal },
  ).then((lines) => {
    if (!source.signal.aborted && request === source.request && memorialCaptions.get(player) === source)
      player.setLines(lines, pick);
  });
}
async function memorial(choice, host, signal, player) {
  configureMemorial(player);
  const meta = await player.show(choice.core, host, choice.alt, {
    mod: choice.source.startsWith("mod:") ? choice.source.slice(4) : null,
    official: choice.source === "official",
    deferPlayback: true,
  });
  if (signal.aborted) throw new DOMException("Memorial load cancelled", "AbortError");
  if (!meta) throw new Error("Memorial source is unavailable");
  player.frame("full");
  player.interactive(true);
  host.querySelector(".memorial-lobby-frost")?.remove();
  if (!(await player.prepareFrame())) throw new Error("Memorial frame is unavailable");
  if (signal.aborted) throw new DOMException("Memorial load cancelled", "AbortError");
  const talks = Object.fromEntries(
    meta.sequences.map((sequence) => [sequence.anim, sequence.cues.map((cue) => cue.clip)]),
  );
  refreshMemorialCaptions(player, { alt: choice.alt, talks, signal }).catch(() => {});
  return true;
}
async function renderScene() {
  if (!root) return;
  abort ||= new AbortController();
  memorials ||= createMemorialPool({ load: memorial });
  const version = ++scene,
    gen = page,
    signal = abort.signal,
    value = current(),
    mode = value.mode,
    previousMode = sceneMode;
  if (mode === "portraits" && !portraits && parked) {
    await adoptParked(signal);
    if (signal.aborted || gen !== page || version !== scene || !root) return;
  }
  const entry = mode === "memorialLobby" && value.memorialLobbies.find((item) => item.id === value.active),
    choice = entry && choiceOf(entry, "memorialLobby");
  const background = Backgrounds.backgroundChoice(value.background, options.backgrounds),
    name = background?.name || "";
  const portraitCold = mode === "portraits" && !portraits?.allowed;
  const memoryChanged = mode === "memorialLobby" && choice && memorials.current()?.key !== sourceKey(choice);
  const resourcesChanged =
    mode !== previousMode ||
    portraitCold ||
    memoryChanged ||
    (mode === "portraits" && (portraits.needsLoad?.(value.portraits) || backgroundName !== name));
  const live = () => !signal.aborted && gen === page && version === scene && !!root;
  if (resourcesChanged) {
    freezeScene();
    portraits?.setActive?.(false);
    memorials.suspend();
    dialogue?.stop();
  }
  let nextMemory = null,
    nextBackground = null,
    temporaryHost = null;
  const prepare = async () => {
    if (mode === "portraits") {
      memorials.cancelPending();
      if (portraitCold) {
        clearPortraitScene();
        portraitSceneHost = layer(art, "memorial-lobby", 0);
        portraitSceneHost.style.visibility = "hidden";
        backgroundHost = layer(portraitSceneHost, "", 0);
        portraitHost = layer(portraitSceneHost, "", 1);
        nextBackground = document.createElement("div");
        Object.assign(nextBackground.style, { position: "absolute", inset: "0" });
        const backgroundReady = Backgrounds.render(background, nextBackground, {
          signal,
          choices: options.backgrounds,
        });
        const control = new AbortController();
        bindPortraits(signal, control);
        const actorReady = createPortraits(portraitHost, value.portraits, choiceOf, {
          signal: control.signal,
          globalScale: value.portraitScale,
          onError: fail,
          onFrame: () => sceneCamera?.flush(),
          onRecover: () => {
            // also after the portraits were parked and taken back by a later scene
            if (portraitControl === control && root) {
              clearPortraitScene();
              if (current().mode === "portraits") renderScene().catch(fail);
            }
          },
        });
        const [result] = await Promise.all([actorReady, backgroundReady]);
        if (!live()) {
          result.dispose();
          control.abort();
          return;
        }
        portraits = result;
        portraitControl = control;
        portraits.setActive?.(false);
        backgroundCache.set(name, nextBackground);
        dialogue = makeDialogue(signal);
      } else {
        nextBackground = backgroundCache.get(name);
        if (backgroundName !== name && !nextBackground) {
          nextBackground = document.createElement("div");
          Object.assign(nextBackground.style, { position: "absolute", inset: "0" });
          await Backgrounds.render(background, nextBackground, { signal, choices: options.backgrounds });
          if (!live()) return;
          backgroundCache.set(name, nextBackground);
        }
        await portraits.update(value.portraits, value.portraitScale, { retain: store.saved().portraits });
      }
    } else if (choice) {
      if (!memoryChanged && mode === previousMode) {
        memorials.cancelPending();
        nextMemory = memorials.current();
      } else {
        nextMemory = await memorials.prepare(
          choice,
          () => {
            const host = layer(art, "memorial-lobby", 1);
            host.style.visibility = "hidden";
            return host;
          },
          signal,
        );
        if (nextMemory && !memoryChanged && !(await nextMemory.player.prepareFrame())) {
          memorials.invalidate(nextMemory);
          nextMemory = null;
          throw new Error("Memorial frame is unavailable");
        }
      }
    } else {
      memorials.cancelPending();
      temporaryHost = layer(art, "", 1);
      temporaryHost.style.visibility = "hidden";
      await Backgrounds.render(background, temporaryHost, { signal, choices: options.backgrounds });
    }
    if (!live()) return;
    let nextChrome = null;
    while (live() && !nextChrome) nextChrome = await renderChrome({ publish: false });
    if (!live()) return;
    const nextHits = document.createElement("div");
    nextHits.className = "layer-host";
    Object.assign(nextHits.style, { position: "absolute", inset: "0", zIndex: "2" });
    if (mode === "portraits") await renderHits(nextHits);
    else if (!choice) {
      await UI.caption(nextHits, T(entry ? "studentHall.missing" : "studentHall.empty"), [510, 500, 900]);
      await UI.button(nextHits, "StudentHallFirstMemorial", T("studentHall.adjust"), [730, 560, 460, 70], () =>
        adjustMemorials(),
      );
    }
    if (!live()) return;
    if (mode === "portraits") {
      if (nextBackground && backgroundName !== name) {
        backgroundHost.replaceChildren(nextBackground);
        backgroundName = name;
      }
      const savedBackground = Backgrounds.backgroundChoice(store.saved().background, options.backgrounds)?.name || "";
      for (const key of backgroundCache.keys())
        if (key !== name && key !== savedBackground) backgroundCache.delete(key);
      if (editing()) dialogue?.stop();
      if (portraitSceneHost) portraitSceneHost.style.visibility = "";
      const memory = memorials.current();
      if (memory) memory.host.style.visibility = "hidden";
      portraits?.setActive?.(true);
      subtitle.style.visibility = "";
    } else {
      if (portraitSceneHost) portraitSceneHost.style.visibility = "hidden";
      subtitle.style.visibility = "hidden";
      if (nextMemory) {
        const changed = memorials.current() !== nextMemory;
        memorials.commit(nextMemory);
        nextMemory.host.style.visibility = "";
        if (resourcesChanged) configureMemorial(nextMemory.player);
        nextMemory.player.setDialogueFullscreen(!!fullscreen?.active());
        nextMemory.player.resume();
        if (changed) viewed(choice);
      } else if (temporaryHost) {
        const memory = memorials.current();
        if (memory) memory.host.style.visibility = "hidden";
        temporaryHost.style.visibility = "";
      }
    }
    for (const child of [...art.children])
      if (child !== portraitSceneHost && child !== memorials.current()?.host && child !== temporaryHost) child.remove();
    chrome.replaceChildren(nextChrome);
    hits.replaceWith(nextHits);
    hits = nextHits;
    sceneMode = mode;
    sceneCamera?.sync({ reset: editing() });
    sceneCover?.remove();
    sceneCover = null;
  };
  try {
    if (resourcesChanged)
      await Loading.hold(prepare, {
        until: new Promise((resolve) => signal.addEventListener("abort", resolve, { once: true })),
      });
    else await prepare();
  } catch (error) {
    memorials?.discard(nextMemory);
    temporaryHost?.remove();
    if (live()) {
      sceneCover?.remove();
      sceneCover = null;
      if (previousMode === "portraits") {
        if (portraitSceneHost) portraitSceneHost.style.visibility = "";
        portraits?.setActive?.(true);
      } else memorials?.resume();
    }
    throw error;
  } finally {
    if (!live()) {
      memorials?.discard(nextMemory);
      temporaryHost?.remove();
    }
  }
}

/** Apply the settings the Student Hall's dialogue and memorial lobby take. */
export function applyPrefs(prefs) {
  if (ctx) ctx.prefs = prefs;
  if (prefs?.freeMemory === true) releaseParked();
  dialogue?.preferencesChanged();
  const memory = memorials?.current();
  if (memory) configureMemorial(memory.player, prefs);
}
function changePortrait(entry) {
  if (!arranging() || pendingWrites) return;
  const choices = portraitReplacements(entry, options.choices, current().portraits);
  if (!choices.length) return;
  closeEditor();
  const gen = page;
  editor = openPicker({
    kind: "portrait",
    choices,
    draft: store,
    onError: fail,
    isSaving: () => pendingWrites > 0,
    onDone: () => closeEditor(),
    onReplace: async (choice) => {
      if (gen !== page || !arranging() || pendingWrites || !store.replacePortrait(entry.id, choice, options.choices))
        return;
      closeEditor();
      await renderScene().catch(fail);
    },
  });
}
function addPortraits() {
  if (!editing()) store.begin("layout");
  closeEditor();
  const gen = page;
  editor = openPicker({
    kind: "portrait",
    choices: options.choices,
    draft: store,
    onError: fail,
    isSaving: () => pendingWrites > 0,
    onDone: async () => {
      if (gen !== page) return;
      closeEditor();
      await renderScene();
    },
    onChange: () => {},
  });
}
function adjustMemorials() {
  if (!root) return;
  store.begin("memorialLobby");
  closeEditor();
  editor = openPicker({
    kind: "memorialLobby",
    choices: options.choices,
    draft: store,
    onError: fail,
    isSaving: () => pendingWrites > 0,
    onSave: () => saveDraft(),
    onCancel: () => cancelDraft(),
    onChange: () => {},
  });
}

function chooseBackground() {
  closeEditor();
  const gen = page,
    work = thumbnailScope(),
    positions = new Map();
  let selectedBackground = Backgrounds.backgroundChoice(current().background, options.backgrounds)?.name || "";
  const modal = UI.createModal(T("studentHall.background"), () => close());
  const close = () => {
    work.cancel();
    modal.close();
    if (editor?.modal === modal) editor = null;
  };
  editor = { modal, close };
  const items = options.backgrounds.map((background) => ({
    key: background.name,
    label: Backgrounds.label(background),
    full: Backgrounds.label(background),
    thumb: lazyThumbnail(() => Backgrounds.preview(background, { signal: work.signal }), work.signal),
  }));
  const draw = () =>
    modal.draw(
      async (target, alive, signal) => {
        const B = UI.BACKGROUND,
          preview = UI.backgroundPreviewBox();
        // the chosen background in the gold frame (applied: the list popups' selection)
        const list = UI.virtualArea(
          target,
          UI.backgroundPickerBox(),
          Math.ceil(items.length / 2),
          B.pitch[1],
          (cell, row) =>
            Promise.all(
              items.slice(row * 2, row * 2 + 2).map((item, index) =>
                UI.card(
                  cell,
                  { ...item, applied: item.key === selectedBackground, frameCaption: false },
                  {
                    x: B.first[0] + index * B.pitch[0],
                    y: B.first[1],
                    scale: B.scale,
                    selected: false,
                    onPreview: () => {
                      selectedBackground = item.key;
                      draw().catch(fail);
                    },
                  },
                ),
              ),
            ),
          { key: "student-hall-backgrounds", signal, positions, onError: fail },
        );
        await list.ready;
        if (!alive()) return;
        // the preview in the memorial lobby card's rhombus, its caption centred under it
        await UI.previewFrame(target, preview);
        const slant = UI.PREVIEW_SLANT;
        const panel = layer(target, "", 25);
        Object.assign(panel.style, {
          inset: "auto",
          left: `${preview.left}px`,
          top: `${preview.top}px`,
          width: "1920px",
          height: "1080px",
          transform: `scale(${preview.scale})`,
          transformOrigin: "0 0",
          clipPath: `polygon(${slant}px 0, 1920px 0, ${1920 - slant}px 1080px, 0 1080px)`,
        });
        await Backgrounds.render(Backgrounds.backgroundChoice(selectedBackground, options.backgrounds), panel, {
          signal: work.signal,
          choices: options.backgrounds,
        });
        await UI.caption(
          target,
          items.find((item) => item.key === selectedBackground)?.label || "",
          [preview.left, preview.top + preview.height + UI.BACKGROUND.caption, preview.width],
          { align: 2 },
        );
      },
      [
        { label: T("popup.cancel"), fn: close, tone: "bright" },
        {
          label: T("popup.save"),
          primary: true,
          semantic: "save",
          fn: async () => {
            if (gen !== page || !root) return;
            if (store.kind()) current().background = selectedBackground;
            else {
              const next = clone(store.saved());
              next.background = selectedBackground;
              const result = await persist(next);
              if (gen !== page || !root) return;
              store.accept(result);
            }
            close();
            await renderScene();
          },
        },
      ],
      { align: "right" },
    );
  draw().catch(fail);
}
async function fullscreenExit(close) {
  const source = clone(NGUI.find(layouts.home, "Front/Right/ScreenshotMode/ModeInformation/Btn_Screen_Off"));
  source.name = "StudentHallFullscreenExit";
  source.pos = [0, 0];
  source.active = true;
  source.children = source.children.filter((node) => ["BG", "Icon"].includes(node.name));
  const body = NGUI.find(source, "BG");
  body.name = "Bg";
  body.pos = [0, 0];
  const host = document.createElement("div");
  host.className = "layer-host student-hall-fullscreen-exit";
  const view = await NGUI.render(source, host, { scale: S, origin: [TOOLBAR.right - TOOLBAR.iconWidth / 2, 145] });
  await alignIcon(view, "StudentHallFullscreenExit/Icon", "StudentHallFullscreenExit/Bg", {
    height: 48 * S,
    maxWidth: 104 * S,
    center: "bounds",
    alphaCutoff: 32,
  });
  const button = Popup.hit(host, view, "StudentHallFullscreenExit/Bg", close, {
    name: T("memorialLobby.exit"),
    action: "student-hall-fullscreen-exit",
  });
  bindCorner(host, NGUI.rect(view.nodes.get("StudentHallFullscreenExit/Bg").els[0]), { corner: "top-right" });
  return { host, button };
}
/**
 * A token for the Student Hall's state that changes whenever a close would lose something: the page, the draft, its
 * kind and the pending writes.
 */
export const closeRevision = () => JSON.stringify([page, store?.current(), store?.kind(), pendingWrites]);

/**
 * Ask whether the Student Hall may be left: unsaved changes are asked about first.
 * @returns {Promise<boolean>} True when it may.
 */
export function canLeave() {
  if (!root || !store) return Promise.resolve(true);
  if (leavePending) return leavePending;
  const gen = page;
  fullscreen?.leave({ refocus: false });
  editor?.closeNested?.();
  leavePending = (async () => {
    await saving.catch(() => {});
    if (gen !== page || !root) return true;
    if (!store.dirty()) {
      needsSettlement ||= store.kind() === "layout";
      closeEditor();
      store.cancel();
      selectPortrait("end");
      return true;
    }
    const answer = await new Promise((resolve) => {
      leaveResolve = resolve;
      const modal = UI.createModal(
        T("studentHall.unsaved"),
        () => {
          modal.close();
          leavePrompt = null;
          leaveResolve = null;
          resolve("stay");
        },
        { level: 3 },
      );
      leavePrompt = modal;
      Popup.message({
        host: modal.host,
        title: T("studentHall.unsaved"),
        width: 1450,
        lines: [T("studentHall.unsavedText")],
        captionSite: "studentHall.unsavedChanges",
        buttons: [
          { label: T("studentHall.keepEditing"), value: "stay" },
          { label: T("studentHall.discard"), value: "discard" },
          { label: T("studentHall.saveLeave"), value: "save", primary: true },
        ],
      })
        .then(({ button }) => {
          modal.close();
          leavePrompt = null;
          leaveResolve = null;
          resolve(button || "stay");
        })
        .catch((error) => {
          fail(error);
          modal.close();
          leavePrompt = null;
          leaveResolve = null;
          resolve("stay");
        });
    });
    if (answer === "stay") return false;
    if (gen !== page || !root) return true;
    needsSettlement = true;
    if (answer === "save") {
      try {
        await saveDraft({ render: false });
      } catch (error) {
        fail(error);
        return false;
      }
    } else {
      store.cancel();
      selectPortrait("end");
    }
    closeEditor();
    return true;
  })().finally(() => {
    leavePending = null;
  });
  return leavePending;
}
/**
 * Draw the scene again when a change made while the Student Hall was not shown needs it.
 * @returns {Promise<void>} Settles when it is drawn.
 */
export async function settleView() {
  if (!root || !needsSettlement) return;
  needsSettlement = false;
  await renderScene();
}
/**
 * Show the Student Hall.
 * @param {object|null} [data] The saved Student Hall data; read from the server by default.
 * @returns {Promise<void>} Settles when the Student Hall is drawn.
 */
export async function show(context, data = null) {
  hide();
  ctx = context;
  const gen = page;
  await saving.catch(() => {});
  if (gen !== page) return;
  root = document.getElementById("student-hall");
  if (!root) throw new Error("Student Hall host unavailable");
  root.replaceChildren();
  art = layer(root, "memorial-lobby", 1);
  hits = layer(root, "layer-host", 2);
  subtitle = layer(root, "layer-host", 4);
  chrome = layer(root, "layer-host student-hall-chrome", 5);
  const [saved, available, home, slot] = await Promise.all([
    data?.mode ? data : rpc("studentHall.get"),
    rpc("studentHall.options"),
    NGUI.layout("UILobby"),
    NGUI.layout("UILobbyCharacterSelectPopup_Slot"),
    UI.ready(),
  ]);
  if (gen !== page) return;
  store = createDraft(saved);
  options = available;
  layouts = { home, slot };
  fullscreen = createFullscreen({
    root,
    stage: document.getElementById("stage"),
    chrome,
    prepareExit: fullscreenExit,
    popupOpen: () => Popup.anyOpen(),
    returnFocus: () => chrome?.querySelector('[data-action="student-hall-fullscreen"]'),
    onChange: (active) => {
      memorials?.current()?.player.setDialogueFullscreen(active);
      actorHover?.clearPointer();
      renderHits();
    },
  });
  sceneCamera = createSceneCamera({
    host: root,
    enabled: () => !!store && current().mode === "portraits" && !editing(),
    blocked: () => !root || pendingWrites > 0 || Popup.anyOpen() || Loading.held() || Loading.covering(),
    onChange: paintSceneView,
  });
  document.addEventListener("keydown", onKey);
  await renderScene();
}
/**
 * Read the list of choices again, the shown scene left as it is: the mod list may have changed while it stayed
 * up.
 */
export function refreshOptions() {
  const gen = page;
  if (!root || !options) return Promise.resolve();
  // one read at a time: a change that comes while it runs is read once more after it
  if (optionsRead) {
    optionsAgain = true;
    return optionsRead;
  }
  optionsRead = (async () => {
    try {
      const available = await rpc("studentHall.options");
      if (gen === page && root) options = available;
    } catch (error) {
      console.error("Student Hall choices", error);
    } finally {
      optionsRead = null;
      if (optionsAgain) {
        optionsAgain = false;
        refreshOptions();
      }
    }
  })();
  return optionsRead;
}
function onKey(event) {
  if (
    root &&
    arranging() &&
    selected &&
    event.key === "Escape" &&
    !Popup.anyOpen() &&
    !event.defaultPrevented &&
    !event.isComposing &&
    event.keyCode !== 229
  ) {
    event.preventDefault();
    event.stopImmediatePropagation();
    selectPortrait("escape");
    return;
  }
  if (
    !root ||
    current().mode !== "memorialLobby" ||
    Popup.anyOpen() ||
    !["ArrowLeft", "ArrowRight"].includes(event.key) ||
    event.repeat
  )
    return;
  if (/INPUT|TEXTAREA|SELECT/.test(event.target?.tagName) || event.target?.isContentEditable) return;
  event.preventDefault();
  step(event.key === "ArrowLeft" ? -1 : 1).catch(fail);
}
/** Hide the Student Hall and free its portraits and memorial lobby. */
export function hide() {
  const owned = !!root;
  sceneCamera?.dispose();
  sceneCamera = null;
  fullscreen?.dispose();
  fullscreen = null;
  ++page;
  ++toolbar;
  document.removeEventListener("keydown", onKey);
  closeEditor();
  leavePrompt?.close();
  leavePrompt = null;
  leaveResolve?.("stay");
  leaveResolve = null;
  if (owned) {
    parkPortraits();
    stopScene();
  } else {
    abort?.abort();
    abort = null;
  }
  root?.replaceChildren();
  root = art = chrome = hits = subtitle = null;
  store = null;
  selected = null;
  actorHover = null;
  needsSettlement = false;
}
/** Free the portraits kept for the way back (a new game folder or library: nothing of them is reused). */
export function release() {
  releaseParked();
}
/**
 * Redraw the Student Hall's controls after a locale change.
 * @returns {Promise<void>} Settles when they are drawn.
 */
export async function relabel() {
  const gen = page;
  if (root) {
    dialogue?.relabel();
    const memory = memorials?.current();
    if (memory) refreshMemorialCaptions(memory.player).catch(() => {});
    fullscreen?.relabel(T("memorialLobby.exit"));
    await renderChrome();
    if (gen === page) await editor?.redraw?.();
  }
}

// The Student Hall's state and actions the portrait toolbar reads (student-hall-portrait-toolbar.js).
export {
  root,
  chrome,
  rectOf,
  portraits,
  current,
  store,
  changePortrait,
  options,
  hitGeneration,
  layouts,
  pendingWrites,
  arranging,
  selectPortrait,
  renderScene,
  fail,
  hits,
};
