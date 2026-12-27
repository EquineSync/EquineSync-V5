/**
 * AdminTableScroll — lets a list table wider than its card scroll sideways inside it.
 * The card cuts off what is outside it, so without this a narrow screen loses the last columns.
 */
import React, { useLayoutEffect, useRef } from "react";
import { focusIsNowhere } from "./useAdminPanelFocus";

// A keyboard scrolls it only if it takes focus, and then it needs a name. The outline is drawn inside, where the card shows it.
export default function AdminTableScroll({ label, children }) {
  const root = useRef(null);
  // A list read again can take away the row that has focus (a user just approved). Focus then stays with the table.
  const had = root.current?.contains(document.activeElement) ? document.activeElement : null;
  useLayoutEffect(() => {
    if (had && !had.isConnected && focusIsNowhere()) root.current.focus({ preventScroll: true });
  });
  return (
    <div className="overflow-x-auto focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-equinesync-slate"
         ref={root} tabIndex={0} role="region" aria-label={label} data-admin-table="">
      {children}
    </div>
  );
}
