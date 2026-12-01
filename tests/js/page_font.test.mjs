// The page font: the @font-face files, the stack and normal weight of each language in app.css, no leftover of the
// old font, and the weight text is measured with following the language (page-font.js, ngui-text.js).
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

const web = new URL("../../src/bmpt/web/", import.meta.url);
const css = readFileSync(new URL("css/app.css", web), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");

// the declarations of the rule whose selector list is `selector` (whitespace aside)
const rules = [...css.replace(/\s+/g, " ").matchAll(/(?<=^|\}|;) ?([^{}@;]+?) ?\{([^{}]*)\}/g)].map((m) => [
  m[1].trim(),
  m[2],
]);
const ruleOf = (selector) => {
  const found = rules.find(([sel]) => sel === selector);
  assert.ok(found, `no rule for ${selector}`);
  return found[1];
};
const stackOf = (selector) => /--font:\s*([^;]+);/.exec(ruleOf(selector))[1].replace(/\s+/g, " ").trim();

test("@font-face declares the three Noto files with weights 400 to 700", () => {
  for (const [family, file] of [
    ["BMPT Latin", "NotoSans-VF.woff2"],
    ["BMPT SC", "NotoSansSC-VF.woff2"],
    ["BMPT TC", "NotoSansTC-VF.woff2"],
  ]) {
    const block = new RegExp(`@font-face\\s*\\{[^}]*font-family:\\s*"${family}";[^}]*\\}`).exec(css)?.[0];
    assert.ok(block, family);
    assert.match(block, /font-weight:\s*400 700;/);
    assert.ok(block.includes(`../fonts/${file}`), `${family} loads ${file}`);
    assert.ok(existsSync(new URL(`fonts/${file}`, web)), `${file} ships`);
  }
  assert.match(css, /font-family: "BMPT Latin";[^}]*unicode-range:[^;]*U\+0370-03FF[^;]*U\+0400-04FF/);
});

test("each language's stack starts with the Latin face and ends as decided", () => {
  const all = '"BMPT Latin", "BMPT SC", "PingFang SC", "Microsoft YaHei", sans-serif';
  assert.equal(stackOf(':root, [lang="zh-CN"], [lang="en-US"]'), all);
  assert.match(stackOf(":lang(zh-TW)"), /^"BMPT Latin", "BMPT TC", "PingFang TC", .*, sans-serif$/);
  for (const lang of ["ja", "ko", "th"]) {
    const stack = stackOf(`:lang(${lang})`);
    assert.match(stack, /^"BMPT Latin", /, lang);
    assert.match(stack, /, "BMPT SC", sans-serif$/, lang);
    assert.ok(!stack.includes("BMPT TC"), lang);
  }
});

test("the normal weight is 500, and 400 in English", () => {
  assert.match(ruleOf(":root, [lang]"), /--w:\s*500;/);
  assert.match(ruleOf(":lang(en)"), /--w:\s*400;/);
});

test("no trace of the old page font is left in src or tests", () => {
  let out = "";
  try {
    out = execFileSync(
      "git",
      [
        "grep",
        "-l",
        "-i",
        "-E",
        "\\bRHR\\b|Resource ?Han",
        "--",
        "src",
        "tests",
        ":!src/bmpt/web/vendor",
        ":!src/bmpt/catalog",
      ],
      { cwd: new URL("../../", import.meta.url), encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] },
    );
  } catch {
    // git grep exits 1 when nothing matches
  }
  assert.deepEqual(
    out.split("\n").filter((f) => f && !f.endsWith("page_font.test.mjs")),
    [],
  );
});

// --- the weight text is measured with ---
const fonts = [];
const ctx = {
  font: "",
  measureText() {
    fonts.push(this.font);
    return { width: 10 };
  },
};
const root = { lang: "en-US", appendChild() {} };
globalThis.document = { createElement: () => ({ getContext: () => ctx, remove() {} }), documentElement: root };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
const { languageWeight } = await import("../../src/bmpt/web/js/ui/page-font.js");
const NGUI = await import("../../src/bmpt/web/js/ui/ngui.js");

test("languageWeight follows --w", () => {
  assert.equal(languageWeight("en-US"), 400);
  assert.equal(languageWeight("en"), 400);
  for (const lang of ["zh-CN", "zh-TW", "ja-JP", "ko-KR", "th-TH", "", null])
    assert.equal(languageWeight(lang), 500, lang);
});

test("measuring uses the page language's weight, and a text's own language when it has one", () => {
  for (const [lang, weight] of [
    ["en-US", 400],
    ["zh-CN", 500],
    ["ja-JP", 500],
  ]) {
    root.lang = lang;
    NGUI.textWidth("Mod", 40);
    assert.match(ctx.font, new RegExp(`^${weight} 40px `), lang);
    NGUI.inkShift("Mod", 40);
    assert.match(ctx.font, new RegExp(`^${weight} 40px `), `${lang} inkShift`);
    NGUI.inkBand("Mod", 40);
    assert.match(ctx.font, new RegExp(`^${weight} 40px `), `${lang} inkBand`);
  }
  root.lang = "en-US";
  NGUI.fitText("Mod", 40, 30, 200, 1, "zh-CN");
  assert.match(ctx.font, /^500 /, "text tagged zh-CN on an English page");
  assert.equal(NGUI.labelStyle({ spacingX: 1, lang: "zh-CN" }).weight, 500);
  assert.equal(NGUI.labelStyle({ bold: true, lang: "zh-CN" }).weight, 700);
});

test("Latin text draws at its nominal size", () => {
  root.lang = "en-US";
  assert.equal(NGUI.fontSizeFor, undefined);
  fonts.length = 0;
  NGUI.textWidth("Mod", 40);
  assert.ok(fonts.every((f) => / 40px /.test(f)));
});
