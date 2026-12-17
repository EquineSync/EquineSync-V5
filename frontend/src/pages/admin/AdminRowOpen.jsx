/**
 * AdminRowOpen — the button in a list row that opens the row's record.
 * A click anywhere on the row opens it too, but a table row cannot be reached with Tab.
 */
import React from "react";

// `record` is what the panel is given, so closing it can come back here (useAdminPanelFocus).
// What it shows is its name. A row whose words repeat down the list passes a fuller `label` that starts with them.
export default function AdminRowOpen({ record, onOpen, label, children }) {
  return (
    <button type="button" aria-label={label} data-admin-record={record} onClick={(e) => { e.stopPropagation(); onOpen(); }}
            className="block w-full text-left rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equinesync-slate">
      {children}
    </button>
  );
}
