import { matchPath } from "react-router-dom";

// Prefer the most specific destination and the first entry when aliases tie.
export const activeNavigationItem = (items, pathname) => items.reduce((current, item) => {
  if (!matchPath({ path: item.to, end: Boolean(item.end) }, pathname)) return current;
  return !current || item.to.length > current.to.length ? item : current;
}, null);

export const mobileNavigationShortcuts = (items) => [
  ["dashboard"],
  ["horse", "heart"],
  ["tasks", "calendar"],
].flatMap(icons => {
  const item = items.find(entry => icons.includes(entry.icon));
  return item ? [item] : [];
});
