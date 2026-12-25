import { useEffect } from "react";
import { useLocation } from "react-router-dom";

const STOPPERS = ["wheel", "touchstart", "keydown", "pointerdown"];

// The nearest ancestor that scrolls (the app scrolls inside its <main>), or null for the window.
function scrollerOf(el) {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const overflow = window.getComputedStyle?.(node)?.overflowY;
    if ((overflow === "auto" || overflow === "scroll") && node.scrollHeight > node.clientHeight) return node;
  }
  return null;
}

// How far the section's scroll container (or the window) is scrolled.
function offsetOf(el) {
  const scroller = scrollerOf(el);
  return scroller ? scroller.scrollTop : (window.scrollY || 0);
}

// FF-09-R009: every element whose scroll anchoring could move the section's scroll position: each ancestor that scrolls
// or may come to (the app's <main> scrolls once its content outgrows it), and the page itself.
function anchorsOf(el) {
  const out = new Set();
  for (let node = el.parentElement; node; node = node.parentElement) {
    const overflow = window.getComputedStyle?.(node)?.overflowY;
    if (overflow === "auto" || overflow === "scroll") out.add(node);
  }
  [document.documentElement, document.body].forEach((node) => node && out.add(node));
  return [...out];
}

// Where the section sits in the page's content, whatever is scrolled into view: it moves only when content above it
// grows or shrinks, never because someone scrolled (a wheel, a screen reader, a scrollbar).
function placeOf(el) {
  const top = el.getBoundingClientRect?.().top;
  if (typeof top !== "number") return null;
  const scroller = scrollerOf(el);
  return scroller ? top - scroller.getBoundingClientRect().top + scroller.scrollTop : top + (window.scrollY || 0);
}

// FF-06-R009: a link to one of this page's sections (an address ending #care-history, say) lands on that section
// once the page is ready, and stays on it while panels above it finish loading, so the page growing above never
// leaves it off screen (Care's #1612 is what one scroll on load does). Following the same link again lands again.
// The person's own scrolling ends the hold, and the hold ends by itself once the page has had time to settle.
// FF-09-R009: while it holds, the browser's scroll anchoring is off on the section's scrollers. Anchoring moves the
// scroll position by itself as panels above grow, which the check for a scroll this hook didn't make would take for
// the person (or a screen reader) scrolling, and end the hold early. Each element's own inline value comes back when
// the hold ends, however it ends.
export default function useHashLanding(ready, ids, { settleMs = 3000, stepMs = 150 } = {}) {
  const { hash, key } = useLocation();
  const known = ids.join(" ");
  useEffect(() => {
    let id = "";
    try { id = decodeURIComponent((hash || "").slice(1)); } catch { id = ""; }
    if (!ready || !id || !known.split(" ").includes(id)) return undefined;
    const section = () => document.getElementById(id);
    let settled = null;
    let scrolled = null;
    const kept = new Map();   // each element whose anchoring is off, with its own inline value
    const anchoringOff = (el) => anchorsOf(el).forEach((node) => {
      if (kept.has(node)) return;
      kept.set(node, node.style.overflowAnchor);
      node.style.overflowAnchor = "none";
    });
    const land = () => {
      const el = section();
      if (!el?.scrollIntoView) return;
      anchoringOff(el);
      el.scrollIntoView({ block: "start" });
      settled = placeOf(el);
      scrolled = offsetOf(el);
    };
    land();
    let timer = null;
    const stop = () => {
      if (timer !== null) clearInterval(timer);
      timer = null;
      STOPPERS.forEach((type) => window.removeEventListener(type, stop, true));
      kept.forEach((value, node) => { node.style.overflowAnchor = value || ""; });
      kept.clear();
    };
    const started = Date.now();
    timer = setInterval(() => {
      if (Date.now() - started >= settleMs) { stop(); return; }
      const el = section();
      if (!el) return;
      // A scroll this hook didn't make (one that sends no input events, a screen reader's say) ends the hold too.
      if (scrolled !== null && Math.abs(offsetOf(el) - scrolled) > 2) { stop(); return; }
      const place = placeOf(el);
      if (settled === null || (typeof place === "number" && Math.abs(place - settled) > 2)) land();
    }, stepMs);
    STOPPERS.forEach((type) => window.addEventListener(type, stop, true));
    return stop;
  }, [ready, hash, key, known, settleMs, stepMs]);
}
