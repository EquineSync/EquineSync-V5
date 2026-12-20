import { useEffect, useRef } from "react";

// A record's panel comes after its list in the page, so a keyboard has to be taken to it and brought back.
// Opening puts focus on the panel's title, which says what opened. Closing puts it on the control that opens the same
// record, or on the table if that is gone. Someone who has already moved to another control is left there.
// Give the answered ref, and tabIndex={-1}, to the title.
export default function useAdminPanelFocus(record) {
  const title = useRef(null);
  useEffect(() => {
    if (!record) return undefined;
    title.current?.focus({ preventScroll: true });
    // On closing, this runs once the panel has gone from the page, so focus that was in it is now nowhere.
    return () => {
      if (!focusIsNowhere()) return;
      const openers = [...document.querySelectorAll("[data-admin-record]")].filter((el) => el.dataset.adminRecord === String(record));
      // One that is not drawn at this width does not take focus, so the next is tried.
      [...openers, document.querySelector("[data-admin-table]")].some((el) => {
        el?.focus({ preventScroll: true });
        return el && document.activeElement === el;
      });
    };
  }, [record]);
  return title;
}

export const focusIsNowhere = () => !document.activeElement || document.activeElement === document.body;
