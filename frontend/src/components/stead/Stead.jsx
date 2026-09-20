// EquineSync Stead (FD-2026-09-20-09; founder answers FD-2026-09-20-29).
//
// The canonical mascot's "default" pose (NAV-REQ-016 state allowlist), taken
// from the accessioned V0.3.1 artwork (docs/stead/STEAD_V0.3.1_ACCESSION.json,
// "Equine Sync Stead.jpeg") with the campaign yellow removed: the yellow field
// is campaign artwork and never shell identity (NAV-FD-008, NAV-REQ-015).
//
// A still decorative badge with one optional short reveal the first time a
// surface earns it in a browser session. Decorative only: aria-hidden, no
// focus, no click, no accessible name, no props that carry status, no
// analytics, no backend. It mounts only where lib/steadPolicy.js allows,
// and the policy is the only reader of the flag.
import React, { useEffect, useRef } from "react";
import { steadAllowed } from "../../lib/steadPolicy";
import steadDefault from "./stead-default.png";
import "./stead.css";

// Session-scoped frequency cap: the reveal plays at most once per browser
// session, then the badge is still. No durable cross-session state.
export const STEAD_REVEAL_KEY = "equinesync.stead.revealed";

export function prefersReducedMotion() {
  try {
    return typeof window !== "undefined" && typeof window.matchMedia === "function"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches === true;
  } catch {
    return true; // when in doubt, no motion
  }
}

function revealedThisSession() {
  try { return window.sessionStorage.getItem(STEAD_REVEAL_KEY) === "1"; } catch { return true; }
}

function markRevealed() {
  try { window.sessionStorage.setItem(STEAD_REVEAL_KEY, "1"); } catch { /* still badge */ }
}

export default function Stead({ surface, route, state, size = 44 }) {
  const allowed = steadAllowed({ surface, route, state });
  const decided = useRef(null);
  if (allowed && decided.current === null) {
    decided.current = !prefersReducedMotion() && !revealedThisSession();
  }
  useEffect(() => { if (allowed && decided.current) markRevealed(); }, [allowed]);
  if (!allowed) return null;
  const reveal = decided.current === true;
  return (
    <span
      aria-hidden="true"
      data-testid="stead-badge"
      data-stead-surface={surface}
      data-stead-reveal={reveal ? "once" : "still"}
      className={`stead-badge${reveal ? " stead-badge--reveal" : ""}`}
      style={{ width: size, height: size }}
    >
      <img src={steadDefault} alt="" aria-hidden="true" draggable={false} width={size} height={size} />
    </span>
  );
}
