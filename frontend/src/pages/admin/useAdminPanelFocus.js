import { useEffect, useRef } from "react";

// A record's panel comes after its list in the page, so a keyboard has to be taken to it and brought back.
// Opening puts focus on the panel's title, which says what opened. Closing puts it on the control that opens the same
// record, or on the table if that is gone. Someone who has already moved to another control is left there.
// A panel in an AdminDialog passes { returnFocus: false }: the dialog puts focus on the title as it opens (focus
// put there earlier, before Radix's trap is listening, leaves the trap nothing to bring focus back to) and brings it
// back itself, to what opened it first, using focusRecordOpener only when that is gone. The title still takes focus
// here when the panel moves to another record while it stays open.
// Give the answered ref, and tabIndex={-1}, to the title.
export default function useAdminPanelFocus(record, { returnFocus = true } = {}) {
  const title = useRef(null);
  const shown = useRef(record);   // the record the panel opened on, then each one it moves to
  useEffect(() => {
    if (!record) return undefined;
    const moved = shown.current !== record;
    shown.current = record;
    if (returnFocus || moved) title.current?.focus({ preventScroll: true });
    if (!returnFocus) return undefined;
    // On closing, this runs once the panel has gone from the page, so focus that was in it is now nowhere.
    return () => { if (focusIsNowhere()) focusRecordOpener(record); };
  }, [record, returnFocus]);
  return title;
}

// The control that opens the same record, or the table if that is gone. One that is not drawn at this width does
// not take focus, so the next is tried.
export const focusRecordOpener = (record) => {
  const openers = [...document.querySelectorAll("[data-admin-record]")].filter((el) => el.dataset.adminRecord === String(record));
  return [...openers, document.querySelector("[data-admin-table]")].some((el) => {
    el?.focus({ preventScroll: true });
    return Boolean(el) && document.activeElement === el;
  });
};

export const focusIsNowhere = () => !document.activeElement || document.activeElement === document.body;
