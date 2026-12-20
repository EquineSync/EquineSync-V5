import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useInputRecovery } from "../../context/InputRecoveryContext";
import { focusIsNowhere } from "./useAdminPanelFocus";

// Every admin pop-up window: a modal Radix dialog drawn where it stands in the page (no Portal), so a panel's
// opener and list stay its neighbours. Radix gives the dialog role, the focus trap and Escape for the top window
// only. Radix never closes a window by itself: Escape and a click on this window's own backdrop take the window's
// own close path (its X, with any warning about typed text), and a click anywhere else (a toast, another layer)
// closes nothing.
//
// On closing, focus goes to the first of: the control that opened the window, if it is still on the page and can
// take focus; the window below, if one is still open; the window's own fallback (a panel's row, then its table);
// the page's existing h1. Someone who has already moved focus elsewhere is left there.

const openWindows = [];   // in the order they opened; the last is on top
// Windows that have just gone and have not yet placed focus. When several go in one step (a confirmation and the
// panel under it), the lowest of them places it: what opened it is below all of them.
const closing = new Set();
let opened = 0;
// The control just pressed. A mouse click on a button does not focus it in Safari, so the focused element can be an
// older control; a click (Enter and Space on a button fire one too) names the right one. React opens a window from a
// click in the same task, so a press is forgotten once that task is over.
let pressed = null;
if (typeof document !== "undefined") {
  document.addEventListener("click", (event) => {
    pressed = event.target instanceof Element ? event.target.closest("button, a[href], [role=button], [tabindex]") : null;
    setTimeout(() => { pressed = null; }, 0);
  }, true);
}

// A disabled control, or one not drawn, does not take focus; the check after focus() covers both.
const take = (el) => {
  if (!el?.isConnected || el === document.body) return false;
  el.focus({ preventScroll: true });
  return document.activeElement === el;
};

// The page's own heading takes focus when nothing nearer is left (an emptied list has no table to go to).
export const focusPageHeading = () => {
  const heading = [...document.querySelectorAll("h1")].find((h) => !h.closest("[data-admin-dialog]"));
  if (!heading) return false;
  if (!heading.hasAttribute("tabindex")) heading.setAttribute("tabindex", "-1");
  return take(heading);
};

export const AdminDialogTitle = Dialog.Title;

// The X: centred in a 44 px target.
export const CLOSE_TARGET = "inline-flex shrink-0 items-center justify-center min-h-11 min-w-11 rounded-lg";

// Said once, politely, when the record first loads: the kind and what the title then shows. A refetch says nothing.
export function AdminLiveName({ kind, name }) {
  const [said, setSaid] = useState("");
  if (!said && name) setSaid(`${kind}: ${name}`);
  return <div role="status" aria-live="polite" className="sr-only" data-testid="admin-dialog-live-name">{said}</div>;
}

export default function AdminDialog({
  onClose, closeDisabled = false, testId, panelTestId, className, backdropClassName, panelAs: Panel = "div", panelClassName,
  initialFocus, returnFocus, describedBy, after, children,
}) {
  const recovery = useInputRecovery();
  const leaveOpen = Boolean(recovery?.leaveDialogOpen);
  const register = recovery?.registerLeaveDialogContainer;
  const content = useRef(null);
  const leaveSpot = useRef(null);
  const latest = useRef(null);
  latest.current = { onClose, closeDisabled, initialFocus, returnFocus, leaveOpen };
  const requestClose = () => {
    const now = latest.current;
    if (now.leaveOpen || now.closeDisabled) return;
    now.onClose?.();
  };
  // initialFocus gives one element or a list in order of preference; the first that can take focus does.
  const focusInto = () => [].concat(latest.current.initialFocus?.() ?? []).some(take) || take(content.current);

  // Before anything moves focus: what opened this window, and its place on top of the others. The "Keep your
  // input" dialog is drawn inside the top window, so its buttons stay inside that window's focus trap.
  const self = useRef(null);
  useLayoutEffect(() => {
    // Development's StrictMode runs this twice at opening; focus has not moved into the window yet either time.
    // A Suspense boundary above that hides the window and shows it again runs this cleanup and then this again, with
    // no cleanup of the effect below in between: the earlier entry would stay in `closing` and stop every later
    // window from placing focus. Shown again, it is the same window, opened by the same control.
    if (self.current) closing.delete(self.current);
    const me = { order: ++opened, opener: self.current ? self.current.opener : pressed || document.activeElement, node: content.current, focusInto: () => focusInto(), leaveSpot, release: null };
    self.current = me;
    openWindows.push(me);
    if (register && leaveSpot.current) me.release = register(leaveSpot.current);
    return () => {
      const wasTop = openWindows[openWindows.length - 1] === me;
      openWindows.splice(openWindows.indexOf(me), 1);
      me.release?.();
      const below = openWindows[openWindows.length - 1];
      if (wasTop && below && register && below.leaveSpot.current) below.release = register(below.leaveSpot.current);
      closing.add(me);
    };
    // Once per window: a re-render must not count as a new opening.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // This cleanup runs once the window has gone from the page, so focus that was in it is now nowhere.
  useEffect(() => () => {
    const me = self.current;
    closing.delete(me);
    // Still on the page: not a closing. Development's StrictMode runs this once at opening, to check it, before
    // focus has moved into the window, so with nothing focused the steps below would move it out to the page.
    if (me.node?.isConnected) return;
    if ([...closing].some((other) => other.order < me.order)) return;
    // Focus that has moved somewhere is left there.
    if (!focusIsNowhere()) return;
    // With a window still open, focus belongs in it: the opener counts only if it is inside that window.
    const below = openWindows[openWindows.length - 1];
    if ((!below || below.node?.contains(me.opener)) && take(me.opener)) return;
    if (below?.focusInto()) return;
    if (latest.current.returnFocus?.()) return;
    focusPageHeading();
  }, []);

  return (
    <Dialog.Root open>
      <div className={className} data-testid={testId}>
        <Dialog.Overlay asChild>
          {/* Only the top window's backdrop closes anything; a window above covers the ones below. */}
          <div className={backdropClassName} data-admin-backdrop=""
            onClick={() => { if (openWindows[openWindows.length - 1] === self.current) requestClose(); }} />
        </Dialog.Overlay>
        <Dialog.Content asChild ref={content}
          aria-modal={leaveOpen ? undefined : true}
          aria-describedby={describedBy}
          onOpenAutoFocus={(event) => { event.preventDefault(); focusInto(); }}
          onCloseAutoFocus={(event) => event.preventDefault()}
          onEscapeKeyDown={(event) => { event.preventDefault(); requestClose(); }}
          onPointerDownOutside={(event) => event.preventDefault()}
          onInteractOutside={(event) => event.preventDefault()}>
          <Panel className={panelClassName} data-admin-dialog="" data-testid={panelTestId}>
            {children}
            <div ref={leaveSpot} />
          </Panel>
        </Dialog.Content>
        {after}
      </div>
    </Dialog.Root>
  );
}
