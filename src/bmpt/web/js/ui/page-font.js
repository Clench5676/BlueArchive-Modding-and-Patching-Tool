// The page font's metrics, read from the font files in web/fonts (units per em 1000), for code that places text
// without measuring it. Every language's stack (app.css --font) starts with "BMPT Latin" (Noto Sans), so a CSS
// line box takes Noto Sans's metrics whatever script the text is in: ascent 1.069, descent 0.293. Noto Sans SC and
// TC draw Han and kana with ink 0.84 above to 0.08 below the baseline; Noto Sans has cap height 0.714 and x-height
// 0.536.
export const FONT_ASCENT = 1.069,
  FONT_DESCENT = 0.293;
// In a 1.15 line box (NGUI's pitch) the baseline sits 0.963 em below the top, so the centre of CJK ink is 0.008 em
// below the box's centre: drawn this much higher, it is centred.
export const GLYPH_LIFT = 0.008;
// Latin ink reads low next to its box: capitals alone are centred 0.031 em higher, and the lowercase mass sits on
// the baseline, so text without CJK or Thai is lifted by that plus 0.018 em.
export const LATIN_LIFT = 0.049;
// CJK here: Han, kana, CJK punctuation and full-width forms, and Hangul (syllables, jamo, compatibility jamo).
// Thai uses system fonts, so the Latin lift does not apply.
export const isLatin = (str) => !/[฀-๿⺀-鿿　-〿＀-￯぀-ヿ가-힯ᄀ-ᇿ㄰-㆏]/.test(str);
/**
 * The weight a language's text draws with when it is not bold, as app.css sets --w: the game draws English in
 * Noto Sans Regular and its other languages in Medium.
 * @param {string} lang A language tag ("en-US").
 * @returns {number} The CSS font weight.
 */
export const languageWeight = (lang) => (/^en(?:-|$)/i.test(String(lang || "")) ? 400 : 500);
