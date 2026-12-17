/**
 * AdminTableScroll — lets a list table wider than its card scroll sideways inside it.
 * The card cuts off what is outside it, so without this a narrow screen loses the last columns.
 */
import React from "react";

// A keyboard scrolls it only if it takes focus, and then it needs a name. The outline is drawn inside, where the card shows it.
export default function AdminTableScroll({ label, children }) {
  return (
    <div className="overflow-x-auto focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-equinesync-slate"
         tabIndex={0} role="region" aria-label={label}>
      {children}
    </div>
  );
}
