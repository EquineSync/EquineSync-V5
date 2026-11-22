import { useEffect } from "react";
import { useLocation } from "react-router-dom";

const STOPPERS = ["wheel", "touchstart", "keydown", "pointerdown"];

// FF-06-R009: a link to one of this page's sections (an address ending #care-history, say) lands on that section
// once the page is ready, and stays on it while panels above it finish loading, so the page growing above never
// leaves it off screen (Care's #1612 is what one scroll on load does). The person's own scrolling ends the hold.
export default function useHashLanding(ready, ids, { settleMs = 3000, stepMs = 150 } = {}) {
  const { hash } = useLocation();
  const known = ids.join(" ");
  useEffect(() => {
    let id = "";
    try { id = decodeURIComponent((hash || "").slice(1)); } catch { id = ""; }
    if (!ready || !id || !known.split(" ").includes(id)) return undefined;
    const section = () => document.getElementById(id);
    let settledTop = null;
    const land = () => {
      const el = section();
      if (!el?.scrollIntoView) return;
      el.scrollIntoView({ block: "start" });
      settledTop = el.getBoundingClientRect?.().top ?? null;
    };
    land();
    let timer = null;
    const stop = () => {
      if (timer !== null) clearInterval(timer);
      timer = null;
      STOPPERS.forEach((type) => window.removeEventListener(type, stop, true));
    };
    const started = Date.now();
    timer = setInterval(() => {
      if (Date.now() - started >= settleMs) { stop(); return; }
      const el = section();
      if (!el) return;
      const top = el.getBoundingClientRect?.().top;
      if (settledTop === null || (typeof top === "number" && Math.abs(top - settledTop) > 2)) land();
    }, stepMs);
    STOPPERS.forEach((type) => window.addEventListener(type, stop, true));
    return stop;
  }, [ready, hash, known, settleMs, stepMs]);
}
