import React from "react";
import { Link } from "react-router-dom";

// Overdue status needs the barn's time zone and is fixed when an invoice is issued, so setting a zone later doesn't repair
// an invoice already issued. Better said before that happens.
export default function BarnZoneMissing({ canSet }) {
  return <p className="text-[13px] text-equine-amber mb-2" role="status" data-testid="barn-zone-missing">
    This barn has no time zone set, so invoices issued now won't show overdue status, even if one is set later.{" "}
    {canSet ? <Link className="underline" to="/settings">Set the barn's time zone</Link> : "Ask your barn manager to set the barn's time zone."}
  </p>;
}
