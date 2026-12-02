// One full-quality WebGL target. Repeated sources share textures and SkeletonData, while every entry owns its pose.
import { forgetSpineAssets, loadSpineAssets, spineAssetBase, spineBase } from "../core/api.js";
import { loadPlayer } from "../spine/spine-load.js";
import { ensureSpine } from "../spine/spine-runtime.js";
import { idleAnimation } from "../detail/thumbs.js";
import * as Stage from "../memorial-lobby/memorial-lobby-stage.js";
import { APPLIED_SELECTION_GOLD } from "../ui/ui-tokens.js";
import {
  pickPortrait,
  portraitScale,
  preparePickPages,
  visibleHead,
  visibleSlot,
  VISIBLE_ALPHA,
} from "./student-hall-framing.js";

const VIEW = {
  x: 0,
  y: 0,
  width: 1920,
  height: 1080,
  padLeft: 0,
  padRight: 0,
  padTop: 0,
  padBottom: 0,
  transitionTime: 0,
  animations: {},
};
function startIdle(player) {
  const idle = idleAnimation(player.skeleton.data);
  if (idle) player.animationState.setAnimation(0, idle, true);
  else player.animationState.setEmptyAnimation(0, 0).trackEnd = Number.MAX_VALUE;
  if (player.skeleton.data.findAnimation("00")) player.animationState.setAnimation(1, "00", true);
  player.blinkAt = 2.5 + Math.random() * 3.5;
}
/**
 * Pose a portrait's skeleton at its entry's stage coordinates: this keeps the game's absolute framing and never
 * fits to art bounds.
 * @param {{x: number, y: number, flipHorizontal?: boolean}} entry
 * @param {object} skeleton The spine skeleton; its position and scale are set.
 */
/**
 * Have the server extract a portrait's Spine files ahead of its turn: one small file of its revision is asked for and
 * dropped, which fills the server's memory cache with all of them. Never awaited; a failure is left to the load.
 * @param {string} base The source's Spine base.
 * @param {AbortSignal} [signal] Ends the warm-up with the scene.
 */
export function warmSource(base, signal, { fetcher = (...args) => fetch(...args), resolve = spineAssetBase } = {}) {
  if (signal?.aborted) return Promise.resolve(false);
  return Promise.resolve(resolve(base))
    .then((resolved) => {
      if (!resolved || signal?.aborted) return false;
      return fetcher(`${resolved}.atlas`, { cache: "no-store", ...(signal ? { signal } : {}) }).then(async (res) => {
        await res.arrayBuffer?.();
        return !!res.ok;
      });
    })
    .catch(() => false);
}

export function pose(entry, skeleton, globalScale = 1) {
  skeleton.x = entry.x;
  skeleton.y = 1080 - entry.y;
  skeleton.scaleY = portraitScale(entry, globalScale);
  skeleton.scaleX = skeleton.scaleY * (entry.flipHorizontal ? -1 : 1);
}

/**
 * Create the players of the Student Hall's placed portraits, in the shared WebGL context.
 * @param {HTMLElement} host The element the players go into.
 * @param {object[]} entries
 * @param {(entry: object) => object|null} choiceOf Gives a portrait's source choice.
 * @param {object} [options]
 * @param {(error: Error, entry?: object) => void} [options.onError]
 * @param {() => void} [options.onRecover]
 * @param {() => void} [options.onFrame] Called after every frame.
 * @returns {Promise<object>} The portraits' controls: actors, dispose, allowed, and when allowed needsLoad,
 *     update and pick(x, y).
 */
export async function createPortraits(
  host,
  entries,
  choiceOf,
  { signal, onError, onRecover, onFrame, globalScale = 1 } = {},
) {
  const actors = new Map(),
    cachedActors = new Map(),
    loads = [],
    sources = new Map();
  let disposed = false,
    owner = null,
    revision = 0,
    tail = Promise.resolve(),
    pendingUpdates = 0,
    cover = null,
    active = true,
    recoveryPending = false;
  let cameraView = VIEW,
    selectedId = null,
    outline = null;
  const baseOf = (entry) => {
    const choice = choiceOf(entry);
    return (
      choice &&
      spineBase(
        choice.source.startsWith("mod:") ? "mod" : "official-portrait",
        choice.source.startsWith("mod:") ? choice.source.slice(4) : choice.core,
      )
    );
  };
  const dispose = () => {
    if (disposed) return;
    disposed = true;
    revision++;
    signal?.removeEventListener("abort", dispose);
    // Guests and the mask shader release their GPU objects before their shared-context owner.
    outline?.dispose();
    outline = null;
    for (const load of [...loads].reverse()) load.dispose();
    actors.clear();
    cachedActors.clear();
    sources.clear();
    cover?.remove?.();
    cover = null;
    host.replaceChildren();
  };
  signal?.addEventListener("abort", dispose, { once: true });
  if (!(await ensureSpine()) || signal?.aborted) return { actors, dispose, allowed: false };
  function freeze() {
    if (!owner || cover || !actors.size) return;
    // A guest bootstraps in the shared GL context and can clear its target before success.
    // Keep the complete last frame at its exact backing resolution until the batch is committed.
    const canvas = document.createElement("canvas");
    canvas.width = owner.canvas?.width || 0;
    canvas.height = owner.canvas?.height || 0;
    Object.assign(canvas.style, {
      position: "absolute",
      inset: "0",
      width: "100%",
      height: "100%",
      pointerEvents: "none",
    });
    const context = canvas.getContext?.("2d");
    if (context && canvas.width && canvas.height) context.drawImage(owner.canvas, 0, 0);
    host.appendChild(canvas);
    cover = canvas;
    owner.studentHallLayer.style.visibility = "hidden";
  }
  function reveal() {
    owner?.drawFrame?.(false);
    if (owner?.studentHallLayer) owner.studentHallLayer.style.visibility = "";
    cover?.remove?.();
    cover = null;
  }
  async function sourceFor(base, entry) {
    if (sources.has(base)) return sources.get(base);
    freeze();
    const layer = document.createElement("div");
    layer.className = "memorial-lobby-layer";
    Object.assign(layer.style, { position: "absolute", inset: "0", pointerEvents: "none", visibility: "hidden" });
    host.appendChild(layer);
    try {
      await loadSpineAssets(
        base,
        async (resolved) => {
          if (disposed || signal?.aborted) return;
          const load = loadPlayer(
            (config) => Stage.make(owner, () => new spine.SpinePlayer(layer, config)),
            {
              skeleton: `${resolved}.skel`,
              atlas: `${resolved}.atlas`,
              animation: undefined,
              premultipliedAlpha: false,
              alpha: true,
              backgroundColor: "#00000000",
              showControls: false,
              showLoading: false,
              preserveDrawingBuffer: true,
              viewport: VIEW,
              frame: (p, delta) => {
                if (p !== owner || !active) return;
                onFrame?.();
                p.currentViewport = cameraView;
                p.previousViewport = null;
                for (const { entry, player: actor } of actors.values()) {
                  pose(entry, actor.skeleton, globalScale);
                  actor.blinkAt -= delta;
                  if (actor.blinkAt <= 0) {
                    if (actor.skeleton.data.findAnimation("Eye_Close_01")) {
                      actor.animationState.setAnimation(2, "Eye_Close_01", false);
                      actor.animationState.addEmptyAnimation(2, 0.1, 0);
                    }
                    actor.blinkAt = 2.5 + Math.random() * 3.5;
                  }
                  actor.skeleton.update(delta);
                  actor.animationState.update(delta);
                  actor.animationState.apply(actor.skeleton);
                  actor.skeleton.updateWorldTransform(spine.Physics.update);
                }
              },
              success: (p) => {
                startIdle(p);
                if (!owner) {
                  owner = p;
                  owner.studentHallLayer = layer;
                  const draw = p.sceneRenderer.drawSkeleton.bind(p.sceneRenderer);
                  p.sceneRenderer.drawSkeleton = (_skeleton, ...args) => {
                    for (const [id, { player: actor }] of actors) {
                      if (id === selectedId) {
                        // An empty public draw starts SceneRenderer's polygon pass even when this is the back-most
                        // actor.
                        const order = actor.skeleton.drawOrder;
                        try {
                          actor.skeleton.drawOrder = [];
                          draw(actor.skeleton, ...args);
                        } finally {
                          actor.skeleton.drawOrder = order;
                        }
                        outline ||= createPortraitOutline(p);
                        outline.draw(actor.skeleton);
                      }
                      draw(actor.skeleton, ...args);
                    }
                  };
                } else Stage.ready(p);
              },
            },
            {
              signal,
              onError: (error) => onError?.(error, entry),
              onRecover: () => {
                if (active) onRecover?.();
                else recoveryPending = true;
              },
              onResume: () => active && !Stage.hostOf(load.player),
            },
          );
          loads.push(load);
          let player;
          try {
            player = await load.ready;
          } catch (error) {
            if (owner === load.player) owner = null;
            load.dispose();
            loads.splice(loads.indexOf(load), 1);
            throw error;
          }
          if (player && !disposed && !signal?.aborted)
            sources.set(base, {
              data: player.skeleton.data,
              skin: player.skeleton.skin,
              player,
              load,
              layer,
              resolved,
            });
        },
        { signal },
      );
    } catch (error) {
      layer.remove?.();
      throw error;
    }
    return sources.get(base);
  }
  function actorFor(entry, base) {
    const key = `${entry.id}:${base}`,
      old = cachedActors.get(key);
    if (old?.base === base) return old;
    const source = sources.get(base);
    if (!source) return null;
    const player = {
      skeleton: new spine.Skeleton(source.data),
      animationState: new spine.AnimationState(new spine.AnimationStateData(source.data)),
    };
    if (source.skin) {
      player.skeleton.setSkin(source.skin);
      player.skeleton.setSlotsToSetupPose();
    }
    // Cache canonical local bounds once; mirror and scale transform those same bounds everywhere.
    startIdle(player);
    pose({ ...entry, flipHorizontal: false }, player.skeleton, globalScale);
    player.animationState.apply(player.skeleton);
    player.skeleton.updateWorldTransform(spine.Physics.update);
    let bounds = null;
    if (player.skeleton.getBounds) {
      const offset = new spine.Vector2(),
        size = new spine.Vector2(),
        scale = portraitScale(entry, globalScale);
      player.skeleton.getBounds(offset, size, []);
      if ([offset.x, offset.y, size.x, size.y].every(Number.isFinite) && size.x > 0 && size.y > 0)
        bounds = {
          x: (offset.x - entry.x) / scale,
          y: (offset.y - (1080 - entry.y)) / scale,
          width: size.x / scale,
          height: size.y / scale,
        };
    }
    const actor = { entry, player, bounds, base };
    cachedActors.set(key, actor);
    return actor;
  }
  function dropSource(base, source) {
    source.load.dispose();
    source.layer.remove?.();
    sources.delete(base);
    loads.splice(loads.indexOf(source.load), 1);
  }
  function commit(next, value, retain = []) {
    globalScale = value;
    const ordered = [];
    for (const entry of next) {
      const base = baseOf(entry),
        actor = base && actorFor(entry, base);
      if (!actor) continue;
      actor.entry = entry;
      pose(entry, actor.player.skeleton, globalScale);
      actor.player.skeleton.updateWorldTransform(spine.Physics.update);
      ordered.push([entry.id, actor]);
    }
    // The visible map changes once, only after every requested source is ready.
    actors.clear();
    for (const [id, actor] of ordered) actors.set(id, actor);
    const keptActors = new Set([...next, ...retain].map((entry) => `${entry.id}:${baseOf(entry)}`));
    for (const key of cachedActors.keys()) if (!keptActors.has(key)) cachedActors.delete(key);
    const keptSources = new Set([...cachedActors.values()].map((actor) => actor.base));
    for (const [base, source] of sources)
      if (source.player !== owner && !keptSources.has(base)) dropSource(base, source);
    reveal();
  }
  const needsLoad = (next) =>
    next.some((entry) => {
      const base = baseOf(entry);
      return base && !sources.has(base);
    });
  function update(next, value = globalScale, { retain = [] } = {}) {
    const version = ++revision;
    if (disposed) return Promise.resolve(false);
    if (!pendingUpdates && !needsLoad(next)) {
      commit(next, value, retain);
      return Promise.resolve(true);
    }
    pendingUpdates++;
    const pending = tail
      .catch(() => {})
      .then(async () => {
        try {
          // the sources still to load, in order; while one is built into its player, the server extracts the next
          const bases = [...new Set(next.map(baseOf).filter((base) => base && !sources.has(base)))];
          for (const entry of next) {
            if (disposed || signal?.aborted || version !== revision) return false;
            const base = baseOf(entry);
            if (!base) continue;
            const ahead = bases[bases.indexOf(base) + 1];
            if (ahead && !sources.has(ahead)) warmSource(ahead, signal);
            await sourceFor(base, entry);
          }
          if (disposed || signal?.aborted || version !== revision) return false;
          commit(next, value, retain);
          return true;
        } catch (error) {
          if (!disposed && version === revision) reveal();
          throw error;
        } finally {
          pendingUpdates--;
        }
      });
    tail = pending;
    return pending;
  }

  try {
    await update(entries);
  } catch (error) {
    dispose();
    throw error;
  }
  return {
    actors,
    dispose,
    allowed: true,
    needsLoad,
    update,
    busy: () => pendingUpdates > 0,
    /**
     * Check every loaded source against its current revision, after the portraits were kept while another screen
     * was shown (a mod may have been updated or removed meanwhile). Changed sources are dropped, so the next update
     * loads them again.
     * @param {{signal?: AbortSignal}} [options]
     * @returns {Promise<boolean>} False when the portraits cannot be kept: disposed, aborted, or the source that owns
     *     the shared GPU context changed.
     */
    async revalidate({ signal: check } = {}) {
      if (disposed) return false;
      const results = await Promise.all(
        [...sources].map(async ([base, source]) => {
          forgetSpineAssets(base.slice(0, base.lastIndexOf("/")));
          try {
            return [base, source, (await spineAssetBase(base, { signal: check })) === source.resolved];
          } catch {
            return [base, source, false];
          }
        }),
      );
      if (disposed || check?.aborted) return false;
      const changed = results.filter(([, , same]) => !same);
      if (changed.some(([, source]) => source.player === owner)) return false;
      for (const [base, source] of changed) {
        dropSource(base, source);
        for (const [key, actor] of cachedActors) if (actor.base === base) cachedActors.delete(key);
        for (const [id, actor] of actors) if (actor.base === base) actors.delete(id);
      }
      return true;
    },
    pick: (x, y) => pickPortrait(actors, x, y, spine),
    // Layout editing only: viewing never picks, so it never decodes atlas alpha. Pages already decoded are skipped.
    // Reads each source's atlas alpha in the background, one page per task; picking treats unread pages as opaque.
    preparePick() {
      return Promise.all(
        [...sources.values()].map(
          (source) =>
            (source.alpha ||= preparePickPages(source.data).then(() => {
              source.alphaReady = true;
            })),
        ),
      );
    },
    pickReady(id) {
      const actor = actors.get(id);
      return (actor && sources.get(actor.base)?.alpha) || Promise.resolve();
    },
    // The visible head relative to the skeleton's position, in stage units (y down): moving keeps it, a size or mirror
    // change recomputes it. Unknown until the source's alpha is read.
    head(id) {
      const actor = actors.get(id),
        skeleton = actor?.player.skeleton;
      if (!skeleton || !sources.get(actor.base)?.alphaReady) return null;
      const key = `${skeleton.scaleX}:${skeleton.scaleY}`;
      if (actor.head?.key !== key) {
        const head = visibleHead(skeleton, spine);
        actor.head = { key, offset: head && { x: head.x - skeleton.x, y: skeleton.y - head.y } };
      }
      return actor.head.offset;
    },
    setSelection(id) {
      selectedId = id;
    },
    setActive(value) {
      if (disposed || active === !!value) return;
      active = !!value;
      if (!active) {
        for (const load of loads) load.player?.stopRendering?.();
        return;
      }
      if (recoveryPending) {
        recoveryPending = false;
        onRecover?.();
        return;
      }
      owner?.time?.update?.();
      if (owner?.time) owner.time.delta = 0;
      const load = loads.find((item) => item.player === owner);
      (globalThis.requestAnimationFrame || queueMicrotask)(() => {
        if (active && !disposed && load?.active?.() !== false && owner?.stopRequestAnimationFrame)
          owner.startRendering?.();
      });
    },
    setView(value, { draw = false } = {}) {
      if (disposed) return;
      const valid =
        value &&
        [value.x, value.y, value.width, value.height].every(Number.isFinite) &&
        value.width > 0 &&
        value.height > 0;
      cameraView = valid ? { ...VIEW, ...value } : VIEW;
      if (owner) {
        owner.currentViewport = cameraView;
        owner.previousViewport = null;
        if (draw) owner.drawFrame?.(false);
      }
    },
    setScale(value) {
      if (disposed) return;
      globalScale = value;
      for (const { entry, player } of actors.values()) {
        pose(entry, player.skeleton, globalScale);
        player.skeleton.updateWorldTransform(spine.Physics.update);
      }
    },
  };
}

const speechTracks = new WeakMap();
/**
 * Set a talking portrait's face: the talk expression while it talks, the given one otherwise.
 * @param {{player: object}} actor
 * @param {string|null} [expression] The expression to show when it does not.
 */
export function talkExpression(actor, talking, expression = null) {
  const p = actor?.player;
  if (!p?.skeleton) return;
  const state = p.animationState;
  const restore = (track, saved) => {
    if (saved.name && p.skeleton.data.findAnimation(saved.name)) {
      const restored = state.setAnimation(track, saved.name, saved.loop);
      restored.trackTime = saved.time;
      restored.mixDuration = saved.outro;
      restored.timeScale = saved.timeScale;
      restored.alpha = saved.alpha;
    } else state.setEmptyAnimation(track, saved.outro);
  };
  if (!talking) {
    for (const [track, saved] of speechTracks.get(p) || []) restore(track, saved);
    speechTracks.delete(p);
    return;
  }
  // Numbered portrait faces use track 1 in the game's SpineClip assets. An explicit authored clip can override
  // its track, looping and synchronized clips. Do not guess a Talk animation or a random face for missing data.
  const spec =
    typeof expression === "string" ? { animation: expression, track: 1, loop: true, mix: 0, outro: 0 } : expression;
  const seen = new Set(),
    selected = new Map();
  function collect(clip) {
    if (
      !clip ||
      seen.has(clip.animation) ||
      !Number.isInteger(clip.track) ||
      clip.track < 0 ||
      !p.skeleton.data.findAnimation(clip.animation)
    )
      return;
    seen.add(clip.animation);
    selected.set(clip.track, clip);
    for (const child of clip.sync || []) collect(child);
  }
  collect(spec);
  for (const [track, saved] of speechTracks.get(p) || [])
    if (!selected.has(track)) {
      restore(track, saved);
      speechTracks.get(p).delete(track);
    }
  for (const clip of selected.values()) {
    let tracks = speechTracks.get(p);
    if (!tracks) {
      tracks = new Map();
      speechTracks.set(p, tracks);
    }
    const before = state.getCurrent(clip.track);
    if (!tracks.has(clip.track))
      tracks.set(clip.track, {
        name: before?.animation?.name,
        loop: before?.loop ?? true,
        time: before?.trackTime || 0,
        timeScale: before?.timeScale ?? 1,
        alpha: before?.alpha ?? 1,
        outro: clip.outro || 0,
      });
    if (before?.animation?.name !== clip.animation) {
      const next = state.setAnimation(clip.track, clip.animation, !!clip.loop);
      next.mixDuration = clip.mix || 0;
    }
  }
}

// An app-owned flat mask shader, drawn by Spine's public SkeletonRenderer/PolygonBatcher. The runtime owns all
// attachment tessellation and clipping. Only Normal active slots and the picker's effective-alpha threshold count.
const OUTLINE_VERTEX = `
attribute vec4 a_position;
attribute vec4 a_color;
attribute vec2 a_texCoords;
attribute vec4 a_color2;
uniform mat4 u_projTrans;
uniform vec2 u_offset;
varying vec2 v_uv;
varying float v_alpha;
varying float v_dark;
void main() {
  v_uv = a_texCoords; v_alpha = a_color.a; v_dark = a_color2.a;
  gl_Position = u_projTrans * (a_position + vec4(u_offset, 0.0, 0.0));
}`;
export const OUTLINE_FRAGMENT = `
precision mediump float;
uniform sampler2D u_texture;
uniform vec3 u_gold;
uniform float u_unused;
varying vec2 v_uv;
varying float v_alpha;
varying float v_dark;
void main() {
  if (texture2D(u_texture, v_uv).a * v_alpha < ${VISIBLE_ALPHA}) discard;
  gl_FragColor = vec4(u_gold, 1.0) + v_dark * u_unused;
}`;
export const OUTLINE_OFFSETS = Object.freeze(
  Array.from({ length: 16 }, (_, i) =>
    Object.freeze([3 * Math.cos((i * Math.PI) / 8), 3 * Math.sin((i * Math.PI) / 8)]),
  ),
);
/**
 * Make the selection outline of the portraits: the skeleton drawn offset in the applied-selection gold, behind
 * the portrait.
 * @param {object} player The spine-player, in whose context it draws.
 * @returns {{dispose: () => void, draw: (skeleton: object) => void}} The outline's controls.
 */
export function createPortraitOutline(player) {
  const renderer = player.sceneRenderer;
  const shader = new spine.Shader(player.context, OUTLINE_VERTEX, OUTLINE_FRAGMENT);
  const gold = [1, 3, 5].map((i) => parseInt(APPLIED_SELECTION_GOLD.slice(i, i + 2), 16) / 255);
  return {
    dispose: () => shader.dispose(),
    draw(skeleton) {
      const batcher = renderer.batcher,
        order = skeleton.drawOrder;
      // Only public batcher calls: end() flushes the portraits behind, each offset is its own begin(mask)/end() pass,
      // and the normal pass resumes with SceneRenderer's own shader.
      batcher.end();
      let open = false;
      try {
        skeleton.drawOrder = order.filter(visibleSlot);
        shader.bind();
        shader.setUniform4x4f("u_projTrans", renderer.camera.projectionView.values);
        shader.setUniformi("u_texture", 0);
        shader.setUniform3f("u_gold", ...gold);
        shader.setUniformf("u_unused", 0);
        for (const [dx, dy] of OUTLINE_OFFSETS) {
          shader.setUniform2f("u_offset", dx, dy);
          batcher.begin(shader);
          open = true;
          // The whole slot range; drawSkeleton has already set premultipliedAlpha for this frame.
          renderer.skeletonRenderer.draw(batcher, skeleton);
          batcher.end();
          open = false;
        }
      } finally {
        if (open) batcher.end();
        skeleton.drawOrder = order;
        renderer.batcherShader.bind();
        batcher.begin(renderer.batcherShader);
      }
    },
  };
}
