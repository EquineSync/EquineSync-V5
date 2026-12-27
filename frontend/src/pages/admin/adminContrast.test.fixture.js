// For tests: the contrast of an element's words, from the Admin Portal colours its own classes name.
import tailwind from "../../../tailwind.config.js";

const palette = tailwind.theme.extend.colors.equinesync;
// Each colour is a look setting: its fallback, "rgb(var(--look-adminFrost, 247 248 250) / ...", is what the portal draws today.
const rgb = (value) => value.match(/, (\d+) (\d+) (\d+)\)/).slice(1).map(Number);
const WHITE = [255, 255, 255];
const luminance = (c) => c.map((v) => v / 255)
  .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
const colour = (classes, kind, under) => {
  const [, name, alpha] = classes.match(new RegExp(`(?:^|\\s)${kind}-equinesync-([A-Za-z]+)(?:/(\\d+))?(?=\\s|$)`));
  const part = alpha === undefined ? 1 : Number(alpha) / 100;
  return rgb(palette[name]).map((v, i) => v * part + under[i] * (1 - part));
};

/**
 * The lower of the two ratios, on a white card and on the page's Frost White.
 * It throws on classes it cannot measure: a second words or background colour, or a fade.
 */
export const contrastOnPages = (classes) => {
  const names = classes.trim().split(/\s+/);
  const texts = names.filter((name) => /(^|:)!?text-(?!\[\d)/.test(name));
  const backs = names.filter((name) => /(^|:)!?bg-/.test(name));
  if (texts.length !== 1 || backs.length !== 1 || names.some((name) => /(^|:)!?opacity-/.test(name))) {
    throw new Error(`cannot measure the contrast of: ${classes}`);
  }
  return Math.min(...[WHITE, rgb(palette.frost)].map((page) => {
    const back = colour(classes, "bg", page);
    const [light, dark] = [luminance(colour(classes, "text", back)), luminance(back)].sort((a, b) => b - a);
    return (light + 0.05) / (dark + 0.05);
  }));
};
