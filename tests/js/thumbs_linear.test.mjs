// A memorial lobby still is drawn as the memorial lobby view draws the memorial lobby (thumbs.js lightUp): in linear
// light, its slot colours decoded by each page's shader, graded by the camera's post-processing over the camera's
// clear. Blended in sRGB values, the additive light of a memorial lobby washed its still out to near white.
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

// a WebGL2 context that records every call; create* return fresh objects, constants are their names
class FakeGL {}
globalThis.WebGL2RenderingContext = FakeGL;
function fakeGL() {
  const calls = [];
  const target = Object.assign(new FakeGL(), { calls, drawingBufferWidth: 64, drawingBufferHeight: 36 });
  return new Proxy(target, {
    get(t, name) {
      if (name in t) return t[name];
      if (typeof name !== "string") return undefined;
      if (/^[A-Z0-9_]+$/.test(name)) return name;
      return (...args) => {
        calls.push([name, ...args]);
        if (name.startsWith("create")) return { kind: name.slice(6) };
        if (name === "getUniformLocation") return { uniform: args[1] };
        if (name === "getShaderParameter" || name === "getProgramParameter") return true;
        if (name === "checkFramebufferStatus") return "FRAMEBUFFER_COMPLETE";
        if (name === "isContextLost") return false;
        return null;
      };
    },
  });
}
globalThis.spine = {
  BlendMode: { Normal: 0, Additive: 1 },
  PolygonBatcher: {
    blendModesGL: [
      { srcRgb: 1, srcRgbPma: 1, dstRgb: 2, srcAlpha: 1 },
      { srcRgb: 1, srcRgbPma: 1, dstRgb: 1, srcAlpha: 1 },
    ],
  },
};

const { lightUp } = await import("../../src/bmpt/web/js/detail/thumbs.js");
const Linear = await import("../../src/bmpt/web/js/core/linear.js");

class Colour {
  constructor(r, g, b, a) {
    this.set(r, g, b, a);
  }
  set(r, g, b, a) {
    Object.assign(this, { r, g, b, a });
  }
}
// one slot on the page "lobby_page", tinted grey; the camera shows exactly the game's view of the standard placement
function player(gl) {
  const texture = { texture: {}, useMipMaps: false, update() {}, getImage: () => ({}) };
  const attachment = { region: { texture, page: { name: "lobby_page.png" } } };
  const slot = { color: new Colour(0.5, 0.5, 0.5, 1), data: { blendMode: 0 }, getAttachment: () => attachment };
  return {
    slot,
    context: { gl, addRestorable() {}, removeRestorable() {} },
    skeleton: { data: { skins: [{ getAttachments: () => [{ attachment }] }] }, drawOrder: [slot] },
    sceneRenderer: {
      batcher: {},
      camera: { zoom: 1, viewportWidth: 2960, viewportHeight: 1665, position: { x: 0, y: 962 } },
    },
  };
}
const INFO = {
  view: { x: -1480, y: -832.5, w: 2960, h: 1665 },
  layer: { name: "lobby", x: 0, y: -962, scale: 1, shaders: { lobby_page: "Spine/Skeleton MX Standard" } },
  post: { colorAdjustments: { postExposure: 1 } },
};
const uniform = (gl, method, name) =>
  gl.calls.filter((c) => c[0] === method && c[1]?.uniform === name).map((c) => c.slice(2));
const players = [];
afterEach(() => {
  for (const p of players.splice(0)) Linear.detach(p);
});

test("a memorial lobby still is graded over the camera's clear, in the camera's view, in linear light", () => {
  const gl = fakeGL(),
    p = player(gl);
  players.push(p);
  assert.equal(lightUp(p, INFO, true), true);
  assert.equal(Linear.active(p), true);
  // the atlas page is sampled as sRGB, decoded before blending
  assert.ok(gl.calls.some((c) => c[0] === "texImage2D" && c[3] === "SRGB8_ALPHA8"));
  Linear.begin(p);
  Linear.end(p);
  assert.deepEqual(uniform(gl, "uniform1f", "clear"), [[1]]);
  assert.deepEqual(uniform(gl, "uniform1f", "grade"), [[1]]);
  assert.deepEqual(uniform(gl, "uniform1f", "exposure"), [[2]]);
  assert.deepEqual(uniform(gl, "uniform4f", "screen"), [[0, 0, 1, 1]]);
  assert.ok(gl.calls.some((c) => c[0] === "drawArrays"));
});

test("a memorial lobby still decodes slot colours as its page's shader does", () => {
  const gl = fakeGL(),
    p = player(gl);
  players.push(p);
  lightUp(p, INFO, true);
  // Spine/Skeleton MX Standard passes the vertex colour on as it is
  Linear.tint(p);
  assert.equal(p.slot.color.r, 0.5);
  Linear.untint(p);
  // without the layer's shaders a slot is decoded with the sRGB curve
  const q = player(fakeGL());
  players.push(q);
  lightUp(q, { ...INFO, layer: { ...INFO.layer, shaders: {} } }, true);
  Linear.tint(q);
  assert.ok(Math.abs(q.slot.color.r - 0.214) < 1e-3);
  Linear.untint(q);
  assert.equal(q.slot.color.r, 0.5);
});

test("a special framing of sparse art keeps its transparency, and no framing means no grading", () => {
  const gl = fakeGL(),
    p = player(gl);
  players.push(p);
  assert.equal(lightUp(p, null, false), true);
  Linear.begin(p);
  Linear.end(p);
  assert.deepEqual(uniform(gl, "uniform1f", "clear"), [[0]]);
  assert.deepEqual(uniform(gl, "uniform1f", "grade"), [[0]]);
});

test("without WebGL2 a still stays in sRGB values", () => {
  const p = player({ drawingBufferWidth: 64, drawingBufferHeight: 36 });
  assert.equal(lightUp(p, INFO, true), false);
  assert.equal(Linear.active(p), false);
});
