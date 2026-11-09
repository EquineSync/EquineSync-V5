import React from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { canSetBarnClock } from "../lib/barnZones";

// Overdue status needs the barn's time zone and is fixed when an invoice is issued, so setting a zone later doesn't repair
// an invoice already issued. Better said before that happens, to someone who can set it.
export default function BarnZoneMissing() {
  const { user } = useAuth();
  if (!canSetBarnClock(user)) return null;
  return <p className="text-[13px] text-equine-ink mb-2" role="status" data-testid="barn-zone-missing">
    This barn has no time zone set, so invoices issued now won't show overdue status, even if one is set later.{" "}
    <Link className="underline" to="/settings">Set the barn's time zone</Link>
  </p>;
}
