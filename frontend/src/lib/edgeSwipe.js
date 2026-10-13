// G4 (13 Oct 2026): swipe from the left edge opens the mobile drawer; a swipe
// to the left closes it. Touch only, so a desktop pointer never triggers it;
// the drawer is static at the lg breakpoint anyway. The thresholds keep a
// vertical scroll from opening the menu by accident.
export const EDGE_PX = 28;
export const OPEN_DX = 60;
export const CLOSE_DX = -60;
export const MAX_DY = 40;

export const attachEdgeSwipe = (target, { isOpen, onOpen, onClose }) => {
  let start = null;
  const onTouchStart = (e) => {
    const t = e.touches && e.touches[0];
    if (!t) return;
    const open = isOpen();
    if (!open && t.clientX > EDGE_PX) { start = null; return; }
    start = { x: t.clientX, y: t.clientY, open };
  };
  const onTouchMove = (e) => {
    if (!start) return;
    const t = e.touches && e.touches[0];
    if (!t) return;
    const dx = t.clientX - start.x;
    const dy = Math.abs(t.clientY - start.y);
    if (dy > MAX_DY) { start = null; return; }
    if (!start.open && dx >= OPEN_DX) { start = null; onOpen(); }
    else if (start.open && dx <= CLOSE_DX) { start = null; onClose(); }
  };
  const onTouchEnd = () => { start = null; };
  target.addEventListener("touchstart", onTouchStart, { passive: true });
  target.addEventListener("touchmove", onTouchMove, { passive: true });
  target.addEventListener("touchend", onTouchEnd, { passive: true });
  target.addEventListener("touchcancel", onTouchEnd, { passive: true });
  return () => {
    target.removeEventListener("touchstart", onTouchStart);
    target.removeEventListener("touchmove", onTouchMove);
    target.removeEventListener("touchend", onTouchEnd);
    target.removeEventListener("touchcancel", onTouchEnd);
  };
};
